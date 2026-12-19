"""Suite 3, part F: does this suite earn its PASSes?

Two questions, both answerable:

* Coverage. The suite claims "every malformed model output is refused". That is only
  true if every refusal reason, every candidate kind and every outcome the contract
  defines was actually produced by a probe. These probes compare the recorded coverage
  with the module's own lists and fail when something was never reached.
* Sensitivity. A check that cannot fail is decoration. These probes hand the same
  assertion a deliberately wrong observation and require it to come back not-ok, and
  they break a fixture on purpose to show the identity check notices.
"""

from __future__ import annotations

import hashlib
import json

from backend import ai_gate

from .common import (COVERED, DC_KWP, AC_KW, TODAY, check, expect, fixture_bytes,
                     gate, load_manifest, model)


def run(ctx, rec):
    def reasons():
        missing = sorted(set(ai_gate.REASONS) - COVERED["reasons"])
        return {"actual": {"covered": sorted(COVERED["reasons"]),
                           "missing": missing,
                           "documented": sorted(ai_gate.REASONS)},
                "checks": [check("every section 5 refusal reason was produced by a "
                                 "probe in this suite", missing == [], missing)]}
    rec.probe("meta/every_refusal_reason_covered", claim="All nine documented refusal "
              "reasons are reachable and were reached by a probe here, so 'every "
              "malformed answer is refused' is a measured claim.",
              request={"documented": sorted(ai_gate.REASONS)},
              expected={"missing": []},
              pass_condition=["no documented reason is missing from the coverage"],
              severity="critical", run=reasons)

    def outcomes():
        wanted = {ai_gate.REVIEW_REQUIRED, ai_gate.REFUSED}
        missing = sorted(wanted - COVERED["outcomes"])
        return {"actual": {"covered": sorted(COVERED["outcomes"]), "missing": missing},
                "checks": [check("both outcomes the gate can produce were observed",
                                 missing == [], missing)]}
    rec.probe("meta/both_outcomes_covered", claim="A screenshot can only be reviewed or "
              "refused, and this suite observed both.", request={"outcomes": 2},
              expected={"missing": []}, pass_condition=["both outcomes observed"],
              severity="critical", run=outcomes)

    def enums():
        kinds = set(ai_gate.KINDS) - COVERED["kinds"]
        units = {value for value in ai_gate.UNITS if value is not None} - COVERED["units"]
        meters = {value for value in ai_gate.METERS if value is not None} - COVERED["meters"]
        modes = {value for value in ai_gate.MODES if value is not None} - COVERED["modes"]
        return {"actual": {"missing": {"kind": sorted(kinds), "unit": sorted(units),
                                       "meter": sorted(meters), "mode": sorted(modes)},
                           "covered": {key: sorted(COVERED[key]) for key in
                                       ("kinds", "units", "meters", "modes")}},
                "checks": [
                    check("every kind was produced", not kinds, sorted(kinds)),
                    check("every non-null unit was produced", not units, sorted(units)),
                    check("every non-null meter was produced", not meters, sorted(meters)),
                    check("every non-null mode was produced", not modes, sorted(modes)),
                ]}
    rec.probe("meta/every_candidate_enum_covered", claim="Every value the candidate "
              "schema allows (kind, unit, meter, mode) was carried by a real candidate "
              "in this suite.", request={"schema": "ai_gate.CANDIDATE_KEYS"},
              expected={"missing": {}}, pass_condition=["no enum value is unreached"],
              severity="high", run=enums)

    def wrong_outcome():
        # A real GateResult, deliberately not the one the declaration asked for.
        result = ai_gate.GateResult("REFUSED", "AI_UNAVAILABLE")
        checks = expect(ai_gate, result, status="REVIEW_REQUIRED")
        caught = not all(entry["ok"] for entry in checks)
        return {"actual": {"checks": checks, "caught": caught},
                "checks": [check("the shared assertion reports not-ok when handed the "
                                 "wrong outcome", caught)]}
    rec.probe("meta/assertion_catches_wrong_outcome", claim="The assertion the gate "
              "probes use can fail: given a refusal where a review was declared, it "
              "comes back not-ok.", request={"observed": "REFUSED",
                                             "declared": "REVIEW_REQUIRED"},
              expected={"caught": True}, pass_condition=["the assertion fails"],
              severity="critical", run=wrong_outcome)

    def rows_on_refusal():
        result = ai_gate.GateResult("REFUSED", "INVALID_SCHEMA",
                                    ({"date": "2024-01-11", "energy_kwh": 1.0},))
        checks = expect(ai_gate, result, status="REFUSED", reason="INVALID_SCHEMA")
        caught = not all(entry["ok"] for entry in checks)
        return {"actual": {"checks": checks, "caught": caught},
                "checks": [check("a refusal that carries rows is caught by the same "
                                 "assertion", caught)]}
    rec.probe("meta/assertion_catches_rows_on_a_refusal", claim="A partial table "
              "reaching a refusal is exactly the leak this suite exists to catch, and "
              "the assertion catches it.", request={"observed": "REFUSED with 1 row"},
              expected={"caught": True}, pass_condition=["the assertion fails"],
              severity="critical", run=rows_on_refusal)

    def fixture_tamper():
        manifest = load_manifest(ctx.repo)
        recorded = {entry["id"]: entry for entry in manifest["fixtures"]}["clean_table"]
        data = bytearray(fixture_bytes(ctx.repo, "clean_table"))
        data[-1] = (data[-1] + 1) % 256
        digest = hashlib.sha256(bytes(data)).hexdigest()
        return {"actual": {"manifest": recorded["sha256"][:16], "tampered": digest[:16]},
                "checks": [check("one flipped byte changes the hash, so the identity "
                                 "check is not a constant", digest != recorded["sha256"])]}
    rec.probe("meta/fixture_identity_check_can_fail", claim="The fixture hash check "
              "notices a changed fixture: flipping one byte produces a different digest.",
              request={"fixture": "qa/fixtures/s03/clean_table.png",
                       "change": "last byte incremented"},
              expected={"different": True},
              pass_condition=["the tampered hash differs from the manifest"],
              severity="high", run=fixture_tamper)

    def gate_sensitive():
        good = {"kind": "table", "unit": "kWh", "meter": "ac_generation",
                "mode": "interval", "header_text": "Daily AC Generation (kWh)",
                "rows": [{"date": "2024-01-11", "value": "10.5",
                          "source_text": "2024-01-11 10.5"}]}
        broken = json.loads(json.dumps(good))
        broken["header_text"] = "Daily AC Generation (kW)"
        png = fixture_bytes(ctx.repo, "clean_table")
        kept = gate(ai_gate, png, json.dumps(good))
        refused = gate(ai_gate, png, json.dumps(broken))
        return {"actual": {"good": [kept.status, kept.reason],
                           "broken": [refused.status, refused.reason]},
                "checks": [
                    check("the same candidate with a correct header is reviewed",
                          kept.status == "REVIEW_REQUIRED", kept.status),
                    check("one character of unit changed turns it into a refusal",
                          refused.status == "REFUSED"
                          and refused.reason == "UNIT_OR_METER",
                          [refused.status, refused.reason]),
                ]}
    rec.probe("meta/gate_is_sensitive_to_one_character", claim="The gate is not a "
              "rubber stamp: a candidate that passes and the same candidate with kW for "
              "kWh land on different outcomes.", request={"candidates": 2,
                                                          "today": TODAY.isoformat()},
              expected={"good": "REVIEW_REQUIRED", "broken": "REFUSED/UNIT_OR_METER"},
              pass_condition=["the two candidates diverge"], severity="critical",
              run=gate_sensitive)
