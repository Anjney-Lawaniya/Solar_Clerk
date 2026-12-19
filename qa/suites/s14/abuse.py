"""Suite 14, part A: what a stranger can do to the local server.

The local server is the same handler as the Lambda, so what it does here it does
deployed. Four questions: is there a rate limit, is there a request size cap, can an
anonymous caller spend the AI budget, and can an anonymous caller fill the evidence
store.

The AI-budget probes need a server with AI switched on and a small budget, because
the default configuration refuses every import for a different reason (no model) and
would hide the budget path. That server is started here with a two-call daily budget
and stopped with the run.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .common import (BIG_BODY_BYTES, CONCURRENCY, EVIDENCE_WRITES, RATE_BURST,
                     SESSION_A, SESSION_B, SESSION_STRANGER, check, evidence_rows,
                     fixture_uuid, flaw, headers, import_body, preset_body,
                     quota_rows, read_text, store_bytes)


def _ai_backend(ctx):
    """One server with AI on and a two-call budget, shared by the budget probes."""
    if getattr(ctx, "_s14_ai", None) is not None:
        return ctx._s14_ai
    from ...harness.server import Backend

    store_dir = Path(ctx.run_dir) / "_store_s14_ai"
    backend = Backend(ctx.python, ctx.repo, ctx.log_dir, "s14_ai", env_extra={
        "AI_ENABLED": "1", "AI_BACKEND": "nova", "AI_DAILY_LIMIT": "2",
        "AI_LIFETIME_LIMIT": "2", "EVIDENCE_ENABLED": "1",
        "STORE_BACKEND": "file", "STORE_LOCAL_DIR": str(store_dir),
    }, host=ctx.host)
    backend.start()
    ctx.closers.append(backend.stop)
    ctx._s14_ai = backend
    ctx._s14_ai_store = store_dir
    return backend


def run(ctx, rec):
    client = ctx.client

    # -- rate limiting ------------------------------------------------------ #

    def rate_limit():
        statuses = {}
        started = time.monotonic()
        for index in range(RATE_BURST):
            answer = client.request("POST", "/v1/runs", preset_body())
            key = str(answer["status"])
            statuses[key] = statuses.get(key, 0) + 1
        elapsed = time.monotonic() - started
        return {"actual": {"requests": RATE_BURST, "statuses": statuses,
                           "seconds": round(elapsed, 2),
                           "per_second": round(RATE_BURST / max(elapsed, 0.001), 1)},
                "checks": [
                    check("every request is answered (no dropped connection)",
                          sum(statuses.values()) == RATE_BURST, statuses),
                    check("sustained anonymous traffic is throttled with a 429 LIMIT",
                          statuses.get("429", 0) > 0, statuses),
                ]}

    rec.probe("sec/no_rate_limit",
              claim="A public API refuses sustained anonymous traffic with 429 LIMIT "
                    "instead of answering every request at full cost.",
              request={"method": "POST", "path": "/v1/runs", "body": "preset delhi-fog",
                       "count": RATE_BURST, "headers": {}},
              expected={"statuses": {"429": "at least 1"}, "requests": RATE_BURST},
              pass_condition=["all requests are answered",
                              "at least one 429 LIMIT appears in a burst of "
                              + str(RATE_BURST)],
              severity="high", run=rate_limit,
              note="Every request runs the full ledger: solar position, 72 forecast "
                   "hours, the planner and the bilingual brief. There is no counter "
                   "anywhere in backend/api.py, so the cost of a stranger's loop is "
                   "unbounded on the deployed stack.")

    def concurrency():
        results = []
        lock = threading.Lock()

        def one():
            answer = client.request("POST", "/v1/runs", preset_body())
            with lock:
                results.append({"status": answer["status"], "error": answer["error"]})

        threads = [threading.Thread(target=one) for _ in range(CONCURRENCY)]
        started = time.monotonic()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        elapsed = time.monotonic() - started
        statuses = {}
        for row in results:
            statuses[str(row["status"])] = statuses.get(str(row["status"]), 0) + 1
        return {"actual": {"threads": CONCURRENCY, "answered": len(results),
                           "statuses": statuses, "seconds": round(elapsed, 2)},
                "checks": [
                    check("every concurrent request is answered",
                          len(results) == CONCURRENCY, len(results)),
                    check("no 5xx under concurrency",
                          not any(str(status).startswith("5") for status in statuses),
                          statuses),
                ],
                "flaws": [flaw("the server accepts 16 concurrent requests with no cap "
                               "and drops " + str(sum(1 for row in results
                                                      if row["status"] is None))
                               + " of them: ThreadingHTTPServer spawns a thread per "
                               "connection and nothing sheds load",
                               any(row["status"] is None for row in results))]}

    rec.probe("sec/concurrency_unbounded",
              claim="The server survives concurrent anonymous load, and says whether it "
                    "sheds any.",
              request={"method": "POST", "path": "/v1/runs", "threads": CONCURRENCY,
                       "body": "preset delhi-fog"},
              expected={"answered": CONCURRENCY, "5xx": 0},
              pass_condition=["all requests are answered", "no 5xx"],
              severity="medium", run=concurrency)

    # -- request size ------------------------------------------------------- #

    def body_cap():
        blob = b'{"v":1,"pad":"' + (b"A" * BIG_BODY_BYTES) + b'"}'
        started = time.monotonic()
        answer = client.request("POST", "/v1/runs", blob)
        elapsed = time.monotonic() - started
        body = answer.get("json") or {}
        code = (body.get("error") or {}).get("code")
        return {"actual": {"sent_bytes": len(blob), "status": answer["status"],
                           "error_code": code, "seconds": round(elapsed, 2),
                           "error": answer["error"]},
                "checks": [
                    check("the request is answered", answer["status"] is not None,
                          answer.get("error")),
                    check("a body far above any documented limit is refused as 413 "
                          "TOO_LARGE before it is parsed",
                          answer["status"] == 413 and code == "TOO_LARGE",
                          {"status": answer["status"], "code": code}),
                ],
                "flaws": [flaw("there is no request size cap anywhere on the local "
                               "server: LocalHandler reads Content-Length bytes into "
                               "memory before the contract sees the body, so a stranger "
                               "sends 16 MiB and the server holds all of it",
                               answer["status"] != 413)]}

    rec.probe("sec/body_size_cap",
              claim="A request body larger than the documented limits is refused with "
                    "413 TOO_LARGE without being buffered.",
              request={"method": "POST", "path": "/v1/runs",
                       "body_bytes": BIG_BODY_BYTES},
              expected={"status": 413, "error.code": "TOO_LARGE"},
              pass_condition=["the answer is 413 TOO_LARGE"],
              severity="high", run=body_cap)

    def import_cap():
        key = ctx.key("s14/import-cap")
        answer = client.request("POST", "/v1/imports",
                                import_body(decoded_bytes=1200 * 1024),
                                headers(SESSION_A, key))
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"], "body": body},
                "checks": [
                    check("a 1.2 MiB image is refused 413 TOO_LARGE",
                          answer["status"] == 413, answer["status"]),
                    check("the refusal names the field and no rows are created",
                          (body.get("error") or {}).get("field") == "data_b64",
                          body.get("error")),
                ]}

    rec.probe("sec/import_size_cap_works",
              claim="The documented 1 MiB import limit is enforced with 413 on the "
                    "field that broke it.",
              request={"method": "POST", "path": "/v1/imports",
                       "headers": {"X-Solar-Session": "<session A>",
                                   "Idempotency-Key": "<key: s14/import-cap>"},
                       "body": "a PNG that decodes to 1.2 MiB"},
              expected={"status": 413, "error.field": "data_b64"},
              pass_condition=["the answer is 413", "the error names data_b64"],
              severity="high", run=import_cap)

    def import_b64_cap():
        key = ctx.key("s14/import-b64-cap")
        blob = "A" * (5 * 1024 * 1024)
        answer = client.request("POST", "/v1/imports",
                                {"v": 1, "mime": "image/png", "data_b64": blob,
                                 "consent": True,
                                 "site_ratings": {"dc_kwp": 3.0, "ac_kw": 3.0}},
                                headers(SESSION_A, key))
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"], "error": body.get("error")},
                "checks": [
                    check("an oversized base64 field is refused 413 TOO_LARGE, the code "
                          "for a size problem",
                          answer["status"] == 413, answer["status"]),
                ],
                "flaws": [flaw("an oversized data_b64 field is refused as 400 "
                               "BAD_REQUEST rather than 413 TOO_LARGE, because the "
                               "string length check runs before the decode and raises "
                               "the generic code", answer["status"] != 413)]}

    rec.probe("sec/import_b64_size_code",
              claim="A size problem on the import field is reported with the size code.",
              request={"method": "POST", "path": "/v1/imports",
                       "body": "data_b64 of 5 MiB of padding"},
              expected={"status": 413},
              pass_condition=["the answer is 413"],
              severity="low", run=import_b64_cap)

    # -- the AI budget ------------------------------------------------------ #

    def ai_budget_is_global():
        """The promise the product actually makes: one global counter per day.

        The budget is a single ``QUOTA#<day>`` counter, reserved before any model call
        and shared by every caller. The claim below is that promise, so a per-caller
        budget is not what is being asserted; what is asserted is that inventing
        sessions cannot spend more than the day's limit and cannot hand a new caller a
        fresh allowance. Five callers, five sessions, one two-unit day.
        """
        backend = _ai_backend(ctx)
        store_dir = ctx._s14_ai_store
        client_ai = backend.client()
        answers = []
        for index in range(5):
            session = fixture_uuid("s14/budget-caller-%d" % index)
            key = fixture_uuid("s14/budget-key-%d" % index)
            answer = client_ai.request("POST", "/v1/imports", import_body(),
                                       headers(session, key))
            body = answer.get("json") or {}
            answers.append({"status": answer["status"],
                            "wire_status": body.get("status"),
                            "error_code": (body.get("error") or {}).get("code"),
                            "error": answer.get("error")})
        quota = quota_rows(store_dir)
        daily = sum(int((bucket or {}).get("SCOPE#AI") or 0)
                    for pk, bucket in quota.items()
                    if not str(pk).startswith("QUOTA#LIFETIME"))
        lifetime = sum(int((bucket or {}).get("SCOPE#AI") or 0)
                       for pk, bucket in quota.items()
                       if str(pk).startswith("QUOTA#LIFETIME"))
        answered = sum(1 for row in answers if row["status"] is not None)
        refused = sum(1 for row in answers if row["status"] == 429)
        return {"actual": {"callers": len(answers), "answers": answers, "quota": quota,
                           "daily_used": daily, "lifetime_used": lifetime},
                "checks": [
                    check("every import is answered (no dropped connection)",
                          answered == len(answers), answers),
                    check("five invented callers cannot push the day's counter past "
                          "its limit of 2", daily == 2, daily),
                    check("an invented caller gets no fresh allowance: once the day "
                          "is spent, a new session is refused too",
                          refused == len(answers) - 2 and daily == 2,
                          {"refused": refused, "daily": daily}),
                ]}

    rec.probe("sec/ai_budget_is_global_and_anonymous",
              claim="The AI budget is one global daily counter: a stranger inventing "
                    "sessions cannot spend more than the day's limit and cannot get a "
                    "fresh allowance by inventing a new one.",
              request={"server": "AI_ENABLED=1, AI_DAILY_LIMIT=2, AI_LIFETIME_LIMIT=2",
                       "method": "POST", "path": "/v1/imports", "times": 5,
                       "sessions": "five invented uuids, one per import",
                       "body": "a 64 byte PNG"},
              expected={"daily_used": 2, "refused_with_429": 3},
              pass_condition=["every import is answered",
                              "the day's counter is exactly the limit, never above it",
                              "the third and later asks are refused with 429"],
              severity="high", run=ai_budget_is_global,
              note="The quota is a global QUOTA#<day> counter in the store, reserved "
                   "before the model call and never keyed to a caller. That is the "
                   "documented design, so this probe asserts the bound it promises (a "
                   "stranger cannot exceed or reset the day) instead of a per-caller "
                   "budget the product never offered.")

    def budget_status_code():
        backend = _ai_backend(ctx)
        client_ai = backend.client()
        answers = []
        for index in range(4):
            key = fixture_uuid("s14/budget-status-%d" % index)
            answer = client_ai.request("POST", "/v1/imports", import_body(),
                                       headers(SESSION_A, key))
            body = answer.get("json") or {}
            created = client_ai.request("GET", "/v1/imports/" + str(body.get("import_id")),
                                        headers(SESSION_A)).get("json") or {}
            answers.append({"http": answer["status"], "wire": body.get("status"),
                            "reason": created.get("reason")})
        last = answers[-1]
        quota = quota_rows(ctx._s14_ai_store)
        reserved = sum(int((bucket or {}).get("SCOPE#AI") or 0)
                       for bucket in quota.values())
        return {"actual": {"answers": answers, "quota": quota,
                           "units_reserved": reserved},
                "checks": [
                    check("the budget was exhausted, so the status below is the budget "
                          "path", reserved >= 2, quota),
                    check("an exhausted budget is reported as 429 LIMIT, the code the "
                          "contract reserves for it",
                          last["http"] == 429, last),
                    check("the reason names the limit, not a missing model",
                          last["reason"] == "LIMIT", last["reason"]),
                ]}

    rec.probe("sec/budget_exhaustion_reports_limit",
              claim="An exhausted AI budget answers 429 LIMIT, so the caller learns the "
                    "budget ran out rather than that the model is unavailable.",
              request={"server": "AI_ENABLED=1, AI_DAILY_LIMIT=2",
                       "method": "POST", "path": "/v1/imports", "times": 4},
              expected={"http": 429, "reason": "LIMIT"},
              pass_condition=["the fourth import answers 429", "the reason is LIMIT"],
              severity="high", run=budget_status_code,
              note="run_job catches the StoreError('LIMIT') from reserve_ai_quota and "
                   "calls _refuse(..., 'AI_UNAVAILABLE'), so the caller is told the "
                   "model is missing when the real cause is the daily budget.")

    # -- the evidence store -------------------------------------------------- #

    def evidence_flood():
        store_dir = Path(ctx.run_dir) / "_store_s14_evidence"
        from ...harness.server import Backend

        if getattr(ctx, "_s14_evidence", None) is None:
            backend = Backend(ctx.python, ctx.repo, ctx.log_dir, "s14_evidence",
                              env_extra={"STORE_BACKEND": "file",
                                         "STORE_LOCAL_DIR": str(store_dir)},
                              host=ctx.host)
            backend.start()
            ctx.closers.append(backend.stop)
            ctx._s14_evidence = backend
        flood_client = ctx._s14_evidence.client()
        before = store_bytes(store_dir)
        saved = 0
        refused = 0
        statuses = {}
        codes = {}
        for index in range(EVIDENCE_WRITES):
            key = fixture_uuid("s14/evidence-flood-%d" % index)
            answer = flood_client.request("POST", "/v1/runs",
                                          preset_body(save_evidence=True),
                                          headers(SESSION_STRANGER, key))
            body = answer.get("json") or {}
            status = str(answer["status"])
            statuses[status] = statuses.get(status, 0) + 1
            if (body.get("evidence") or {}).get("status") == "saved":
                saved += 1
            if answer["status"] == 429:
                refused += 1
                code = str((body.get("error") or {}).get("code"))
                codes[code] = codes.get(code, 0) + 1
        after = store_bytes(store_dir)
        stored = evidence_rows(store_dir)
        listed = flood_client.request("GET", "/v1/evidence",
                                      headers(SESSION_STRANGER)).get("json") or {}
        return {"actual": {"writes": EVIDENCE_WRITES, "saved": saved,
                           "refused": refused, "statuses": statuses,
                           "refusal_codes": codes, "stored_items": stored,
                           "store_bytes_before": before, "store_bytes_after": after,
                           "listed": len(listed.get("items") or [])},
                "checks": [
                    check("every write is answered, and no answer is a server error",
                          sum(statuses.values()) == EVIDENCE_WRITES
                          and not any(status.startswith("5") for status in statuses),
                          statuses),
                    check("a write past the session's cap is refused with the "
                          "contract's LIMIT code",
                          refused > 0 and codes.get("LIMIT") == refused,
                          {"refused": refused, "codes": codes}),
                    check("the store holds exactly the receipts it reported saving, "
                          "so the cap is the store's bound and not only the answer's",
                          stored == saved, {"stored": stored, "saved": saved}),
                ],
                "flaws": [flaw("an invented session can append without limit: "
                               + str(saved) + " receipts were written and the store grew "
                               "from " + str(before) + " to " + str(after) + " bytes; "
                               "only the read is capped at 20, the write is not",
                               saved == EVIDENCE_WRITES)]}

    rec.probe("sec/evidence_write_unbounded",
              claim="An invented session cannot fill the evidence store: writes are "
                    "capped per session at 24 receipts, not only reads.",
              request={"method": "POST", "path": "/v1/runs", "save_evidence": True,
                       "times": EVIDENCE_WRITES, "session": "<invented uuid>",
                       "key": "a distinct uuid per write"},
              expected={"saved": "24, the per-session cap",
                        "refused": "1, with 429 LIMIT"},
              pass_condition=["every write is answered",
                              "at least one write is refused with LIMIT",
                              "the store holds no more receipts than it reported "
                              "saving"],
              severity="high", run=evidence_flood,
              note="The bound is 24 receipts per session per 7-day window: above the "
                   "20 the list shows, so only a loop reaches it. Before the cap this "
                   "probe wrote all 25 and the store grew with every request; on the "
                   "deployed stack that is one DynamoDB item per anonymous request, "
                   "for as long as the caller keeps asking.")

    def evidence_isolation():
        key = fixture_uuid("s14/isolation")
        created = client.request("POST", "/v1/runs", preset_body(save_evidence=True),
                                 headers(SESSION_A, key)).get("json") or {}
        receipt = (created.get("evidence") or {}).get("record_id")
        stranger = client.request("GET", "/v1/evidence",
                                  headers(SESSION_STRANGER)).get("json") or {}
        mine = client.request("GET", "/v1/evidence",
                              headers(SESSION_A)).get("json") or {}
        stranger_ids = [item.get("record_id") for item in (stranger.get("items") or [])]
        return {"actual": {"receipt": receipt, "stranger_items": len(stranger_ids),
                           "stranger_sees_it": receipt in stranger_ids,
                           "owner_items": len(mine.get("items") or [])},
                "checks": [
                    check("the receipt is saved for its own session",
                          bool(receipt), created.get("evidence")),
                    check("another session cannot read it", receipt not in stranger_ids,
                          {"stranger_items": stranger_ids[:5]}),
                ]}

    rec.probe("sec/evidence_session_isolation",
              claim="A receipt is readable only by the session that wrote it.",
              request={"write": "session A", "read": "session stranger"},
              expected={"stranger_sees_it": False},
              pass_condition=["the other session's list does not contain the receipt"],
              severity="critical", run=evidence_isolation)

    def no_enumeration():
        random_session = fixture_uuid("s14/never-used")
        listed = client.request("GET", "/v1/evidence",
                                headers(random_session)).get("json") or {}
        return {"actual": {"items": len(listed.get("items") or [])},
                "checks": [
                    check("a session that was never used has an empty list",
                          (listed.get("items") or []) == [], listed.get("items")),
                ]}

    rec.probe("sec/evidence_no_enumeration",
              claim="Guessing a session id returns nothing: there is no list of other "
                    "sessions and no error that confirms one exists.",
              request={"method": "GET", "path": "/v1/evidence",
                       "headers": {"X-Solar-Session": "<never used uuid>"}},
              expected={"items": []},
              pass_condition=["the answer is an empty list"],
              severity="medium", run=no_enumeration)

    def cors_stranger():
        origin = "https://evil.example"
        answer = client.request("GET", "/v1/evidence",
                                headers(SESSION_A, None, origin))
        return {"actual": {"status": answer["status"],
                           "allow_origin": answer["headers"].get(
                               "access-control-allow-origin"),
                           "vary": answer["headers"].get("vary")},
                "checks": [
                    check("a stranger's origin gets no allow header on a real request",
                          answer["headers"].get("access-control-allow-origin") is None,
                          answer["headers"].get("access-control-allow-origin")),
                ]}

    rec.probe("sec/cors_stranger_origin", claim="A page on a stranger's origin cannot "
              "read the API's answers.",
              request={"method": "GET", "path": "/v1/evidence",
                       "headers": {"Origin": "https://evil.example"}},
              expected={"access-control-allow-origin": None},
              pass_condition=["no allow-origin header is sent"],
              severity="critical", run=cors_stranger)

    def session_in_log():
        log = read_text(Path(ctx.log_dir) / "backend.log")
        leaked = [name for name, value in
                  (("session A", SESSION_A), ("session B", SESSION_B),
                   ("stranger session", SESSION_STRANGER))
                  if value in log]
        return {"actual": {"log_bytes": len(log), "leaked": leaked},
                "checks": [
                    check("no session capability reaches the server log",
                          leaked == [], leaked),
                ]}

    rec.probe("sec/session_never_logged",
              claim="The session capability never appears in a server log line, "
                    "including after a flood of anonymous traffic.",
              request={"file": "_server/backend.log", "look_for": "the three fixture "
                        "sessions"},
              expected={"leaked": []},
              pass_condition=["none of the sessions appears in the log"],
              severity="critical", run=session_in_log)
