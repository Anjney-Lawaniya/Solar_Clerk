"""Suite 7, part D: does this suite earn its PASSes?

Three questions: did every hostile class the assignment names get a probe that really
ran, can the refusal assertion fail at all, and were the two sides of the row bound both
observed. A suite that attacks a sample and calls it "hostile input" is exactly what
this part exists to prevent.
"""

from __future__ import annotations

from .common import HOSTILE_CLASSES, PAYLOADS, XSS, check, refused


def run(ctx, rec):
    def coverage():
        ran = {record["probe_id"] for record in rec.results}
        missing = {}
        for name, probes in HOSTILE_CLASSES.items():
            absent = [probe for probe in probes if probe not in ran]
            if len(absent) == len(probes):
                missing[name] = probes
        return {"actual": {"classes": len(HOSTILE_CLASSES),
                           "probes_run": len(ran), "missing": missing},
                "checks": [check("every named hostile class has a probe that ran",
                                 missing == {}, missing)]}
    rec.probe("meta/every_hostile_class_covered", claim="Every hostile class the "
              "assignment names has at least one probe that actually ran in this suite.",
              request={"classes": sorted(HOSTILE_CLASSES)}, expected={"missing": {}},
              pass_condition=["no class is unattacked"], severity="critical",
              run=coverage)

    def refusal_can_fail():
        echoed = {"status": 400, "headers": {"content-type": "application/json"},
                  "text": '{"message":"' + XSS + '"}',
                  "json": {"v": 1, "error": {"code": "BAD_REQUEST", "field": "x",
                                             "message": XSS}}}
        accepted = {"status": 200, "headers": {"content-type": "application/json"},
                    "text": '{"v":1}', "json": {"v": 1}}
        caught_echo = not all(entry["ok"] for entry in refused(echoed))
        caught_200 = not all(entry["ok"] for entry in refused(accepted))
        clean = {"status": 400, "headers": {"content-type": "application/json"},
                 "text": '{"v":1,"error":{"code":"BAD_REQUEST","field":"x",'
                         '"message":"Expected a date as YYYY-MM-DD."}}',
                 "json": {"v": 1, "error": {"code": "BAD_REQUEST", "field": "x",
                                            "message": "Expected a date as YYYY-MM-DD."}}}
        passes = all(entry["ok"] for entry in refused(clean))
        return {"actual": {"caught_echo": caught_echo, "caught_200": caught_200,
                           "passed_clean": passes}, "checks": [
            check("the refusal checks catch a payload echoed in the body", caught_echo),
            check("the refusal checks catch a 200 that should have been a refusal",
                  caught_200),
            check("the same checks accept a clean refusal", passes),
        ]}
    rec.probe("meta/refusal_checks_can_fail", claim="The refusal assertion can fail: it "
              "rejects an echoed payload and a 200, and accepts a clean refusal.",
              request={"bad": ["an echoed payload", "a 200"], "good": "a clean refusal"},
              expected={"caught": True, "passed_clean": True},
              pass_condition=["the assertion separates them"], severity="critical",
              run=refusal_can_fail)

    def bound_pair():
        verdicts = {record["probe_id"]: record["verdict"] for record in rec.results}
        below = verdicts.get("csv/at_the_bound")
        above = verdicts.get("csv/above_the_bound")
        return {"actual": {"at_the_bound": below, "above_the_bound": above},
                "checks": [
                    check("31 rows was observed accepted", below == "PASS", below),
                    check("32 rows was observed refused", above == "PASS", above),
                ]}
    rec.probe("meta/bound_pair_observed", claim="The row bound was observed on both "
              "sides, so a parser that refused 31 or accepted 32 could not pass.",
              request={"bound": 31}, expected={"at": "PASS", "above": "PASS"},
              pass_condition=["both sides observed"], severity="critical",
              run=bound_pair)

    def scanner():
        hits = [payload for payload in PAYLOADS if payload in "x " + XSS + " y"]
        clean = [payload for payload in PAYLOADS if payload in '{"v":1}']
        return {"actual": {"hits": len(hits), "clean": clean}, "checks": [
            check("the payload scanner finds a planted payload", len(hits) >= 1, hits),
            check("and reports nothing for a clean body", clean == [], clean)]}
    rec.probe("meta/payload_scanner_can_fail", claim="The payload scanner finds a "
              "planted payload and reports nothing on a clean body.",
              request={"payloads": len(PAYLOADS)}, expected={"hits": ">= 1"},
              pass_condition=["both directions observed"], severity="high", run=scanner)
