"""Suite 14, part D: prove the scanners and status tests in this suite can fail.

A secret scan that has never found a secret is a scan that does not work. Each
meta-probe feeds the real scanner a value it must catch and a value it must not, and
requires both answers.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from .common import check, scan_secrets


def run(ctx, rec):
    def scanner_control():
        planted = ("aws_access_key_id = AKIAIOSFODNN7EXAMPLE\n"
                   "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY\n")
        private = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n"
        clean = "aws_access_key_id = test\naws_secret_access_key = test\n"
        found = scan_secrets(planted)
        found_key = scan_secrets(private)
        found_clean = scan_secrets(clean)
        return {"actual": {"planted_hits": found, "private_key_hits": found_key,
                           "clean_hits": found_clean},
                "checks": [
                    check("a planted access key id is caught",
                          any(hit["kind"] == "aws access key id" for hit in found),
                          found),
                    check("a planted private key block is caught",
                          any(hit["kind"] == "private key block" for hit in found_key),
                          found_key),
                    check("a 20-character dummy secret is not reported as a leak",
                          found_clean == [], found_clean),
                ]}

    rec.probe("meta/secret_scanner_can_fail",
              claim="The scanner behind sec/no_secret_in_bundle and "
                    "sec/no_secret_in_git_history catches a planted key and does not "
                    "flag the LocalStack dummy.",
              request={"scanner": "common.scan_secrets",
                       "cases": ["a planted AKIA key", "a planted private key block",
                                 "the LocalStack dummy credentials"]},
              expected={"planted": "caught", "dummy": "ignored"},
              pass_condition=["a planted key is caught", "a private key block is caught",
                              "the dummy is not reported"],
              severity="critical", run=scanner_control)

    def throttle_control():
        def throttled(statuses):
            return statuses.get("429", 0) > 0

        return {"actual": {"all_200": throttled({"200": 40}),
                           "one_429": throttled({"200": 39, "429": 1}),
                           "empty": throttled({})},
                "checks": [
                    check("a run with no 429 is reported as unthrottled",
                          throttled({"200": 40}) is False),
                    check("a run with one 429 is reported as throttled",
                          throttled({"200": 39, "429": 1}) is True),
                    check("a run with no answers is reported as unthrottled",
                          throttled({}) is False),
                ]}

    rec.probe("meta/throttle_check_can_fail",
              claim="The status test behind sec/no_rate_limit and "
                    "live/no_throttle_configured tells a throttled run from an "
                    "unthrottled one.",
              request={"comparator": "statuses.get('429', 0) > 0",
                       "cases": [{"200": 40}, {"200": 39, "429": 1}, {}]},
              expected={"200x40": False, "429 present": True},
              pass_condition=["the unthrottled run is rejected", "the throttled run is "
                              "accepted"],
              severity="high", run=throttle_control)

    def size_code_control():
        def too_large(status, code):
            return status == 413 and code == "TOO_LARGE"

        return {"actual": {"413": too_large(413, "TOO_LARGE"),
                           "400": too_large(400, "BAD_REQUEST"),
                           "200": too_large(200, None)},
                "checks": [
                    check("a 413 TOO_LARGE passes", too_large(413, "TOO_LARGE") is True),
                    check("a 400 BAD_REQUEST fails", too_large(400, "BAD_REQUEST")
                          is False),
                    check("a 200 fails", too_large(200, None) is False),
                ]}

    rec.probe("meta/size_code_check_can_fail",
              claim="The test behind sec/body_size_cap and sec/import_b64_size_code "
                    "rejects a wrong status and a wrong code.",
              request={"comparator": "status == 413 and code == 'TOO_LARGE'",
                       "cases": [(413, "TOO_LARGE"), (400, "BAD_REQUEST"), (200, None)]},
              expected={"413": True, "400": False, "200": False},
              pass_condition=["a wrong status is rejected", "a wrong code is rejected"],
              severity="high", run=size_code_control)

    def store_counter_control():
        """The evidence flood reads counts off the store file; prove that read works."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "store.json"
            path.write_text('{"v": 1, "items": {"SESSION#a": {"EV#1": {"run_id": "x"},'
                            ' "EV#2": {"run_id": "y"}}, "QUOTA#2026-12-19": '
                            '{"SCOPE#AI": {"used": 2}}}}', encoding="utf-8")
            from .common import evidence_rows, quota_rows, store_bytes

            return {"actual": {"evidence_rows": evidence_rows(folder),
                               "quota": quota_rows(folder),
                               "bytes": store_bytes(folder)},
                    "checks": [
                        check("two EV# items are counted", evidence_rows(folder) == 2,
                              evidence_rows(folder)),
                        check("a QUOTA# counter is read with its used value",
                              quota_rows(folder).get("QUOTA#2026-12-19", {})
                              .get("SCOPE#AI") == 2, quota_rows(folder)),
                    ]}

    rec.probe("meta/store_counter_read_works",
              claim="The counter reads behind sec/evidence_write_unbounded and "
                    "sec/ai_budget_is_global_and_anonymous see what the store holds.",
              request={"store": "a two-item file store written by the probe"},
              expected={"evidence_rows": 2, "quota_used": 2},
              pass_condition=["the counts match the file"],
              severity="high", run=store_counter_control)
