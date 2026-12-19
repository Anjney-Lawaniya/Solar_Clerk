"""Meta-probes: proof that the probes in this suite can actually fail.

A probe that cannot fail is decoration. So for each family of checks in suite 11, this
module breaks the thing under test on purpose and shows the same predicate the real
probe uses returning the wrong answer:

* the field-by-field comparator, fed a result with one leaf changed;
* the contract predicate, fed a value the browser does not declare;
* the CORS predicate, fed a response with the allow header stripped;
* the envelope predicate, fed a body that is not the envelope.

If any of these meta-probes fails, the corresponding family of probes is not measuring
anything and its PASS results mean nothing.
"""

from __future__ import annotations

import copy

from . import net
from .helpers import (check, cors_allows, deep_diff, error_envelope_ok, flaw,
                      value_accepted)

SAMPLE = {
    "v": 1,
    "run_id": "run_0123456789ab",
    "action": {"code": "PRECHARGE_ADVISED", "severity": "watch"},
    "warnings": ["REPLAY", "SOILING_STATIC"],
    "history_days": [{"date": "2024-01-11", "residual_kwh": 1.5}],
}


def run(ctx, rec):
    def comparator_can_fail():
        doctored = copy.deepcopy(SAMPLE)
        doctored["action"]["code"] = "WASH_NOW"
        diff = deep_diff(SAMPLE, doctored)
        unchanged = deep_diff(SAMPLE, copy.deepcopy(SAMPLE))
        checks = [
            check("an identical pair reports no difference", unchanged["differences"] == 0,
                  unchanged),
            check("one changed leaf is reported", diff["differences"] == 1, diff["diff"]),
            check("the reported path names the changed leaf",
                  diff["diff"][0]["path"] == "action.code" if diff["diff"] else False,
                  diff["diff"][:1]),
            check("the two values are both shown",
                  diff["diff"][0]["local"] == "PRECHARGE_ADVISED"
                  and diff["diff"][0]["deployed"] == "WASH_NOW" if diff["diff"] else False,
                  diff["diff"][:1]),
        ]
        return {"actual": {"identical": unchanged["differences"],
                           "doctored": diff["differences"], "diff": diff["diff"]},
                "checks": checks}

    rec.probe("s11/meta/comparator_catches_one_changed_leaf",
              claim="The field-by-field comparator used by the parity probe reports a single "
                    "changed leaf, at its path, with both values.",
              request={"left": "a preset result", "right": "the same result with action.code changed"},
              expected={"differences": 1, "path": "action.code"},
              pass_condition=["an identical pair reports zero", "the doctored pair reports one",
                              "the path and both values are shown"],
              severity="critical", run=comparator_can_fail)

    def contract_can_fail():
        browser = ["PENDING", "PROCESSING", "REVIEW_REQUIRED", "REFUSED"]
        doctored = [value for value in browser if value != "REFUSED"]
        checks = [
            check("a declared value is accepted", value_accepted("REFUSED", browser), browser),
            check("an undeclared value is refused", not value_accepted("REFUSED", doctored),
                  doctored),
            check("a value from another enum is refused",
                  not value_accepted("WASH_NOW", browser), browser),
        ]
        return {"actual": {"browser": browser, "doctored": doctored}, "checks": checks}

    rec.probe("s11/meta/contract_predicate_catches_missing_value",
              claim="The predicate behind every contract probe refuses a value the browser "
                    "contract does not declare.",
              request={"browser": ["PENDING", "PROCESSING", "REVIEW_REQUIRED", "REFUSED"],
                       "probe": "REFUSED"},
              expected={"accepted_when_declared": True, "accepted_when_removed": False},
              pass_condition=["a declared value is accepted", "a removed value is refused",
                              "a foreign value is refused"],
              severity="critical", run=contract_can_fail)

    def cors_can_fail():
        answer = net.Answer("GET", "https://example.invalid/v1/health")
        answer.status = 200
        answer.headers = {"access-control-allow-origin": net.PAGES_ORIGIN, "vary": "origin"}
        stripped = net.Answer("GET", "https://example.invalid/v1/health")
        stripped.status = 200
        stripped.headers = {"vary": "origin"}
        checks = [
            check("an echoed origin is allowed", cors_allows(answer, net.PAGES_ORIGIN),
                  answer.headers),
            check("a response with no allow header is refused",
                  not cors_allows(stripped, net.PAGES_ORIGIN), stripped.headers),
            check("a different origin is refused", not cors_allows(answer, net.UNKNOWN_ORIGIN),
                  net.UNKNOWN_ORIGIN),
        ]
        return {"actual": {"with_header": answer.headers, "without": stripped.headers},
                "checks": checks}

    rec.probe("s11/meta/cors_predicate_catches_missing_header",
              claim="The predicate behind every CORS probe refuses a response whose allow header "
                    "is missing or names another origin.",
              request={"response_headers": {"with": net.PAGES_ORIGIN, "without": "<absent>"}},
              expected={"echoed": True, "stripped": False},
              pass_condition=["an echoed origin passes", "a stripped header fails",
                              "a different origin fails"],
              severity="critical", run=cors_can_fail)

    def envelope_can_fail():
        good = net.Answer("GET", "https://example.invalid/v1/nope")
        good.status, good.json = 404, {"v": 1, "error": {"code": "NOT_FOUND", "field": None,
                                                         "message": "Unknown route."}}
        gateway = net.Answer("POST", "https://example.invalid/v1/runs")
        gateway.status, gateway.json = 413, {"message": "Request Entity Too Large"}
        extra = net.Answer("GET", "https://example.invalid/v1/nope")
        extra.status, extra.json = 404, {"v": 1, "error": {"code": "NOT_FOUND", "field": None,
                                                           "message": "x"}, "hint": "leak"}
        checks = [
            check("a real envelope passes", error_envelope_ok(good, "NOT_FOUND"), good.json),
            check("the gateway's own body fails", not error_envelope_ok(gateway, "TOO_LARGE"),
                  gateway.json),
            check("an extra key fails the shape", not error_envelope_ok(extra, "NOT_FOUND"),
                  extra.json),
            check("the wrong code fails", not error_envelope_ok(good, "TOO_LARGE"), "NOT_FOUND"),
        ]
        return {"actual": {"envelope": good.json, "gateway": gateway.json}, "checks": checks}

    rec.probe("s11/meta/envelope_predicate_catches_a_bare_gateway_body",
              claim="The predicate behind the envelope probes refuses the gateway's own "
                    "{\"message\": ...} body and any body with an extra key.",
              request={"bodies": ["the v1 envelope", "{\"message\": \"Request Entity Too Large\"}",
                                  "the envelope plus a hint key"]},
              expected={"envelope": True, "gateway": False, "extra_key": False},
              pass_condition=["the real envelope passes", "the gateway body fails",
                              "an extra key fails", "the wrong code fails"],
              severity="critical", run=envelope_can_fail)
