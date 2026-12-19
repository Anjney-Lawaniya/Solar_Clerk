"""CORS, from the GitHub Pages origin specifically.

The judge opens https://anjney-lawaniya.github.io/Solar_Clerk/, and that is a different
origin from the API. Suite 1 checked the header on the local server; this checks the
deployed one, on the preflight, on a success and on an error, because a missing allow
header on any of the three is a page that shows nothing to a judge.

An unknown origin must get no allow header at all. That is the check that catches a
wildcard copied in during a late fix.
"""

from __future__ import annotations

from qa.harness.probe import Skip

from . import bodies, net
from .helpers import check, cors_allows, flaw, one_line

PREFLIGHT_HEADERS = {
    "Origin": net.PAGES_ORIGIN,
    "Access-Control-Request-Method": "POST",
    "Access-Control-Request-Headers": "content-type,x-solar-session,idempotency-key",
}


def run(ctx, rec):
    ok, reason = net.reachable()
    if not ok:
        for probe_id, claim in (
            ("s11/cors_preflight_pages", "The preflight from the Pages origin is allowed."),
            ("s11/cors_get_pages", "A GET from the Pages origin carries the allow header."),
            ("s11/cors_error_pages", "An error response still carries the allow header."),
            ("s11/cors_unknown_origin", "An unknown origin gets no allow header."),
            ("s11/cors_dev_origin", "The local dev origin is still allowed."),
            ("s11/cors_no_credentials", "No allow-credentials header is sent."),
        ):
            rec.probe(probe_id, claim=claim, request={"origin": net.PAGES_ORIGIN},
                      expected={"reachable": True}, pass_condition=["the endpoint answers"],
                      severity="high", run=lambda reason=reason: (_ for _ in ()).throw(Skip(reason)))
        return

    preflight = net.api("/v1/runs", method="OPTIONS", headers=PREFLIGHT_HEADERS)

    def preflight_pages():
        allow_origin = preflight.header("access-control-allow-origin")
        methods = preflight.header("access-control-allow-methods").lower()
        allowed = preflight.header("access-control-allow-headers").lower()
        checks = [
            check("the preflight answers 204", preflight.status == 204, preflight.status),
            check("the allow-origin echoes the Pages origin",
                  cors_allows(preflight, net.PAGES_ORIGIN), allow_origin),
            check("POST is an allowed method", "post" in methods, methods),
            check("the session header is allowed",
                  "x-solar-session" in allowed, allowed),
            check("the idempotency key header is allowed", "idempotency-key" in allowed, allowed),
            check("the content-type header is allowed", "content-type" in allowed, allowed),
            check("the preflight may be cached", preflight.header("access-control-max-age") != "",
                  preflight.header("access-control-max-age")),
            check("Vary names Origin", "origin" in preflight.header("vary").lower(),
                  preflight.header("vary")),
        ]
        return {"actual": preflight.summary(), "checks": checks}

    rec.probe("s11/cors_preflight_pages",
              claim="A browser on the GitHub Pages origin is allowed to POST /v1/runs with the "
                    "session and idempotency headers, on the deployed API.",
              request={"method": "OPTIONS", "url": net.API_BASE + "/v1/runs",
                       "headers": PREFLIGHT_HEADERS},
              expected={"status": 204, "access-control-allow-origin": net.PAGES_ORIGIN,
                        "allow_methods_contains": "POST",
                        "allow_headers_contains": ["content-type", "x-solar-session",
                                                   "idempotency-key"]},
              pass_condition=["204", "the Pages origin is echoed", "POST and all three headers "
                              "are allowed", "Vary names Origin"],
              severity="critical", run=preflight_pages)

    with_origin = net.api("/v1/health", headers={"Origin": net.PAGES_ORIGIN})

    def get_pages():
        checks = [
            check("the GET answers 200", with_origin.status == 200, with_origin.status),
            check("the allow-origin echoes the Pages origin",
                  cors_allows(with_origin, net.PAGES_ORIGIN),
                  with_origin.header("access-control-allow-origin")),
            check("Vary names Origin", "origin" in with_origin.header("vary").lower(),
                  with_origin.header("vary")),
        ]
        return {"actual": with_origin.summary(), "checks": checks}

    rec.probe("s11/cors_get_pages",
              claim="A GET /v1/health from the Pages origin carries the allow header, so the "
                    "page's first call can read the flags.",
              request={"method": "GET", "url": net.API_BASE + "/v1/health",
                       "headers": {"Origin": net.PAGES_ORIGIN}},
              expected={"status": 200, "access-control-allow-origin": net.PAGES_ORIGIN},
              pass_condition=["200", "the Pages origin is echoed"],
              severity="critical", run=get_pages)

    bad = net.api("/v1/runs", method="POST", body=b"{not json",
                  headers={"Origin": net.PAGES_ORIGIN, "Content-Type": "application/json"})

    def error_pages():
        body = bad.json if isinstance(bad.json, dict) else {}
        envelope = body.get("error") or {}
        checks = [
            check("the malformed body is refused with 400", bad.status == 400, bad.status),
            check("the refusal is the v1 envelope", envelope.get("code") == "BAD_REQUEST",
                  envelope),
            check("the error carries the allow header",
                  cors_allows(bad, net.PAGES_ORIGIN),
                  bad.header("access-control-allow-origin")),
        ]
        return {"actual": bad.summary() | {"body": body}, "checks": checks}

    rec.probe("s11/cors_error_pages",
              claim="An error response to the Pages origin still carries the allow header, so "
                    "the page can read the refusal instead of seeing a network failure.",
              request={"method": "POST", "url": net.API_BASE + "/v1/runs",
                       "headers": {"Origin": net.PAGES_ORIGIN}, "body": "{not json"},
              expected={"status": 400, "error.code": "BAD_REQUEST",
                        "access-control-allow-origin": net.PAGES_ORIGIN},
              pass_condition=["400 with the v1 envelope", "the allow header is present"],
              severity="critical", run=error_pages)

    stranger = net.api("/v1/health", headers={"Origin": net.UNKNOWN_ORIGIN})

    def unknown_origin():
        checks = [
            check("the request still answers", stranger.status == 200, stranger.status),
            check("no allow-origin header is sent",
                  stranger.header("access-control-allow-origin") == "",
                  stranger.header("access-control-allow-origin")),
            check("Vary still names Origin", "origin" in stranger.header("vary").lower(),
                  stranger.header("vary")),
        ]
        return {"actual": stranger.summary(), "checks": checks}

    rec.probe("s11/cors_unknown_origin",
              claim="An origin that is not on the allowlist gets no allow header at all, so a "
                    "stranger's page cannot read the response.",
              request={"method": "GET", "url": net.API_BASE + "/v1/health",
                       "headers": {"Origin": net.UNKNOWN_ORIGIN}},
              expected={"access-control-allow-origin": "<absent>"},
              pass_condition=["no allow-origin header", "Vary names Origin"],
              severity="critical", run=unknown_origin)

    dev = net.api("/v1/health", headers={"Origin": net.DEV_ORIGIN})

    def dev_origin():
        checks = [
            check("the dev origin is echoed", cors_allows(dev, net.DEV_ORIGIN),
                  dev.header("access-control-allow-origin")),
        ]
        return {"actual": dev.summary(), "checks": checks}

    rec.probe("s11/cors_dev_origin",
              claim="The local dev origin (http://localhost:5173) is still allowed by the "
                    "deployed API, so npm run dev against the live API works.",
              request={"method": "GET", "url": net.API_BASE + "/v1/health",
                       "headers": {"Origin": net.DEV_ORIGIN}},
              expected={"access-control-allow-origin": net.DEV_ORIGIN},
              pass_condition=["the dev origin is echoed"],
              severity="medium", run=dev_origin)

    def no_credentials():
        answers = [preflight, with_origin, bad, dev]
        found = [answer.header("access-control-allow-credentials") for answer in answers]
        checks = [
            check("no response sends allow-credentials", all(value == "" for value in found),
                  found),
        ]
        return {"actual": {"access_control_allow_credentials": found}, "checks": checks}

    rec.probe("s11/cors_no_credentials",
              claim="The API never sends Access-Control-Allow-Credentials: the session is a "
                    "header the page sets, not a cookie the browser attaches.",
              request={"method": "several", "urls": ["/v1/runs OPTIONS", "/v1/health GET",
                                                     "/v1/runs POST (bad body)"],
                       "origins": [net.PAGES_ORIGIN, net.DEV_ORIGIN]},
              expected={"access-control-allow-credentials": "<absent> on every response"},
              pass_condition=["no response carries allow-credentials"],
              severity="high", run=no_credentials)
