"""Suite 1, part A: the route surface and CORS.

Five routes exist in the shipped contract: GET /v1/health, POST /v1/runs,
POST /v1/imports, GET /v1/imports/{id}, GET /v1/evidence. Everything else must
fail through the same v1 error envelope. These probes bind to those routes over
real HTTP against the local server, not to the handler function.
"""

from __future__ import annotations

from .common import (SESSION_A, check, csv_body, flaw, headers, import_body,
                     preset_body, live_body)

ORIGIN_DEV = "http://localhost:5173"
ORIGIN_PAGES = "https://anjney-lawaniya.github.io"
ORIGIN_STRANGER = "https://not-the-pages.example"

RESULT_KEYS = ["v", "run_id", "model_rev", "as_of", "source", "history_days",
               "forecast", "backup", "wash", "shift", "action", "brief", "evidence",
               "warnings"]
HEALTH_KEYS = ["v", "ok", "build", "ai_enabled", "workflow_enabled",
               "evidence_enabled"]


def run(ctx, rec):
    client = ctx.client

    # -- the five routes ---------------------------------------------------- #

    def health():
        answer = client.request("GET", "/v1/health")
        body = answer.get("json") or {}
        return {"actual": answer,
                "checks": [
                    check("status == 200", answer["status"] == 200, answer["status"]),
                    check("body keys are the HealthResponse set",
                          sorted(body) == sorted(HEALTH_KEYS), sorted(body)),
                    check("v == 1", body.get("v") == 1, body.get("v")),
                    check("ok is true", body.get("ok") is True, body.get("ok")),
                    check("ai_enabled is false in this configuration",
                          body.get("ai_enabled") is False, body.get("ai_enabled")),
                    check("workflow_enabled is false (Plan B, no state machine)",
                          body.get("workflow_enabled") is False,
                          body.get("workflow_enabled")),
                    check("evidence_enabled is true by default",
                          body.get("evidence_enabled") is True,
                          body.get("evidence_enabled")),
                ]}

    rec.probe("api/health_200", claim="GET /v1/health answers 200 with the six "
              "documented capability flags and no extra key.", request={
                  "method": "GET", "path": "/v1/health", "headers": {}, "body": None},
              expected={"status": 200, "body_keys": HEALTH_KEYS, "v": 1, "ok": True},
              pass_condition=["status is 200",
                              "body keys equal the HealthResponse interface exactly",
                              "the three flags match this run's environment"],
              severity="high", run=health)

    def runs_preset():
        answer = client.request("POST", "/v1/runs", preset_body())
        body = answer.get("json") or {}
        forecast = body.get("forecast")
        return {"actual": {"status": answer["status"],
                           "keys": list(body) if isinstance(body, dict) else None,
                           "source": body.get("source"),
                           "action": body.get("action"),
                           "history_days": len(body.get("history_days") or []),
                           "forecast_rows": None if forecast is None else len(forecast),
                           "warnings": body.get("warnings")},
                "checks": [
                    check("status == 200", answer["status"] == 200, answer["status"]),
                    check("top level keys are exactly the section 5 result set",
                          list(body) == RESULT_KEYS, list(body)),
                    check("source.weather is replay for the pinned preset",
                          (body.get("source") or {}).get("weather") == "replay",
                          (body.get("source") or {}).get("weather")),
                    check("forecast is 72 rows", len(forecast or []) == 72,
                          None if forecast is None else len(forecast)),
                    check("history_days is 3 rows before the preset clock",
                          len(body.get("history_days") or []) == 3,
                          len(body.get("history_days") or [])),
                    check("run_id starts with run_",
                          str(body.get("run_id", "")).startswith("run_"),
                          body.get("run_id")),
                    check("action.code is a documented code",
                          (body.get("action") or {}).get("code") in
                          ["LOAD_REDUCE", "PRECHARGE_ADVISED", "UNEXPLAINED_REPEAT",
                           "WASH_QUOTE", "RAIN_WAIT", "SHIFT_LOAD",
                           "NO_URGENT_ACTION", "NEEDS_INPUT"],
                          (body.get("action") or {}).get("code")),
                    check("brief carries both languages",
                          bool((body.get("brief") or {}).get("en"))
                          and bool((body.get("brief") or {}).get("hi")),
                          body.get("brief")),
                ]}

    rec.probe("api/runs_preset_200", claim="POST /v1/runs with the locked delhi-fog "
              "preset answers 200 and satisfies the frozen result shape without a "
              "session or a key.", request={
                  "method": "POST", "path": "/v1/runs", "headers": {},
                  "body": preset_body()},
              expected={"status": 200, "body_keys": RESULT_KEYS,
                        "source.weather": "replay", "forecast_rows": 72},
              pass_condition=["status is 200",
                              "top level keys equal RESULT_KEYS in order",
                              "forecast has exactly 72 rows",
                              "the preset is labelled replay, never live"],
              severity="critical", run=runs_preset)

    def imports_accepted():
        key = ctx.key("imports_accepted")
        answer = client.request("POST", "/v1/imports", import_body(),
                                headers(SESSION_A, key))
        body = answer.get("json") or {}
        return {"actual": answer,
                "checks": [
                    check("status == 202", answer["status"] == 202, answer["status"]),
                    check("body keys are v, import_id, status",
                          sorted(body) == ["import_id", "status", "v"], sorted(body)),
                    check("import_id is imp_ plus the idempotency key",
                          body.get("import_id") == "imp_" + key, body.get("import_id")),
                    check("status is one of the three documented wire values",
                          body.get("status") in ("PENDING", "REVIEW_REQUIRED", "REFUSED"),
                          body.get("status")),
                    check("status is REFUSED because AI is off in this configuration",
                          body.get("status") == "REFUSED", body.get("status")),
                ]}

    rec.probe("api/imports_202", claim="POST /v1/imports with a valid PNG, a session "
              "and a key answers 202 with exactly three fields, and refuses honestly "
              "with AI off instead of pretending a job is running.", request={
                  "method": "POST", "path": "/v1/imports",
                  "headers": headers(SESSION_A, "<key: imports_accepted>"),
                  "body": import_body()},
              expected={"status": 202, "body_keys": ["import_id", "status", "v"],
                        "status": "REFUSED"},
              pass_condition=["status is 202",
                              "body has exactly v, import_id, status",
                              "import_id is imp_ plus the key",
                              "the status is a documented wire value"],
              severity="critical", run=imports_accepted)

    def import_status_route():
        key = ctx.key("import_status_route")
        created = client.request("POST", "/v1/imports", import_body(),
                                 headers(SESSION_A, key)).get("json") or {}
        import_id = created.get("import_id")
        answer = client.request("GET", "/v1/imports/" + str(import_id),
                                headers(SESSION_A))
        body = answer.get("json") or {}
        return {"actual": answer,
                "checks": [
                    check("status == 200", answer["status"] == 200, answer["status"]),
                    check("body keys are v, import_id, status, reason, rows",
                          sorted(body) == ["import_id", "reason", "rows", "status", "v"],
                          sorted(body)),
                    check("status is REFUSED", body.get("status") == "REFUSED",
                          body.get("status")),
                    check("reason is AI_UNAVAILABLE", body.get("reason") == "AI_UNAVAILABLE",
                          body.get("reason")),
                    check("rows is empty on a refusal", body.get("rows") == [],
                          body.get("rows")),
                ]}

    rec.probe("api/import_status_200", claim="GET /v1/imports/{id} returns the five "
              "documented fields and reports the refusal reason instead of empty "
              "success.", request={"method": "GET", "path": "/v1/imports/<id>",
                                   "headers": headers(SESSION_A), "body": None},
              expected={"status": 200, "body_keys": ["import_id", "reason", "rows",
                                                     "status", "v"],
                        "status": "REFUSED", "reason": "AI_UNAVAILABLE"},
              pass_condition=["status is 200",
                              "the five keys are present and no others",
                              "a refusal carries a reason code and no rows"],
              severity="critical", run=import_status_route)

    def evidence_route():
        answer = client.request("GET", "/v1/evidence", headers(SESSION_A))
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"], "body": body},
                "checks": [
                    check("status == 200", answer["status"] == 200, answer["status"]),
                    check("body keys are v and items",
                          sorted(body) == ["items", "v"], sorted(body)),
                    check("items is a list", isinstance(body.get("items"), list),
                          type(body.get("items")).__name__),
                ]}

    rec.probe("api/evidence_200", claim="GET /v1/evidence answers 200 with v and an "
              "items list for a session that has written nothing.", request={
                  "method": "GET", "path": "/v1/evidence",
                  "headers": headers(SESSION_A), "body": None},
              expected={"status": 200, "body_keys": ["items", "v"]},
              pass_condition=["status is 200", "body has exactly v and items",
                              "items is a list"],
              severity="high", run=evidence_route)

    # -- methods, paths, trailing slashes ---------------------------------- #

    def wrong_method():
        answer = client.request("GET", "/v1/runs")
        body = answer.get("json") or {}
        return {"actual": answer,
                "checks": [
                    check("status == 404 as the route table documents",
                          answer["status"] == 404, answer["status"]),
                    check("the failure uses the v1 envelope",
                          (body.get("error") or {}).get("code") == "NOT_FOUND",
                          body.get("error")),
                ],
                "flaws": [
                    flaw("405 Method Not Allowed is never produced: a wrong verb on "
                         "a known route reads as an unknown route", True),
                ]}

    rec.probe("api/wrong_method_404", claim="A GET on the POST-only /v1/runs is "
              "answered 404 through the v1 envelope. 405 is unreachable, so a client "
              "cannot tell a wrong verb from a wrong path.", request={
                  "method": "GET", "path": "/v1/runs", "headers": {}, "body": None},
              expected={"status": 404, "error.code": "NOT_FOUND",
                        "strict_status": 405},
              pass_condition=["status is 404 with error.code NOT_FOUND",
                              "recorded as FLAWED because RFC 9110 asks for 405 here"],
              severity="low", run=wrong_method)

    def options_preflight():
        answer = client.request("OPTIONS", "/v1/runs", headers(origin=ORIGIN_DEV))
        head = answer["headers"]
        return {"actual": {"status": answer["status"], "headers": head},
                "checks": [
                    check("status == 204", answer["status"] == 204, answer["status"]),
                    check("Access-Control-Allow-Origin echoes the dev origin",
                          head.get("access-control-allow-origin") == ORIGIN_DEV,
                          head.get("access-control-allow-origin")),
                    check("methods include GET, POST and OPTIONS",
                          set(("get", "post", "options")) <=
                          set(x.strip().lower() for x in
                              (head.get("access-control-allow-methods") or "").split(",")),
                          head.get("access-control-allow-methods")),
                    check("the session and key headers are allowed",
                          "x-solar-session" in
                          (head.get("access-control-allow-headers") or "").lower()
                          and "idempotency-key" in
                          (head.get("access-control-allow-headers") or "").lower(),
                          head.get("access-control-allow-headers")),
                    check("Vary is Origin", head.get("vary") == "Origin",
                          head.get("vary")),
                ]}

    rec.probe("api/preflight_dev_origin", claim="A preflight from the dev origin is "
              "answered 204 with the origin echoed and the session header allowed.",
              request={"method": "OPTIONS", "path": "/v1/runs",
                       "headers": {"Origin": ORIGIN_DEV}, "body": None},
              expected={"status": 204, "access-control-allow-origin": ORIGIN_DEV,
                        "access-control-allow-headers": "contains X-Solar-Session"},
              pass_condition=["status is 204", "the origin is echoed",
                              "both custom headers are allowed", "Vary is Origin"],
              severity="high", run=options_preflight)

    def preflight_pages():
        answer = client.request("OPTIONS", "/v1/imports", headers(origin=ORIGIN_PAGES))
        head = answer["headers"]
        return {"actual": {"status": answer["status"], "headers": head},
                "checks": [
                    check("status == 204", answer["status"] == 204, answer["status"]),
                    check("the GitHub Pages origin is allowed",
                          head.get("access-control-allow-origin") == ORIGIN_PAGES,
                          head.get("access-control-allow-origin")),
                ]}

    rec.probe("api/preflight_pages_origin", claim="The deployed frontend origin "
              "(GitHub Pages) is allowed, not only localhost.", request={
                  "method": "OPTIONS", "path": "/v1/imports",
                  "headers": {"Origin": ORIGIN_PAGES}, "body": None},
              expected={"status": 204, "access-control-allow-origin": ORIGIN_PAGES},
              pass_condition=["status is 204", "the Pages origin is echoed back"],
              severity="critical", run=preflight_pages)

    def preflight_stranger():
        answer = client.request("OPTIONS", "/v1/runs", headers(origin=ORIGIN_STRANGER))
        head = answer["headers"]
        return {"actual": {"status": answer["status"], "headers": head},
                "checks": [
                    check("no allow-origin header for an unknown origin",
                          "access-control-allow-origin" not in head,
                          head.get("access-control-allow-origin")),
                    check("Vary is Origin", head.get("vary") == "Origin",
                          head.get("vary")),
                ]}

    rec.probe("api/preflight_stranger_origin", claim="An origin outside the allowlist "
              "gets no allow header, so a stranger's page cannot read the answer.",
              request={"method": "OPTIONS", "path": "/v1/runs",
                       "headers": {"Origin": ORIGIN_STRANGER}, "body": None},
              expected={"status": 204, "access-control-allow-origin": None},
              pass_condition=["no access-control-allow-origin header is sent",
                              "Vary is Origin"],
              severity="critical", run=preflight_stranger)

    def cors_on_error():
        answer = client.request("POST", "/v1/runs", {"v": 2},
                                headers(origin=ORIGIN_PAGES))
        head = answer["headers"]
        return {"actual": {"status": answer["status"], "headers": head,
                           "body": answer.get("json")},
                "checks": [
                    check("status == 400", answer["status"] == 400, answer["status"]),
                    check("the error still carries the allow header",
                          head.get("access-control-allow-origin") == ORIGIN_PAGES,
                          head.get("access-control-allow-origin")),
                    check("the error body is the v1 envelope",
                          (answer.get("json") or {}).get("error", {}).get("code")
                          == "BAD_REQUEST", answer.get("json")),
                ]}

    rec.probe("api/cors_on_error", claim="An error from the deployed origin still "
              "carries CORS, so the browser can read the reason instead of seeing an "
              "opaque network failure.", request={
                  "method": "POST", "path": "/v1/runs",
                  "headers": {"Origin": ORIGIN_PAGES}, "body": {"v": 2}},
              expected={"status": 400, "access-control-allow-origin": ORIGIN_PAGES},
              pass_condition=["status is 400", "the allow header is present on the "
                              "error response", "the body is the v1 envelope"],
              severity="high", run=cors_on_error)

    def trailing_slash():
        answer = client.request("GET", "/v1/health/")
        return {"actual": {"status": answer["status"]},
                "checks": [
                    check("status == 200 for /v1/health/",
                          answer["status"] == 200, answer["status"]),
                ],
                "flaws": [
                    flaw("a trailing slash is silently accepted rather than "
                         "redirected or refused; two spellings of one route", True),
                ]}

    rec.probe("api/trailing_slash", claim="A trailing slash on /v1/health is accepted "
              "because empty path segments are dropped.", request={
                  "method": "GET", "path": "/v1/health/", "headers": {}, "body": None},
              expected={"status": 200, "strict_status": 404},
              pass_condition=["the documented behaviour (200) is what happens",
                              "recorded as FLAWED: the route has two spellings"],
              severity="low", run=trailing_slash)

    def unknown_paths():
        cases = {}
        for path in ("/v1/nope", "/v1", "/", "/v2/health", "/v1/runs/extra",
                     "/v1/imports"):
            answer = client.request("GET", path)
            cases[path] = {"status": answer["status"],
                           "code": (answer.get("json") or {}).get("error", {}).get("code")}
        return {"actual": cases,
                "checks": [check(path + " is 404 NOT_FOUND",
                                 case["status"] == 404 and case["code"] == "NOT_FOUND",
                                 case) for path, case in cases.items()]}

    rec.probe("api/unknown_paths_404", claim="Every path outside the five routes "
              "answers 404 through the envelope, never a stack trace or an HTML page.",
              request={"method": "GET", "paths": ["/v1/nope", "/v1", "/", "/v2/health",
                                                  "/v1/runs/extra", "/v1/imports"],
                       "body": None},
              expected={"status": 404, "error.code": "NOT_FOUND"},
              pass_condition=["each path answers 404", "each body is the v1 envelope"],
              severity="high", run=unknown_paths)

    def options_unknown():
        answer = client.request("OPTIONS", "/v1/nope", headers(origin=ORIGIN_DEV))
        return {"actual": {"status": answer["status"], "headers": answer["headers"]},
                "checks": [
                    check("status == 204 even for an unknown route",
                          answer["status"] == 204, answer["status"]),
                ],
                "flaws": [
                    flaw("OPTIONS answers 204 before the route is matched, so the "
                         "preflight cannot reveal a wrong path", True),
                ]}

    rec.probe("api/options_unknown_route", claim="OPTIONS is answered before routing, "
              "so any path gets a 204 preflight.", request={
                  "method": "OPTIONS", "path": "/v1/nope",
                  "headers": {"Origin": ORIGIN_DEV}, "body": None},
              expected={"status": 204},
              pass_condition=["status is 204", "recorded as FLAWED: the preflight "
                              "does not distinguish a real route"],
              severity="low", run=options_unknown)

    def unimplemented_verb():
        cases = {}
        for method in ("PUT", "DELETE", "PATCH", "HEAD"):
            answer = client.request(method, "/v1/runs", None if method == "HEAD"
                                    else preset_body())
            body = answer.get("json") or {}
            cases[method] = {"status": answer["status"],
                             "code": (body.get("error") or {}).get("code"),
                             "transport_error": answer.get("error"),
                             "first_line": (answer.get("text") or "").splitlines()[:1]}
        checks = []
        for method, case in cases.items():
            if method == "HEAD":
                # A HEAD answer has the status and the headers of the GET and no body,
                # so there is no envelope to read. What must not happen is the HTML
                # page http.server used to send, or a dropped connection.
                checks.append(check("HEAD answers 404 with no body and no HTML page",
                                    case["status"] == 404
                                    and case["transport_error"] is None
                                    and not any("<html" in line.lower()
                                                for line in case["first_line"]),
                                    case))
            else:
                checks.append(check(method + " answers 404 NOT_FOUND in the v1 envelope",
                                    case["status"] == 404
                                    and case["code"] == "NOT_FOUND", case))
        return {"actual": cases, "checks": checks}

    rec.probe("api/unimplemented_verb", claim="A verb the API does not route (PUT, "
              "DELETE, PATCH, HEAD) answers 404 through the v1 envelope on the local "
              "server, exactly as it does on the Lambda.", request={
                  "method": "PUT, DELETE, PATCH, HEAD", "path": "/v1/runs",
                  "headers": {}, "body": preset_body()},
              expected={"status": 404, "error.code": "NOT_FOUND"},
              pass_condition=["every unrouted verb answers 404 with error.code "
                              "NOT_FOUND", "no verb is answered by http.server itself"],
              severity="medium", run=unimplemented_verb,
              note="Before the fix the local server answered 501 with an HTML page and "
                   "no CORS headers, which is a different contract from the deployed "
                   "Lambda on the server the demo runs on.")

    def live_offline():
        answer = client.request("POST", "/v1/runs", live_body())
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"], "body": body},
                "checks": [
                    check("status == 503 with no weather provider reachable",
                          answer["status"] == 503, answer["status"]),
                    check("error.code is UNAVAILABLE",
                          (body.get("error") or {}).get("code") == "UNAVAILABLE",
                          body.get("error")),
                    check("the message names the site, not a stack trace",
                          "site" in str((body.get("error") or {}).get("message", "")).lower(),
                          (body.get("error") or {}).get("message")),
                ]}

    rec.probe("api/live_offline_503", claim="A live run with the weather provider "
              "unreachable fails as UNAVAILABLE with a safe message and never invents "
              "a forecast.", request={"method": "POST", "path": "/v1/runs",
                                      "headers": {}, "body": live_body()},
              expected={"status": 503, "error.code": "UNAVAILABLE"},
              pass_condition=["status is 503", "the code is UNAVAILABLE",
                              "the message is safe and specific"],
              severity="critical", run=live_offline,
              note="The harness runs the backend with a dead proxy, so this probe is "
                   "deterministic and needs no network.")

    def csv_offline_replay():
        answer = client.request("POST", "/v1/runs", csv_body())
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"],
                           "source": body.get("source"),
                           "history_days": len(body.get("history_days") or []),
                           "warnings": body.get("warnings")},
                "checks": [
                    check("status == 200", answer["status"] == 200, answer["status"]),
                    check("labelled replay, never live",
                          (body.get("source") or {}).get("weather") == "replay",
                          (body.get("source") or {}).get("weather")),
                    check("telemetry is observed", (body.get("source") or {}).get(
                        "telemetry") == "observed",
                        (body.get("source") or {}).get("telemetry")),
                    check("REPLAY is in the warnings", "REPLAY" in (body.get("warnings") or []),
                          body.get("warnings")),
                    check("three observed days reach the ledger",
                          len(body.get("history_days") or []) == 3,
                          len(body.get("history_days") or [])),
                ]}

    rec.probe("api/csv_offline_replay", claim="A CSV run inside the pinned fixture "
              "window still answers when the archive is unreachable, labelled replay "
              "with the REPLAY warning.", request={
                  "method": "POST", "path": "/v1/runs", "headers": {},
                  "body": csv_body()},
              expected={"status": 200, "source.weather": "replay",
                        "warnings": "contains REPLAY", "history_days": 3},
              pass_condition=["status is 200", "the label says replay",
                              "the REPLAY warning is present",
                              "every observed day reaches the ledger"],
              severity="high", run=csv_offline_replay)
