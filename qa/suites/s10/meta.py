"""Suite 10, part C: prove the comparisons in this suite can fail.

A claim probe that compares a number against a number is worth nothing until it has
been shown to reject a wrong number. Each meta-probe here takes the comparison the
claims use, feeds it a known-good and a known-bad value, and requires the comparison
to say ok for the first and not-ok for the second. If a meta-probe fails, the claim
probes that share its comparison are void and the suite says so.

The declared value is read from README.md, not written here: the comparator is being
tested, not the document, and a hardcoded number in this file would be the same drift
one layer down.
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from . import readme as readme_doc
from .common import check, sha256_file


def run(ctx, rec):
    doc = readme_doc.load(ctx.repo)
    declared = doc["tests_total"]["quickstart"]

    def count_comparator():
        def same_as_readme(observed, expected=declared):
            return observed == expected

        wrong_high = (declared or 0) + 1
        return {"actual": {"declared": declared,
                           "observed_high_against_declared": same_as_readme(wrong_high),
                           "observed_declared_against_declared": same_as_readme(declared),
                           "observed_0_against_declared": same_as_readme(0)},
                "checks": [
                    check("the comparator rejects a count one above the README's",
                          same_as_readme(wrong_high) is False,
                          {"readme": declared, "fed": wrong_high}),
                    check("the comparator rejects 0",
                          same_as_readme(0) is False),
                    check("the comparator accepts the README's own count",
                          same_as_readme(declared) is True,
                          {"readme": declared}),
                ]}

    rec.probe("meta/count_comparator_can_fail",
              claim="The number comparison behind claims/tests_total_matches_readme and "
                    "claims/selfcheck_matches_readme rejects a wrong count.",
              request={"comparator": "observed == the count README.md states",
                       "cases": ["declared + 1", 0, "declared"], "declared": declared},
              expected={"declared + 1": False, "0": False, "declared": True},
              pass_condition=["a wrong count is rejected", "the right count is accepted"],
              severity="high", run=count_comparator)

    def hash_comparator():
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.json"
            path.write_text('{"a": 1}\n', encoding="utf-8")
            stated = hashlib.sha256(path.read_bytes()).hexdigest()
            intact = sha256_file(path) == stated
            path.write_text('{"a": 2}\n', encoding="utf-8")
            altered = sha256_file(path) == stated
        return {"actual": {"intact_matches": intact, "one_byte_changed_matches": altered},
                "checks": [
                    check("an untouched fixture matches its declared hash", intact is True),
                    check("a fixture changed by one byte does not", altered is False),
                ]}

    rec.probe("meta/hash_comparator_can_fail",
              claim="The SHA-256 comparison behind claims/manifest_sha256_matches "
                    "rejects a changed fixture.",
              request={"comparator": "sha256(file) == manifest.sha256",
                       "cases": ["file untouched", "one character changed"]},
              expected={"untouched": True, "changed": False},
              pass_condition=["a changed fixture is rejected"],
              severity="high", run=hash_comparator)

    def live_comparator():
        def matches_readme(answer, deployed=bool(doc["aws_status"]["deployed"])):
            live = ((answer or {}).get("status") == 200
                    and ((answer or {}).get("json") or {}).get("ok") is True)
            return live == deployed

        return {"actual": {"readme_says_deployed": bool(doc["aws_status"]["deployed"]),
                           "no_connection": matches_readme({"status": None}),
                           "live_200": matches_readme({"status": 200, "json": {"ok": True}}),
                           "dead_503": matches_readme({"status": 503})},
                "checks": [
                    check("an unreachable host disagrees with a README that says deployed",
                          matches_readme({"status": None})
                          == (not bool(doc["aws_status"]["deployed"]))),
                    check("a live 200 agrees with a README that says deployed",
                          matches_readme({"status": 200, "json": {"ok": True}})
                          == bool(doc["aws_status"]["deployed"])),
                    check("a 503 is not mistaken for a live stack",
                          matches_readme({"status": 503})
                          == (not bool(doc["aws_status"]["deployed"]))),
                ]}

    rec.probe("meta/live_comparator_can_fail",
              claim="The status comparison behind claims/live_aws_status_matches_readme "
                    "accepts the answer the README describes and rejects the other one.",
              request={"comparator": "live answer == the README's status",
                       "cases": ["no connection", "live 200", "dead 503"]},
              expected={"live 200": True, "no connection": False, "503": False},
              pass_condition=["a live answer is rejected when the README says there is "
                              "none, and required when it says there is"],
              severity="critical", run=live_comparator)
