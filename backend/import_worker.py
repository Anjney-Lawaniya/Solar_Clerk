# Solar_Clerk/backend/import_worker.py
# python -m backend.import_worker            (offline self-check, no AWS)
# python -m backend.import_worker --import-id imp_... --object-key imports/imp_.../input.png --dc-kwp 3 --ac-kw 3
"""Solar Clerk import worker: the one function behind Step Functions and Plan B.

Job envelope, both paths identical (ROADMAP.md section 5, "API <-> Lambda"):

    {"import_id": "imp_01", "object_key": "imports/imp_01/input.png",
     "dc_kwp": 3, "ac_kw": 3}

Success returns ``{"import_id": "imp_01", "status": "REVIEW_REQUIRED"}``. A refusal
persists its sanitized reason and raises ``GateRefused``; a handled operational
failure persists ``AI_UNAVAILABLE`` or ``TIMEOUT`` and raises ``ImportFailed``. Both
messages are static: execution history and logs show IDs and codes, never readings,
image text or the session capability.

Order of operations, and why:
    1. claim the unexpired PENDING job conditionally, so a retry or a duplicate
       execution cannot spend twice and an expired job is never promoted to ready;
    2. reserve one unit of AI budget in the daily and lifetime counters before any
       Nova call, failing closed if either is denied or unavailable;
    3. run the deterministic gate over the staged image;
    4. persist either the sanitized review rows or the refusal reason through
       store.py;
    5. delete the temporary image in a ``finally`` block, on success and on refusal.

Local Plan B: the same envelope, run directly. ``--stage`` and ``--session`` make a
local run end-to-end (create the pending job, stage the image, then process it), which
is what the offline self-check and a laptop demo use instead of the state machine.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime

from backend import ai_gate
from backend.contract import MAX_KWP
from backend.store import Store, StoreError, get_store

GATE_REFUSED = "GateRefused"
IMPORT_FAILED = "ImportFailed"
REFUSED_MESSAGE = "Import not ready."          # static: safe in execution history
FAILED_MESSAGE = "Import processing failed."   # static: safe in execution history
MIN_REMAINING_MS = 4000                        # stop before a hard Lambda timeout

JOB_KEYS = ("import_id", "object_key", "dc_kwp", "ac_kw")


class GateRefused(Exception):
    """A controlled refusal: the job's stored status carries the reason code."""

    def __init__(self, message: str = REFUSED_MESSAGE):
        super().__init__(message)


class BudgetExhausted(GateRefused):
    """The AI budget refused the spend; the stored refusal reason is LIMIT.

    A separate type so the API can answer 429 instead of the 202 that carries every
    other refusal, without inventing a second way to read a job's outcome.
    """


class ImportFailed(Exception):
    """A handled operational failure; the stored status says AI_UNAVAILABLE/TIMEOUT."""

    def __init__(self, message: str = FAILED_MESSAGE):
        super().__init__(message)


def parse_event(event) -> dict:
    """Accept only the four job fields, with no extra keys and no free text."""
    if isinstance(event, (bytes, bytearray)):
        event = event.decode("utf-8")
    if isinstance(event, str):
        try:
            event = json.loads(event)
        except ValueError:
            raise ImportFailed() from None
    if not isinstance(event, dict):
        raise ImportFailed()
    unknown = set(event) - set(JOB_KEYS)
    if unknown:
        raise ImportFailed()
    import_id = event.get("import_id")
    object_key = event.get("object_key")
    if not isinstance(import_id, str) or not import_id.startswith("imp_"):
        raise ImportFailed()
    if not isinstance(object_key, str) or not object_key.startswith("imports/"):
        raise ImportFailed()
    ratings = {}
    for name in ("dc_kwp", "ac_kw"):
        value = event.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ImportFailed()
        value = float(value)
        if not (0.0 < value <= MAX_KWP):
            raise ImportFailed()
        ratings[name] = value
    return {"import_id": import_id, "object_key": object_key, **ratings}


def _today() -> "datetime.date":
    """Today in the user's calendar (Asia/Kolkata), which is what DATE_OR_ORDER uses."""
    from backend.weather import IST

    return datetime.now(IST).date()


def _out_of_time(context) -> bool:
    if context is None or not hasattr(context, "get_remaining_time_in_millis"):
        return False
    try:
        return int(context.get_remaining_time_in_millis()) < MIN_REMAINING_MS
    except Exception:
        return False


def _refuse(store: Store, import_id: str, reason: str, error=None) -> None:
    """Persist the refusal once, then raise the static controlled error."""
    try:
        store.finish_import(import_id, "REFUSED", reason=reason)
    except StoreError:
        pass  # the API still reads REFUSED/TIMEOUT from the deadline
    raise (error or GateRefused)()


