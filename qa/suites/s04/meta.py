"""Suite 4, part D: does this suite earn its PASSes?

The claim is "every failure is honest". That is only measured if every error code the
contract defines was actually produced by a probe, and if the honesty checks can fail
at all. These probes answer both, and they fail when the suite falls short.
"""

from __future__ import annotations

from backend.contract import ERROR_CODES

from .common import (RECORDED, SEEN_CODES, check, honesty_checks, scan)


def run(ctx, rec):
    def coverage():
        missing = sorted(set(ERROR_CODES) - SEEN_CODES)
        return {"actual": {"seen": sorted(SEEN_CODES), "missing": missing,
                           "documented": list(ERROR_CODES)},
                "checks": [check("every error code the contract defines was produced by "
                                 "a probe here", missing == [], missing)]}
    rec.probe("meta/every_error_code_covered", claim="All five documented error codes "
              "were observed in a real response, so the suite covers the failure "
              "vocabulary and not only the failures that are easy to trigger.",
              request={"documented": list(ERROR_CODES)}, expected={"missing": []},
              pass_condition=["no documented code is missing"], severity="critical",
              run=coverage)

    def checks_can_fail():
        bad_traceback = {"status": 503, "text": "Traceback (most recent call last):",
                         "json": {"v": 1, "error": {"code": "UNAVAILABLE",
                                                    "field": None,
                                                    "message": "x\ny"}}}
        caught = not all(entry["ok"] for entry in
                         honesty_checks(bad_traceback, "fake"))
        good = {"status": 503, "text": '{"v":1}',
                "json": {"v": 1, "error": {"code": "UNAVAILABLE", "field": None,
                                           "message": "Live weather is unavailable."}}}
        passes = all(entry["ok"] for entry in honesty_checks(good, "fake", names=("weather",),
                                                             status=503,
                                                             code="UNAVAILABLE"))
        return {"actual": {"caught_bad": caught, "passed_good": passes},
                "checks": [
                    check("the honesty checks reject a body carrying a traceback",
                          caught),
                    check("the same checks accept a well formed honest failure",
                          passes),
                ]}
    rec.probe("meta/honesty_checks_can_fail", claim="The honesty assertion is not "
              "decoration: it rejects a body with a traceback and accepts a clean one.",
              request={"good": "one clean UNAVAILABLE", "bad": "a traceback body"},
              expected={"caught_bad": True, "passed_good": True},
              pass_condition=["the assertion separates the two"], severity="critical",
              run=checks_can_fail)

    def scanner_can_fail():
        hits = scan("Traceback (most recent call last):\n  File \"api.py\"")
        clean = scan('{"v":1,"error":{"code":"UNAVAILABLE","message":"x"}}')
        return {"actual": {"hits": hits, "clean": clean}, "checks": [
            check("the scanner finds a planted traceback", len(hits) >= 2, hits),
            check("the scanner leaves a clean body alone", clean == [], clean)]}
    rec.probe("meta/scanner_can_fail", claim="The token scanner finds a planted "
              "traceback and reports nothing on a clean body.",
              request={"bad": "a traceback string", "good": "a clean envelope"},
              expected={"hits": ">= 2", "clean": []},
              pass_condition=["both directions observed"], severity="critical",
              run=scanner_can_fail)

    def enough_bodies():
        failures = [entry for entry in RECORDED if entry.get("status") not in (200, 202)]
        return {"actual": {"recorded": len(RECORDED), "failures": len(failures)},
                "checks": [check("the suite recorded at least eight failure responses "
                                 "to scan", len(failures) >= 8, len(failures))]}
    rec.probe("meta/enough_failures_were_exercised", claim="The suite exercised enough "
              "real failures for the scan to mean something.", request={"bodies": "all"},
              expected={"failures": ">= 8"}, pass_condition=["at least eight failures"],
              severity="high", run=enough_bodies)
