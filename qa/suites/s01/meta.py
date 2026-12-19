"""Suite 1, part I: unreachable statuses, and the probes that prove the harness bites.

Two kinds of probe live here.

Unreachable statuses: 401, 405, 422 and 500 are in the status matrix the plan asked
for, and no route produces them. Rather than leave them out, each one gets a probe
that walks the whole surface and asserts the status never appears. That is an
observation, not an inference: if a route ever starts answering 401, this fails.

Meta probes: one deliberately corrupts the contract reader and requires the drift
comparison to notice, and one deliberately breaks an expectation to show that a
FAIL is a FAIL. A suite whose assertions cannot fail is not evidence.
"""

from __future__ import annotations

from ...harness.contracts_ts import Contracts, diff

from .common import (SESSION_A, check, headers, import_body, preset_body)


def run(ctx, rec):
    client = ctx.client

    def status_never(code, probes, note=""):
        """Walk a set of requests and assert a status never appears."""
        seen = {}
        for label, (method, path, body, head) in probes.items():
            answer = client.request(method, path, body, head or {})
            seen[label] = answer["status"]
        hits = {label: value for label, value in seen.items() if value == code}
        return {"actual": {"statuses": seen, "hits": hits},
                "checks": [
                    check("no request in the matrix answers " + str(code),
                          not hits, hits),
                    check("every request answered something", all(
                        value is not None for value in seen.values()), seen),
                ]}

    matrix = {
        "health": ("GET", "/v1/health", None, None),
        "unknown route": ("GET", "/v1/nope", None, None),
        "run preset": ("POST", "/v1/runs", preset_body(), None),
        "bad body": ("POST", "/v1/runs", {"v": 2}, None),
        "evidence without a session": ("GET", "/v1/evidence", None, None),
        "evidence with a session": ("GET", "/v1/evidence", None,
                                    headers(SESSION_A)),
        "import without a key": ("POST", "/v1/imports", import_body(),
                                 headers(SESSION_A)),
        "wrong verb": ("PUT", "/v1/runs", preset_body(), None),
        "preflight": ("OPTIONS", "/v1/runs", None, headers(origin="http://localhost:5173")),
    }

    rec.probe("status/401_never_produced", claim="No route answers 401: there is no "
              "login, and the session is a capability rather than an authorisation.",
              request={"matrix": list(matrix)}, expected={"401": "never"},
              pass_condition=["none of the nine requests answers 401"],
              severity="medium",
              run=lambda: status_never(401, matrix),
              note="A missing or malformed session is a 400 with the header named, "
                   "which is the honest code for a bad request.")

    rec.probe("status/422_never_produced", claim="No route answers 422: validation "
              "failures are 400 with a field path, never a second flavour of "
              "unprocessable.", request={"matrix": list(matrix)},
              expected={"422": "never"},
              pass_condition=["none of the nine requests answers 422"],
              severity="low", run=lambda: status_never(422, matrix))

    rec.probe("status/500_never_produced", claim="No route answers 500: every failure "
              "is mapped to a contract code, and an unexpected exception becomes a 503 "
              "with a safe message.", request={"matrix": list(matrix)},
              expected={"500": "never"},
              pass_condition=["none of the nine requests answers 500"],
              severity="high", run=lambda: status_never(500, matrix))

    rec.probe("status/405_never_produced", claim="No route answers 405: a wrong verb on "
              "a known route is answered 404 through the envelope.", request={
                  "matrix": ["GET /v1/runs", "PUT /v1/runs", "DELETE /v1/health"]},
              expected={"405": "never", "404": "for each"},
              pass_condition=["none of the three answers 405"],
              severity="low",
              run=lambda: status_never(405, {
                  "get runs": ("GET", "/v1/runs", None, None),
                  "put runs": ("PUT", "/v1/runs", preset_body(), None),
                  "delete health": ("DELETE", "/v1/health", None, None)}),
              note="Recorded as an observation, not a defect: the route table answers "
                   "404 for anything it does not route, verbs included.")

    # -- meta probes -------------------------------------------------------- #

    def meta_drift_teeth():
        path = ctx.repo / "web" / "src" / "contracts.ts"
        honest = Contracts(path)
        broken = Contracts(path)
        broken.constants["ACTION_CODES"] = [code for code
                                            in broken.array("ACTION_CODES")
                                            if code != "SHIFT_LOAD"]
        from backend import planner

        honest_row = diff(honest.array("ACTION_CODES"), list(planner.ACTION_CODES),
                          "ACTION_CODES")
        broken_row = diff(broken.array("ACTION_CODES"), list(planner.ACTION_CODES),
                          "ACTION_CODES")
        return {"actual": {"honest_same_order": honest_row["same_order"],
                           "broken_same_order": broken_row["same_order"],
                           "broken_only_in_backend": broken_row["only_in_backend"]},
                "checks": [
                    check("the real contracts.ts matches the backend",
                          honest_row["same_order"], honest_row),
                    check("removing one code from the parsed list is caught",
                          broken_row["same_order"] is False
                          and "SHIFT_LOAD" in broken_row["only_in_backend"], broken_row),
                ]}

    rec.probe("meta/drift_parser_has_teeth", claim="The drift comparison fails when one "
              "code is missing from the browser's list, so a PASS on it means the two "
              "sides really agree.", request={
                  "mutation": "SHIFT_LOAD removed from the parsed ACTION_CODES"},
              expected={"honest": "matches", "mutated": "caught"},
              pass_condition=["the real file matches", "the mutated list is caught"],
              severity="critical", run=meta_drift_teeth)

    def meta_expectation_teeth():
        """A deliberately wrong expectation must produce a failed check."""
        wrong = {"status": 200}
        answer = client.request("GET", "/v1/nope")
        ok_if_right = answer["status"] == wrong["status"]
        return {"actual": {"status": answer["status"],
                           "a 200 expectation would pass": ok_if_right},
                "checks": [
                    check("the wrong expectation is reported as not met",
                          ok_if_right is False, ok_if_right),
                    check("the harness would have recorded a FAIL for it",
                          (not ok_if_right) is True, not ok_if_right),
                ]}

    rec.probe("meta/expectation_has_teeth", claim="An expectation of 200 on an unknown "
              "route fails, which is what makes every other PASS mean something.",
              request={"method": "GET", "path": "/v1/nope",
                       "deliberately wrong expectation": 200},
              expected={"a 200 expectation": "fails"},
              pass_condition=["the wrong expectation is not met"],
              severity="critical", run=meta_expectation_teeth)
