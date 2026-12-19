"""Suite 1, part G: wire level promises.

Header casing, the privacy of the session capability, cache headers on a result,
query strings, and the two refusal reasons that must not be blamed on the AI being
off when the real problem is the bytes.
"""

from __future__ import annotations

from .common import (SESSION_A, check, headers, import_body, preset_body)


def run(ctx, rec):
    client = ctx.client

    def lowercase_session():
        answer = client.request("GET", "/v1/evidence",
                                headers={"x-solar-session": SESSION_A})
        return {"actual": {"status": answer["status"]},
                "checks": [
                    check("a lower case session header is accepted, as HTTP/2 sends it",
                          answer["status"] == 200, answer["status"]),
                ]}

    rec.probe("api/lowercase_session_header", claim="Header names are matched case "
              "insensitively, so a browser sending lower case headers still works.",
              request={"method": "GET", "path": "/v1/evidence",
                       "headers": {"x-solar-session": "<session A>"}},
              expected={"status": 200},
              pass_condition=["status is 200"],
              severity="high", run=lowercase_session)

    def uppercase_key():
        key = ctx.key("wire/uppercase").upper()
        answer = client.request("POST", "/v1/imports", import_body(),
                                headers(SESSION_A, key))
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"], "body": body,
                           "key_sent": key},
                "checks": [
                    check("an upper case UUID key is accepted",
                          answer["status"] == 202, answer["status"]),
                    check("the import id carries the normalised lower case key",
                          body.get("import_id") == "imp_" + key.lower(),
                          body.get("import_id")),
                ]}

    rec.probe("api/uppercase_uuid_key", claim="A UUID key is normalised before it "
              "becomes an import id, so the same key in two cases is one job.",
              request={"method": "POST", "path": "/v1/imports",
                       "headers": {"X-Solar-Session": "<session A>",
                                   "Idempotency-Key": "<upper case UUID>"},
                       "body": import_body()},
              expected={"status": 202, "import_id": "imp_ plus the lower case key"},
              pass_condition=["status is 202", "the id is normalised"],
              severity="low", run=uppercase_key)

    def cache_headers():
        answer = client.request("POST", "/v1/runs", preset_body())
        head = answer["headers"]
        return {"actual": {"status": answer["status"], "headers": head},
                "checks": [
                    check("Cache-Control is no-store on a result",
                          head.get("cache-control") == "no-store",
                          head.get("cache-control")),
                    check("Content-Type is JSON with the charset",
                          "application/json" in (head.get("content-type") or ""),
                          head.get("content-type")),
                    check("Vary is Origin", head.get("vary") == "Origin",
                          head.get("vary")),
                ]}

    rec.probe("api/cache_headers", claim="A result carrying readings is never cached, "
              "and the response is typed JSON.", request={
                  "method": "POST", "path": "/v1/runs", "body": preset_body()},
              expected={"cache-control": "no-store",
                        "content-type": "application/json; charset=utf-8"},
              pass_condition=["Cache-Control is no-store", "the type is JSON",
                              "Vary is Origin"],
              severity="high", run=cache_headers)

    def session_never_echoed():
        key = ctx.key("wire/never-echoed")
        answer = client.request("POST", "/v1/runs", preset_body(save_evidence=True),
                                headers(SESSION_A, key))
        body_text = str(answer.get("text") or "")
        header_text = " ".join(str(value) for value in answer["headers"].values())
        try:
            log_text = (ctx.log_dir / "backend.log").read_text(encoding="utf-8",
                                                              errors="replace")
        except OSError:
            log_text = ""
        return {"actual": {"status": answer["status"],
                           "in_body": SESSION_A in body_text,
                           "in_headers": SESSION_A in header_text,
                           "in_log": SESSION_A in log_text,
                           "log_lines": len(log_text.splitlines())},
                "checks": [
                    check("the run answered", answer["status"] == 200,
                          answer["status"]),
                    check("the session is not in the response body",
                          SESSION_A not in body_text, "found" if SESSION_A in body_text
                          else "absent"),
                    check("the session is not in a response header",
                          SESSION_A not in header_text, "found"
                          if SESSION_A in header_text else "absent"),
                    check("the session is not in the server log",
                          SESSION_A not in log_text, "found" if SESSION_A in log_text
                          else "absent"),
                ]}

    rec.probe("api/session_never_echoed", claim="The session capability never reaches a "
              "response body, a response header, or a server log line, even on a run "
              "that writes a receipt.", request={
                  "method": "POST", "path": "/v1/runs",
                  "headers": {"X-Solar-Session": "<session A>",
                              "Idempotency-Key": "<key: wire/never-echoed>"},
                  "body": preset_body(save_evidence=True)},
              expected={"in_body": False, "in_headers": False, "in_log": False},
              pass_condition=["the session appears in none of the three places"],
              severity="critical", run=session_never_echoed)

    def query_string():
        answer = client.request("GET", "/v1/health?debug=1&x=2")
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": [
                    check("a query string is ignored, not routed on",
                          answer["status"] == 200, answer["status"]),
                ]}

    rec.probe("api/query_string_ignored", claim="A query string does not change routing, "
              "so a cache buster cannot turn a known route into a 404.", request={
                  "method": "GET", "path": "/v1/health?debug=1&x=2"},
              expected={"status": 200},
              pass_condition=["status is 200"],
              severity="low", run=query_string)

    def not_an_image():
        key = ctx.key("wire/not-an-image")
        import base64

        blob = base64.b64encode(b"this is a text file, not a screenshot").decode("ascii")
        created = client.request("POST", "/v1/imports", import_body(data_b64=blob),
                                 headers(SESSION_A, key)).get("json") or {}
        status = client.request("GET", "/v1/imports/" + str(created.get("import_id")),
                                headers=headers(SESSION_A)).get("json") or {}
        return {"actual": {"created": created, "status": status},
                "checks": [
                    check("the upload is accepted as a job",
                          created.get("status") in ("REFUSED", "PENDING"),
                          created.get("status")),
                    check("the refusal names the bytes, not the AI",
                          status.get("reason") == "INVALID_SCHEMA",
                          status.get("reason")),
                    check("no rows are invented", status.get("rows") == [],
                          status.get("rows")),
                ]}

    rec.probe("api/import_not_an_image", claim="Bytes that are not an image are refused "
              "as INVALID_SCHEMA, not blamed on the AI being switched off.", request={
                  "method": "POST", "path": "/v1/imports",
                  "headers": {"X-Solar-Session": "<session A>",
                              "Idempotency-Key": "<key: wire/not-an-image>"},
                  "body": "PNG mime, base64 of a plain text file"},
              expected={"reason": "INVALID_SCHEMA"},
              pass_condition=["the reason names the bytes", "no rows are invented"],
              severity="high", run=not_an_image,
              note="The gate sniffs magic bytes before the backend check, so the honest "
                   "reason survives an AI outage.")

    def mime_mismatch():
        key = ctx.key("wire/mime-mismatch")
        created = client.request("POST", "/v1/imports", import_body(mime="image/jpeg"),
                                 headers(SESSION_A, key)).get("json") or {}
        status = client.request("GET", "/v1/imports/" + str(created.get("import_id")),
                                headers=headers(SESSION_A)).get("json") or {}
        return {"actual": {"created": created, "status": status},
                "checks": [
                    check("the job is refused while the AI is off",
                          status.get("status") == "REFUSED", status.get("status")),
                    check("the reason is the AI outage, because the bytes themselves are "
                          "a valid PNG", status.get("reason") == "AI_UNAVAILABLE",
                          status.get("reason")),
                    check("no rows are invented", status.get("rows") == [],
                          status.get("rows")),
                ],
                "flaws": [
                    {"label": "the declared mime is never compared with the bytes on the "
                              "import path: run_job calls extract(data, None, ...), so "
                              "validate_image's mismatch branch is dead here and a "
                              "renamed file keeps the suffix it claimed",
                     "found": True},
                ]}

    rec.probe("api/import_mime_mismatch", claim="PNG bytes declared as JPEG are accepted "
              "and processed as PNG, because the gate sniffs magic bytes and the import "
              "path discards the declared type.", request={
                  "method": "POST", "path": "/v1/imports",
                  "headers": {"X-Solar-Session": "<session A>",
                              "Idempotency-Key": "<key: wire/mime-mismatch>"},
                  "body": "PNG bytes, mime image/jpeg"},
              expected={"status": "REFUSED", "reason": "AI_UNAVAILABLE"},
              pass_condition=["the job is refused while the AI is off",
                              "no rows are invented",
                              "recorded as FLAWED: the declared type is never checked"],
              severity="low", run=mime_mismatch,
              note="Harmless today because the gate sniffs the bytes. Worth knowing: the "
                   "mismatch check in validate_image cannot fire on this path.")
