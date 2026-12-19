"""The Lambda error envelope, on the deployed function.

The browser turns `error.code` into a sentence, so every failure the API can produce
has to arrive as `{"v":1,"error":{"code","field","message"}}` with one of the five
documented codes. Anything else, an HTML 501, a bare `{"message": ...}`, a traceback,
is a page that cannot explain itself.

Two limits are outside the Lambda and are reported as such: API Gateway rejects a body
over 10 MB before the function runs, so that refusal is the gateway's own text with no
CORS header. That is a real hole for a browser, and it is not something the handler can
fix, so it is recorded as FLAWED with the cause rather than blamed on the code.
"""

from __future__ import annotations

import json

from qa.harness.probe import Skip

from . import bodies, net
from .helpers import check, flaw, one_line

SESSION = "3f1c8f7e-5a2b-4c9d-8e1f-2a3b4c5d6e7f"
KEY = "9a8b7c6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d"
CODES = ["BAD_REQUEST", "NOT_FOUND", "TOO_LARGE", "LIMIT", "UNAVAILABLE"]
SUSPECT = ("traceback", "botocore", "boto3", "File \"", ".py\", line", "stack",
           "AccessDenied", "open-meteo", "amazonaws.com/2015")


def _envelope(answer):
    body = answer.json if isinstance(answer.json, dict) else {}
    return body, body.get("error") if isinstance(body.get("error"), dict) else {}


