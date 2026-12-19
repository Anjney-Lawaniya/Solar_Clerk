"""Suite 4, part A: kill each dependency in turn and read what comes back.

Five dependencies can fail in this deployment without a redeploy: the live weather
provider, the archive provider, the AI backend (off, or out of budget), the evidence
store (switched off, or unopenable), and the data files a preset needs. Each is
broken here on purpose, one at a time, and the failure is judged on four things: the
status, the code, whether the message names what actually failed, and whether any
internal token reached the client.

Nothing is edited in the repository. The store is broken by pointing it at a path a
file already occupies, and the data files are broken in a throwaway copy of the repo
that the run deletes with its report folder.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .common import (ROWS_INSIDE, ROWS_OUTSIDE, check, csv_body, envelope, headers,
                     honesty_checks, import_body, live_body, preset_body, record, scan)

REPO_IGNORE = (".git", "qa", ".local_data", "node_modules", ".venv", "__pycache__")


def _start(ctx, name, *, repo=None, env_extra=None):
    """One extra backend on its own port, closed with the run."""
    from ...harness.server import Backend

    backend = Backend(ctx.python, Path(repo or ctx.repo), ctx.log_dir, name,
                      env_extra=env_extra or {})
    backend.start()
    ctx.closers.append(backend.stop)
    return backend


def run(ctx, rec):
    client = ctx.client

    # -- the weather provider ---------------------------------------------- #

    def forecast_down():
        answer = record(client.request("POST", "/v1/runs", live_body()), "live run")
        body = answer.get("json") or {}
        checks = honesty_checks(answer, "live run", names=("weather",), status=503,
                                code="UNAVAILABLE")
        checks.append(check("no result object is returned with the failure",
                            "forecast" not in body, sorted(body)))
        return {"actual": {"status": answer["status"], "body": body}, "checks": checks}
    rec.probe("deps/weather_forecast_down", claim="With the live weather provider "
              "unreachable, a live run fails with UNAVAILABLE and says the weather is "
              "what failed, instead of returning an empty forecast as a result.",
              request={"method": "POST", "path": "/v1/runs", "body": live_body(),
                       "network": "dead proxy (HTTP_PROXY=127.0.0.1:1)"},
              expected={"status": 503, "error.code": "UNAVAILABLE",
                        "message names": "weather"},
              pass_condition=["the run fails, it does not return a hollow result",
                              "the envelope is the documented one",
                              "the message names the weather"],
              severity="critical", run=forecast_down)

    def archive_outside_window():
        answer = record(client.request("POST", "/v1/runs", csv_body(ROWS_OUTSIDE)),
                        "csv outside the pinned window")
        body = answer.get("json") or {}
        checks = honesty_checks(answer, "archive down", names=("weather", "dates"),
                                status=503, code="UNAVAILABLE")
        checks.append(check("the message offers the reader a way forward",
                            "preset" in str((envelope(answer)).get("message", "")).lower(),
                            envelope(answer).get("message")))
        return {"actual": {"status": answer["status"], "body": body}, "checks": checks}
    rec.probe("deps/archive_down_outside_window", claim="With the archive unreachable "
              "and the rows outside the pinned fixture, the run is refused rather than "
              "labelled with a guess.",
              request={"method": "POST", "path": "/v1/runs",
                       "body": csv_body(ROWS_OUTSIDE),
                       "rows": ["2023-06-01", "2023-06-02"]},
              expected={"status": 503, "error.code": "UNAVAILABLE"},
              pass_condition=["the refusal names the weather and the dates",
                              "no result object is returned"],
              severity="critical", run=archive_outside_window)

    def archive_inside_window():
        answer = record(client.request("POST", "/v1/runs", csv_body(ROWS_INSIDE)),
                        "csv inside the pinned window")
        body = answer.get("json") or {}
        source = body.get("source") or {}
        warnings = body.get("warnings") or []
        return {"actual": {"status": answer["status"], "source": source,
                           "warnings": warnings}, "checks": [
            check("the run still answers, so an outage does not block a covered week",
                  answer["status"] == 200, answer["status"]),
            check("the weather label says replay, never live or archive",
                  source.get("weather") == "replay", source.get("weather")),
            check("the REPLAY warning travels with the result", "REPLAY" in warnings,
                  warnings),
            check("the readings are still labelled observed",
                  source.get("telemetry") == "observed", source.get("telemetry")),
            check("the failure did not leak a token into the success body",
                  scan(answer.get("text")) == [], scan(answer.get("text"))),
        ]}
    rec.probe("deps/archive_down_inside_window_labelled", claim="When the archive is "
              "down but the dates sit inside the pinned fixture, the run is served from "
              "that fixture and labelled replay, not quietly called live.",
              request={"method": "POST", "path": "/v1/runs",
                       "body": csv_body(ROWS_INSIDE),
                       "rows": ["2024-01-11", "2024-01-12"]},
              expected={"status": 200, "source.weather": "replay",
                        "warnings": ["REPLAY"]},
              pass_condition=["the label is replay", "the warning is present"],
              severity="critical", run=archive_inside_window)

    # -- the AI backend ----------------------------------------------------- #

    def ai_off():
        key = ctx.key("s04/ai-off")
        accepted = record(client.request("POST", "/v1/imports", import_body(),
                                         headers(ctx.key("s04/session"), key)),
                          "import with AI off")
        created = accepted.get("json") or {}
        polled = record(client.request(
            "GET", "/v1/imports/" + str(created.get("import_id")),
            headers=headers(ctx.key("s04/session"))), "import poll")
        body = polled.get("json") or {}
        return {"actual": {"accepted": created, "polled": body}, "checks": [
            check("the upload is accepted as a job", accepted["status"] == 202,
                  accepted["status"]),
            check("the job is refused, not left pending forever",
                  body.get("status") == "REFUSED", body.get("status")),
            check("the reason names the AI, which is what failed",
                  body.get("reason") == "AI_UNAVAILABLE", body.get("reason")),
            check("the refusal carries no rows", body.get("rows") == [], body.get("rows")),
            check("the body claims no success",
                  "success" not in polled.get("text", "").lower()
                  and "verified" not in polled.get("text", "").lower(),
                  polled.get("text", "")[:120]),
            check("no internal token reaches the client",
                  scan(accepted.get("text")) == [] and scan(polled.get("text")) == [],
                  [scan(accepted.get("text")), scan(polled.get("text"))]),
        ]}
    rec.probe("deps/ai_off_refused_honestly", claim="With AI off, the upload is accepted "
              "as a job and then refused with a reason that names the AI and no rows.",
              request={"method": "POST", "path": "/v1/imports", "body": import_body(),
                       "AI_ENABLED": "off", "session": "uuid5 s04/session"},
              expected={"accepted": 202, "status": "REFUSED",
                        "reason": "AI_UNAVAILABLE", "rows": []},
              pass_condition=["the refusal names the AI", "no rows and no success claim"],
              severity="critical", run=ai_off)

    def budget_is_a_limit():
        variant = ctx.variant()
        if variant is None:
            from ...harness.probe import Skip
            raise Skip("the variant backend did not start; see _server/variant.log")
        client_v = variant.client()
        key = ctx.key("s04/budget")
        accepted = record(client_v.request("POST", "/v1/imports", import_body(),
                                           headers(ctx.key("s04/session"), key)),
                          "budget exhausted upload")
        created = accepted.get("json") or {}
        import_id = created.get("import_id")
        polled = record(client_v.request("GET", "/v1/imports/" + str(import_id),
                                         headers=headers(ctx.key("s04/session"))),
                        "budget exhausted poll") if import_id else {"json": {}}
        body = polled.get("json") or {}
        error = envelope(accepted)
        reason = str(body.get("reason") or error.get("code") or "")
        named = any(word in (reason + " " + str(error.get("message", ""))).upper()
                    for word in ("LIMIT", "BUDGET", "QUOTA"))
        not_outage = not (body.get("reason") == "AI_UNAVAILABLE"
                          or error.get("code") == "AI_UNAVAILABLE")
        return {"actual": {"accepted_status": accepted["status"],
                           "accepted_error": error, "polled": body,
                           "reason": reason}, "checks": [
            check("the budget failure is named as a limit or a quota, not an outage",
                  named, [accepted["status"], error, body]),
            check("it is not reported as AI_UNAVAILABLE",
                  not_outage, body.get("reason")),
            check("an exhausted budget spends nothing and invents no rows",
                  body.get("rows") in (None, []), body.get("rows")),
            check("a refused budget does not leave a job behind",
                  accepted["status"] == 429 or import_id, 
                  [accepted["status"], import_id]),
        ]}
    rec.probe("deps/ai_budget_names_the_limit", claim="An exhausted AI budget is "
              "reported as a limit the client can act on (429 LIMIT, or a reason that "
              "names the budget), not as a provider outage.",
              request={"method": "POST", "path": "/v1/imports", "body": import_body(),
                       "server": "variant (AI_ENABLED=1, AI_DAILY_LIMIT=0)"},
              expected={"code or reason names": ["LIMIT", "BUDGET", "QUOTA"],
                        "not": "AI_UNAVAILABLE"},
              pass_condition=["the failure is labelled a limit", "it is not an outage"],
              severity="high", run=budget_is_a_limit)

    # -- the evidence store -------------------------------------------------- #

    def evidence_off_route():
        variant = ctx.variant()
        if variant is None:
            from ...harness.probe import Skip
            raise Skip("the variant backend did not start")
        answer = record(variant.client().request(
            "GET", "/v1/evidence", headers=headers(ctx.key("s04/session"))),
            "evidence route with storage off")
        checks = honesty_checks(answer, "evidence off", names=("evidence", "disabled"),
                                status=503, code="UNAVAILABLE")
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": checks}
    rec.probe("deps/evidence_off_route", claim="With evidence storage switched off, the "
              "route says so instead of answering an empty list that looks like an "
              "empty history.", request={"method": "GET", "path": "/v1/evidence",
                                         "server": "variant (EVIDENCE_ENABLED=0)"},
              expected={"status": 503, "error.code": "UNAVAILABLE"},
              pass_condition=["the failure is the documented envelope",
                              "the message names the disabled store"],
              severity="high", run=evidence_off_route)

    def evidence_off_run():
        variant = ctx.variant()
        if variant is None:
            from ...harness.probe import Skip
            raise Skip("the variant backend did not start")
        answer = record(variant.client().request(
            "POST", "/v1/runs", preset_body(save_evidence=True),
            headers(ctx.key("s04/session"), ctx.key("s04/evidence-off"))),
            "run with evidence off")
        body = answer.get("json") or {}
        evidence = body.get("evidence") or {}
        return {"actual": {"status": answer["status"], "evidence": evidence}, "checks": [
            check("the run itself is not failed by the storage switch",
                  answer["status"] == 200, answer["status"]),
            check("the evidence block says disabled, never saved",
                  evidence.get("status") == "disabled", evidence.get("status")),
            check("no receipt id is invented", evidence.get("record_id") is None,
                  evidence.get("record_id")),
        ]}
    rec.probe("deps/evidence_off_run_not_saved", claim="A run that asks to save a "
              "receipt while storage is off still returns its result and reports the "
              "receipt as disabled, not saved.",
              request={"method": "POST", "path": "/v1/runs",
                       "body": preset_body(save_evidence=True),
                       "server": "variant (EVIDENCE_ENABLED=0)"},
              expected={"status": 200, "evidence.status": "disabled"},
              pass_condition=["the run answers", "the block says disabled"],
              severity="high", run=evidence_off_run)

    # -- the store itself ---------------------------------------------------- #

    def broken_store():
        """A backend whose store directory cannot exist, because a file is in the way."""
        if "store" in _CACHE:
            return _CACHE["store"]
        blocker = Path(ctx.run_dir) / "_store_blocked"
        blocker.write_text("not a directory\n", encoding="utf-8")
        backend = _start(ctx, "broken_store", env_extra={
            "STORE_BACKEND": "file", "STORE_LOCAL_DIR": str(blocker / "store")})
        _CACHE["store"] = backend
        return backend

    def store_run():
        backend = broken_store()
        answer = record(backend.client().request(
            "POST", "/v1/runs", preset_body(save_evidence=True),
            headers(ctx.key("s04/session"), ctx.key("s04/store-run"))),
            "run with an unopenable store")
        checks = honesty_checks(answer, "store down", names=("store", "storage"),
                                status=503, code="UNAVAILABLE")
        checks.append(check("no receipt is claimed on the failure",
                            "saved" not in str(answer.get("text", "")).lower(),
                            answer.get("text", "")[:120]))
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": checks}
    rec.probe("deps/store_unopenable_run", claim="When the store cannot be opened at all, "
              "a run asking for a receipt fails with the documented envelope and names "
              "the store, not 'the request could not be completed'.",
              request={"method": "POST", "path": "/v1/runs",
                       "body": preset_body(save_evidence=True),
                       "server": "STORE_LOCAL_DIR below a regular file"},
              expected={"status": 503, "error.code": "UNAVAILABLE",
                        "message names": "store"},
              pass_condition=["the envelope is documented", "the message names the "
                              "store"], severity="high", run=store_run)

    def store_evidence():
        backend = broken_store()
        answer = record(backend.client().request(
            "GET", "/v1/evidence", headers=headers(ctx.key("s04/session"))),
            "evidence route with an unopenable store")
        checks = honesty_checks(answer, "store down", names=("store", "storage"),
                                status=503, code="UNAVAILABLE")
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": checks}
    rec.probe("deps/store_unopenable_evidence", claim="With the store unopenable, the "
              "evidence route fails with the envelope and says the store failed.",
              request={"method": "GET", "path": "/v1/evidence",
                       "server": "STORE_LOCAL_DIR below a regular file"},
              expected={"status": 503, "error.code": "UNAVAILABLE"},
              pass_condition=["the envelope is documented", "the message names the "
                              "store"], severity="high", run=store_evidence)

    def store_import():
        backend = broken_store()
        answer = record(backend.client().request(
            "POST", "/v1/imports", import_body(),
            headers(ctx.key("s04/session"), ctx.key("s04/store-import"))),
            "import with an unopenable store")
        checks = honesty_checks(answer, "store down", names=("import", "store",
                                                             "storage"),
                                status=503, code="UNAVAILABLE")
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": checks}
    rec.probe("deps/store_unopenable_import", claim="With the store unopenable, an upload "
              "fails with the envelope and names the import or the store.",
              request={"method": "POST", "path": "/v1/imports", "body": import_body(),
                       "server": "STORE_LOCAL_DIR below a regular file"},
              expected={"status": 503, "error.code": "UNAVAILABLE"},
              pass_condition=["the envelope is documented", "the message names the "
                              "failed part"], severity="high", run=store_import)

    def store_scoped():
        backend = broken_store()
        answer = record(backend.client().request("POST", "/v1/runs", preset_body()),
                        "preset run with an unopenable store")
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"],
                           "source": body.get("source")}, "checks": [
            check("a run that needs no store is unaffected by the store being down",
                  answer["status"] == 200, answer["status"]),
            check("and it is still labelled replay",
                  (body.get("source") or {}).get("weather") == "replay",
                  (body.get("source") or {}).get("weather")),
        ]}
    rec.probe("deps/store_unopenable_preset_unaffected", claim="A store failure is "
              "scoped to the store: the run that needs nothing from it still answers.",
              request={"method": "POST", "path": "/v1/runs", "body": preset_body(),
                       "server": "STORE_LOCAL_DIR below a regular file"},
              expected={"status": 200, "source.weather": "replay"},
              pass_condition=["the run answers and is labelled"], severity="high",
              run=store_scoped)

    # -- a store whose document is unreadable -------------------------------- #

    def corrupt_store_backend():
        """A backend whose store file is present but unreadable."""
        if "corrupt" in _CACHE:
            return _CACHE["corrupt"]
        root = Path(ctx.run_dir) / "_store_corrupt"
        root.mkdir(parents=True, exist_ok=True)
        (root / "store.json").write_text("{ not json", encoding="utf-8")
        backend = _start(ctx, "corrupt_store", env_extra={
            "STORE_BACKEND": "file", "STORE_LOCAL_DIR": str(root)})
        _CACHE["corrupt"] = backend
        return backend

    def store_corrupt_run():
        backend = corrupt_store_backend()
        answer = record(backend.client().request(
            "POST", "/v1/runs", preset_body(save_evidence=True),
            headers(ctx.key("s04/session"), ctx.key("s04/corrupt-run"))),
            "run with an unreadable store document")
        body = answer.get("json") or {}
        evidence = body.get("evidence") or {}
        return {"actual": {"status": answer["status"], "evidence": evidence},
                "checks": [
                    check("the run itself still answers", answer["status"] == 200,
                          answer["status"]),
                    check("the receipt reports unavailable, never saved",
                          evidence.get("status") == "unavailable", evidence),
                    check("no receipt id is invented", evidence.get("record_id") is None,
                          evidence.get("record_id")),
                ]}
    rec.probe("deps/store_corrupt_document", claim="A store document that cannot be read "
              "does not fail the run: the receipt reports unavailable, which is the "
              "third documented evidence status.",
              request={"method": "POST", "path": "/v1/runs",
                       "body": preset_body(save_evidence=True),
                       "server": "STORE_LOCAL_DIR holding a corrupt store.json"},
              expected={"status": 200, "evidence.status": "unavailable"},
              pass_condition=["the run answers", "the receipt says unavailable"],
              severity="high", run=store_corrupt_run)

    def store_corrupt_evidence_route():
        backend = corrupt_store_backend()
        answer = record(backend.client().request(
            "GET", "/v1/evidence", headers=headers(ctx.key("s04/session"))),
            "evidence route with an unreadable store document")
        checks = honesty_checks(answer, "store corrupt", names=("store",), status=503,
                                code="UNAVAILABLE")
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": checks}
    rec.probe("deps/store_corrupt_evidence_route", claim="With the store document "
              "unreadable, the evidence route fails and names the store, unlike the case "
              "where the store cannot even be opened.",
              request={"method": "GET", "path": "/v1/evidence",
                       "server": "STORE_LOCAL_DIR holding a corrupt store.json"},
              expected={"status": 503, "error.code": "UNAVAILABLE"},
              pass_condition=["the envelope is documented", "the message names the "
                              "store"], severity="high", run=store_corrupt_evidence_route)

    # -- the data files a preset needs -------------------------------------- #

    def repo_copy():
        """One throwaway copy of the repo, so a data file can be broken for real."""
        if "copy" in _CACHE:
            return _CACHE["copy"]
        target = Path(ctx.run_dir) / "_repo_broken"
        shutil.copytree(ctx.repo, target, ignore=shutil.ignore_patterns(*REPO_IGNORE))
        _CACHE["copy"] = target
        return target

    def preset_data_unreadable():
        copy = repo_copy()
        (copy / "data" / "presets.json").write_text("{ not json", encoding="utf-8")
        backend = _start(ctx, "broken_presets", repo=copy, env_extra={
            "STORE_BACKEND": "file", "STORE_LOCAL_DIR": str(copy / "_store")})
        answer = record(backend.client().request("POST", "/v1/runs", preset_body()),
                        "preset run with unreadable preset data")
        checks = honesty_checks(answer, "preset data", names=("preset",), status=503,
                                code="UNAVAILABLE")
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": checks}
    rec.probe("deps/preset_data_unreadable", claim="A corrupt preset file is an outage "
              "that says the preset data is unavailable, not a crash or a guess.",
              request={"method": "POST", "path": "/v1/runs", "body": preset_body(),
                       "server": "a copy of the repo with data/presets.json corrupt"},
              expected={"status": 503, "error.code": "UNAVAILABLE"},
              pass_condition=["the envelope is documented", "the message names the "
                              "preset data"], severity="high", run=preset_data_unreadable)

    def _restore(copy, name):
        (copy / "data" / name).write_text(
            (Path(ctx.repo) / "data" / name).read_text(encoding="utf-8"),
            encoding="utf-8")

    def _corrupt(ctx, rec, name, data_file, probe_id, claim, label, backend_name,
                 store_name, severity="high"):
        """Corrupt one data file in the throwaway copy and read the failure."""
        copy = repo_copy()
        _restore(copy, "presets.json")
        target = copy / "data" / data_file
        if not target.is_file():
            from ...harness.probe import Skip
            raise Skip("data/" + data_file + " is not in this checkout, so it cannot "
                       "be corrupted here")
        target.write_text("{ truncated", encoding="utf-8")
        backend = _start(ctx, backend_name, repo=copy, env_extra={
            "STORE_BACKEND": "file", "STORE_LOCAL_DIR": str(copy / store_name)})
        answer = record(backend.client().request("POST", "/v1/runs", preset_body()),
                        label)

        def body():
            checks = honesty_checks(answer, label, names=("fixture", "weather", "replay",
                                                          "manifest", "data"),
                                    status=503, code="UNAVAILABLE")
            return {"actual": {"status": answer["status"], "body": answer.get("json")},
                    "checks": checks}
        rec.probe(probe_id, claim=claim,
                  request={"method": "POST", "path": "/v1/runs", "body": preset_body(),
                           "server": "a copy of the repo with data/" + data_file
                           + " corrupt"},
                  expected={"status": 503, "error.code": "UNAVAILABLE"},
                  pass_condition=["the envelope is documented",
                                  "the message names what failed"],
                  severity=severity, run=body)

    def replay_unreadable():
        _corrupt(ctx, rec, "replay", "fog-weather.json",
                 "deps/replay_fixture_unreadable",
                 "A corrupt pinned weather fixture is an outage that names the fixture, "
                 "not a silent empty forecast.",
                 "preset run with an unreadable replay fixture", "broken_fixture",
                 "_store2")
    replay_unreadable()

    def manifest_unreadable():
        _corrupt(ctx, rec, "manifest", "manifest.json",
                 "deps/replay_manifest_unreadable",
                 "A corrupt fixture manifest is an outage that names the manifest, not a "
                 "run with invented provenance.",
                 "preset run with an unreadable manifest", "broken_manifest", "_store3")
    manifest_unreadable()


_CACHE = {}