def run_job(event, *, store=None, extract=None, backend=None, today=None,
            context=None) -> dict:
    """Process one import job; returns the success body or raises a static error."""
    job = parse_event(event)
    import_id = job["import_id"]
    store = store or get_store()
    extract = extract or ai_gate.extract
    backend = backend or ai_gate.resolve_backend()
    object_key = job["object_key"]

    try:
        claim = store.claim_import(import_id, object_key)
    except StoreError:
        raise ImportFailed() from None

    if not claim.claimed:
        if claim.status == "REVIEW_REQUIRED":
            # A duplicate execution of a finished job: report the stored state, spend
            # nothing, and leave the ready rows exactly as the first run wrote them.
            return {"import_id": import_id, "status": "REVIEW_REQUIRED"}
        raise GateRefused()

    staged_key = claim.object_key or object_key
    try:
        try:
            data = store.load_image(staged_key)
        except StoreError:
            _refuse(store, import_id, "AI_UNAVAILABLE")

        if backend == "nova":
            try:
                store.reserve_ai_quota()
            except StoreError as error:
                # Fail closed before any model call: no reservation, no inference. A
                # spent budget is its own reason, not a provider outage.
                if error.code == "LIMIT":
                    _refuse(store, import_id, "LIMIT", BudgetExhausted)
                _refuse(store, import_id, "AI_UNAVAILABLE")

        if _out_of_time(context):
            _refuse(store, import_id, "TIMEOUT")

        result = extract(data, None, dc_kwp=job["dc_kwp"], ac_kw=job["ac_kw"],
                         today=today or _today(), backend=backend)
        if not result.ready:
            _refuse(store, import_id, result.reason or "AI_UNAVAILABLE")

        try:
            stored = store.finish_import(import_id, "REVIEW_REQUIRED", rows=result.rows)
        except StoreError:
            raise ImportFailed() from None
        if not stored:
            # The job went terminal under us (expired or refused elsewhere).
            raise GateRefused()
        return {"import_id": import_id, "status": "REVIEW_REQUIRED"}
    except (GateRefused, ImportFailed):
        raise
    except ai_gate.GateError as error:
        _refuse(store, import_id, error.reason)
    except StoreError:
        raise ImportFailed() from None
    finally:
        store.delete_image(staged_key)


def _persist_failure(event, reason="AI_UNAVAILABLE") -> None:
    """Best-effort: leave a safe terminal status so a late poll is not stuck PENDING."""
    try:
        import_id = event.get("import_id") if isinstance(event, dict) else None
        if isinstance(import_id, str) and import_id.startswith("imp_"):
            get_store().finish_import(import_id, "REFUSED", reason=reason)
    except Exception:
        return


def handler(event, context=None):
    """Lambda entry for the Step Functions task and the direct-invoke fallback."""
    try:
        return run_job(event, context=context)
    except GateRefused:
        raise GateRefused(REFUSED_MESSAGE) from None
    except ImportFailed:
        raise ImportFailed(FAILED_MESSAGE) from None
    except Exception:
        # Never let an unexpected error carry provider text into execution history.
        _persist_failure(event)
        raise ImportFailed(FAILED_MESSAGE) from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run one Solar Clerk import job.")
    parser.add_argument("--import-id")
    parser.add_argument("--object-key")
    parser.add_argument("--dc-kwp", type=float)
    parser.add_argument("--ac-kw", type=float)
    parser.add_argument("--session", help="session UUID, with --stage, for a local run")
    parser.add_argument("--stage", help="local image file to stage before processing")
    parser.add_argument("--selfcheck", action="store_true", help="run the offline checks")
    args = parser.parse_args(argv)
    if args.selfcheck or not args.import_id:
        return _selfcheck()

    store = get_store()
    object_key = args.object_key
    if args.stage:
        data = open(args.stage, "rb").read()
        mime = ai_gate.sniff_image_type(data) or "image/png"
        if not args.session:
            parser.error("--stage needs --session")
        created = store.create_import(args.session, args.import_id, object_key="",
                                      mime=mime, byte_size=len(data))
        object_key = object_key or f"imports/{args.import_id}/input." + (
            "png" if mime == "image/png" else "jpg")
        store.stage_image(args.import_id, data, mime)
        print(f"job {created['import_id']} status={created['status']}", file=sys.stderr)

    event = {"import_id": args.import_id, "object_key": object_key,
             "dc_kwp": args.dc_kwp, "ac_kw": args.ac_kw}
    try:
        print(json.dumps(run_job(event, store=store), indent=2))
        return 0
    except GateRefused:
        print(json.dumps({"import_id": args.import_id, "status": "REFUSED",
                          "reason": store.get_import(args.session, args.import_id)["reason"]
                          if args.session else None}))
        return 2
    except ImportFailed:
        print(json.dumps({"import_id": args.import_id, "status": "FAILED"}))
        return 3