def run(ctx, rec):
    ok, reason = net.reachable()
    if not ok:
        for probe_id, claim in (
            ("s11/envelope_404", "An unknown route returns the v1 error envelope."),
            ("s11/envelope_400", "A malformed body returns the v1 error envelope."),
            ("s11/envelope_413", "An oversized image returns 413 in the v1 envelope."),
            ("s11/envelope_unsupported_verb", "An unsupported verb returns the v1 envelope."),
            ("s11/envelope_local_verb_parity", "Deployed and local agree on an unsupported verb."),
            ("s11/envelope_no_internals", "No error response leaks internals."),
            ("s11/envelope_gateway_413", "A body over the gateway limit still reaches the client "
                                         "as a readable refusal."),
        ):
            rec.probe(probe_id, claim=claim, request={"url": net.API_BASE},
                      expected={"reachable": True}, pass_condition=["the endpoint answers"],
                      severity="high", run=lambda reason=reason: (_ for _ in ()).throw(Skip(reason)))
        return

    missing = net.api("/v1/nope", headers={"Origin": net.PAGES_ORIGIN})

    def envelope_404():
        body, error = _envelope(missing)
        checks = [
            check("status is 404", missing.status == 404, missing.status),
            check("the body has v and error only", sorted(body) == ["error", "v"], sorted(body)),
            check("v is 1", body.get("v") == 1, body.get("v")),
            check("the code is NOT_FOUND", error.get("code") == "NOT_FOUND", error),
            check("the field is null", error.get("field") is None, error.get("field")),
            check("the message is a sentence, not a stack",
                  isinstance(error.get("message"), str) and 0 < len(error["message"]) < 200,
                  error.get("message")),
            check("the error is JSON", "application/json" in missing.header("content-type"),
                  missing.header("content-type")),
            check("the error carries CORS",
                  missing.header("access-control-allow-origin") == net.PAGES_ORIGIN,
                  missing.header("access-control-allow-origin")),
        ]
        return {"actual": missing.summary() | {"body": body}, "checks": checks}

    rec.probe("s11/envelope_404",
              claim="An unknown route on the deployed API returns 404 in the documented v1 "
                    "error envelope, with CORS, not an API Gateway HTML page.",
              request={"method": "GET", "url": net.API_BASE + "/v1/nope",
                       "headers": {"Origin": net.PAGES_ORIGIN}},
              expected={"status": 404, "body": {"v": 1, "error": {"code": "NOT_FOUND",
                                                                  "field": None,
                                                                  "message": "<sentence>"}}},
              pass_condition=["404", "exactly v and error", "code NOT_FOUND", "field null",
                              "a short sentence", "JSON content type", "CORS present"],
              severity="critical", run=envelope_404)

    malformed = net.api("/v1/runs", method="POST", body=b"{not json",
                        headers={"Origin": net.PAGES_ORIGIN, "Content-Type": "application/json"})

    def envelope_400():
        body, error = _envelope(malformed)
        checks = [
            check("status is 400", malformed.status == 400, malformed.status),
            check("the code is BAD_REQUEST", error.get("code") == "BAD_REQUEST", error),
            check("the field names the body", error.get("field") == "body", error.get("field")),
            check("no traceback in the message", not any(
                word.lower() in str(error.get("message", "")).lower() for word in SUSPECT),
                error.get("message")),
        ]
        return {"actual": malformed.summary() | {"body": body}, "checks": checks}

    rec.probe("s11/envelope_400",
              claim="A body that is not JSON is refused with 400 BAD_REQUEST, field body, in "
                    "the v1 envelope.",
              request={"method": "POST", "url": net.API_BASE + "/v1/runs",
                       "headers": {"Origin": net.PAGES_ORIGIN}, "body": "{not json"},
              expected={"status": 400, "error.code": "BAD_REQUEST", "error.field": "body"},
              pass_condition=["400", "code BAD_REQUEST", "field body", "no internals"],
              severity="high", run=envelope_400)

    # A valid envelope whose image decodes to just over the 1 MiB cap: refused by
    # validation before anything is staged, so this probe writes nothing.
    oversized = net.api("/v1/imports", method="POST",
                        body=bodies.import_body(1024 * 1024 + 64),
                        headers={"Origin": net.PAGES_ORIGIN,
                                 "X-Solar-Session": SESSION, "Idempotency-Key": KEY},
                        timeout=90)

    def envelope_413():
        body, error = _envelope(oversized)
        checks = [
            check("status is 413", oversized.status == 413, oversized.status),
            check("the code is TOO_LARGE", error.get("code") == "TOO_LARGE", error),
            check("the field names the image", error.get("field") == "data_b64",
                  error.get("field")),
            check("the error carries CORS",
                  oversized.header("access-control-allow-origin") == net.PAGES_ORIGIN,
                  oversized.header("access-control-allow-origin")),
        ]
        return {"actual": oversized.summary() | {"body": body}, "checks": checks}

    rec.probe("s11/envelope_413",
              claim="An image that decodes to more than 1 MiB is refused with 413 TOO_LARGE in "
                    "the v1 envelope, before anything is staged.",
              request={"method": "POST", "url": net.API_BASE + "/v1/imports",
                       "body": "import_body(1024*1024 + 64)", "session": SESSION,
                       "idempotency_key": KEY},
              expected={"status": 413, "error.code": "TOO_LARGE", "error.field": "data_b64"},
              pass_condition=["413", "code TOO_LARGE", "field data_b64", "CORS present"],
              severity="high", run=envelope_413)

    put = net.api("/v1/runs", method="PUT", body=b"{}",
                  headers={"Origin": net.PAGES_ORIGIN, "Content-Type": "application/json"})
    local_put = (ctx.client.request("PUT", "/v1/runs", {})
                 if getattr(ctx, "client", None) is not None
                 else {"status": None, "json": None, "text": "", "headers": {}})

    def verb_deployed():
        body, error = _envelope(put)
        checks = [
            check("status is 404", put.status == 404, put.status),
            check("the body is the v1 envelope", error.get("code") == "NOT_FOUND", body),
            check("the refusal is JSON", "application/json" in put.header("content-type"),
                  put.header("content-type")),
        ]
        return {"actual": put.summary() | {"body": body}, "checks": checks}

    rec.probe("s11/envelope_unsupported_verb",
              claim="An unsupported verb (PUT /v1/runs) on the deployed Lambda returns the v1 "
                    "envelope, not a server-generated HTML error.",
              request={"method": "PUT", "url": net.API_BASE + "/v1/runs", "body": "{}"},
              expected={"status": 404, "error.code": "NOT_FOUND"},
              pass_condition=["404", "v1 envelope", "JSON content type"],
              severity="high", run=verb_deployed)

    def verb_parity():
        deployed_ok = (put.status == 404 and isinstance(put.json, dict)
                       and (put.json.get("error") or {}).get("code") == "NOT_FOUND")
        local_ok = (local_put.get("status") == 404 and isinstance(local_put.get("json"), dict)
                    and ((local_put["json"].get("error") or {}).get("code") == "NOT_FOUND"))
        checks = [
            check("the deployed function answers the verb with the envelope", deployed_ok,
                  {"status": put.status, "code": (put.json or {}).get("error", {}).get("code")}),
            check("the local Plan B server answers the verb the same way", local_ok,
                  {"status": local_put.get("status"),
                   "content_type": (local_put.get("headers") or {}).get("content-type"),
                   "body": one_line(local_put.get("text"))}),
        ]
        return {"actual": {"deployed": put.summary(),
                           "local": {"status": local_put.get("status"),
                                     "content_type": (local_put.get("headers") or {}).get("content-type"),
                                     "body": one_line(local_put.get("text"))}},
                "checks": checks}

    rec.probe("s11/envelope_local_verb_parity",
              claim="The local Plan B server and the deployed Lambda answer an unsupported verb "
                    "the same way, so a suite run against local is telling the truth about "
                    "production.",
              request={"method": "PUT", "path": "/v1/runs", "deployed": net.API_BASE + "/v1/runs",
                       "local": "the harness server"},
              expected={"deployed": {"status": 404}, "local": {"status": 404}},
              pass_condition=["both answer with the v1 NOT_FOUND envelope"],
              severity="high", run=verb_parity,
              note="LocalHandler defines do_OPTIONS/do_GET/do_POST only; http.server answers "
                   "anything else with its own HTML 501.")

    def no_internals():
        answers = {"404": missing, "400": malformed, "413": oversized, "PUT": put}
        rows, checks = {}, []
        for label, answer in answers.items():
            body = answer.json if isinstance(answer.json, dict) else {}
            error = body.get("error") if isinstance(body.get("error"), dict) else {}
            message = str(error.get("message", ""))
            code = error.get("code")
            leaked = [word for word in SUSPECT if word.lower() in message.lower()]
            rows[label] = {"code": code, "field": error.get("field"), "message": message,
                           "leaked": leaked}
            checks.append(check("%s carries a documented code" % label, code in CODES, code))
            checks.append(check("%s leaks no internals" % label, not leaked, leaked))
        return {"actual": rows, "checks": checks}

    rec.probe("s11/envelope_no_internals",
              claim="No deployed error response carries a traceback, a file path, an AWS SDK "
                    "string or a provider URL, and every code is one of the five documented "
                    "values.",
              request={"method": "several", "cases": ["404 unknown route", "400 bad body",
                                                      "413 oversized image", "404 unsupported verb"]},
              expected={"error.code": CODES, "error.message": "no internals"},
              pass_condition=["every code is documented", "no message leaks internals"],
              severity="critical", run=no_internals)

    huge = net.api("/v1/runs", method="POST",
                   body={"v": 1, "source": {"kind": "preset", "preset_id": "delhi-fog"},
                         "save_evidence": False, "tariff_inr_kwh": None, "pad": "a" * (11 * 1024 * 1024)},
                   headers={"Origin": net.PAGES_ORIGIN}, timeout=120)

    def gateway_413():
        body = huge.json if isinstance(huge.json, dict) else {}
        envelope = isinstance(body.get("error"), dict)
        cors = huge.header("access-control-allow-origin")
        checks = [
            check("the request is refused", huge.status in (400, 413, 431), huge.status),
            check("the refusal is the v1 envelope", envelope, one_line(huge.text)),
            check("the refusal carries CORS", cors == net.PAGES_ORIGIN, cors),
        ]
        flaws = [flaw("a body over API Gateway's own limit is refused before the Lambda runs, "
                      "so the client gets `%s` with no CORS header and no v1 envelope; a "
                      "browser sees a network failure instead of a message"
                      % one_line(huge.text, 80), not (envelope and cors))]
        return {"actual": {"status": huge.status, "content_type": huge.header("content-type"),
                           "cors": cors or None, "body": one_line(huge.text)},
                "checks": checks, "flaws": flaws}

    rec.probe("s11/envelope_gateway_413",
              claim="A request body over the gateway's 10 MB limit still reaches the browser as "
                    "a readable v1 refusal.",
              request={"method": "POST", "url": net.API_BASE + "/v1/runs",
                       "body": "a valid preset body plus 11 MB of padding"},
              expected={"status": 413, "error.code": "TOO_LARGE", "cors": net.PAGES_ORIGIN},
              pass_condition=["the refusal is the v1 envelope", "it carries CORS"],
              severity="low", run=gateway_413,
              note="The page caps an uploaded image at 1 MiB, so no normal path reaches this.")