# --------------------------------------------------------------------------- #
# Offline self-check: temp store, stub gate, no AWS and no network
# --------------------------------------------------------------------------- #


def _selfcheck() -> int:
    import tempfile
    import uuid

    checks = 0

    def ok(label, condition):
        nonlocal checks
        if not condition:
            raise AssertionError(label)
        checks += 1
        print(f"PASS {label}")

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
    rows = ({"date": "2026-12-10", "energy_kwh": 12.4},
            {"date": "2026-12-11", "energy_kwh": 11.9})
    calls = []

    def ready(data, mime, **kwargs):
        calls.append(kwargs.get("backend"))
        return ai_gate.GateResult("REVIEW_REQUIRED", None, rows, (), "AC Generation (kWh)",
                                  "interval", (), kwargs.get("backend", "nova"))

    def refused(data, mime, **kwargs):
        calls.append(kwargs.get("backend"))
        return ai_gate.GateResult("REFUSED", "UNIT_OR_METER", (), (), None, None, (),
                                  kwargs.get("backend", "nova"))

    session = str(uuid.uuid4())
    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)

        def new_job():
            import_id = "imp_" + str(uuid.uuid4())
            store.create_import(session, import_id, object_key="", mime="image/png",
                               byte_size=len(png))
            key = store.stage_image(import_id, png, "image/png")
            return {"import_id": import_id, "object_key": key, "dc_kwp": 3, "ac_kw": 3}

        event = new_job()
        body = run_job(event, store=store, extract=ready, backend="nova")
        ok("ready returns review status", body == {"import_id": event["import_id"],
                                                   "status": "REVIEW_REQUIRED"})
        ok("rows persisted", store.get_import(session, event["import_id"])["rows"]
           == list(rows))
        ok("image deleted on success",
           _raises(StoreError, lambda: store.load_image(event["object_key"])))
        ok("gate called once", len(calls) == 1)
        replay = run_job(event, store=store, extract=ready, backend="nova")
        ok("duplicate execution does not spend", replay["status"] == "REVIEW_REQUIRED"
           and len(calls) == 1)

        event = new_job()
        ok("refusal raises GateRefused", _raises(GateRefused, lambda: run_job(
            event, store=store, extract=refused, backend="nova")))
        ok("refusal persisted", store.get_import(session, event["import_id"]) == {
            "v": 1, "import_id": event["import_id"], "status": "REFUSED",
            "reason": "UNIT_OR_METER", "rows": []})
        ok("image deleted on refusal",
           _raises(StoreError, lambda: store.load_image(event["object_key"])))

        before = len(calls)
        os.environ["AI_DAILY_LIMIT"] = "0"
        event = new_job()
        ok("quota denial fails closed", _raises(GateRefused, lambda: run_job(
            event, store=store, extract=ready, backend="nova")))
        ok("quota refusal stored", store.get_import(session, event["import_id"])["reason"]
           == "AI_UNAVAILABLE")
        ok("no gate call after denial", len(calls) == before)
        os.environ.pop("AI_DAILY_LIMIT", None)

        event = new_job()
        ok("bad envelope refused", _raises(ImportFailed, lambda: run_job(
            dict(event, extra=1), store=store, extract=ready, backend="nova")))
        ok("bad rating refused", _raises(ImportFailed, lambda: run_job(
            dict(event, ac_kw=0), store=store, extract=ready, backend="nova")))

        expired = "imp_" + str(uuid.uuid4())
        store.create_import(session, expired, object_key="", mime="image/png",
                            byte_size=len(png))
        late = Store("file", local_dir=directory,
                     clock=lambda: datetime.now().astimezone().replace(year=2099))
        before = len(calls)
        ok("expired job refused without a call", _raises(GateRefused, lambda: run_job(
            {"import_id": expired, "object_key": f"imports/{expired}/input.png",
             "dc_kwp": 3, "ac_kw": 3}, store=late, extract=ready, backend="nova")))
        ok("expired job spent nothing", len(calls) == before)
        ok("static messages", str(GateRefused()) == REFUSED_MESSAGE
           and str(ImportFailed()) == FAILED_MESSAGE)
    print(f"{checks} import_worker checks passed")
    return 0


def _raises(error_type, call) -> bool:
    try:
        call()
    except error_type:
        return True
    return False


if __name__ == "__main__":
    raise SystemExit(main())
