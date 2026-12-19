"""Suite 3, part C: the ten generated screenshots.

Each fixture ships with the answer a model might return for it, written down in this
file. The answer goes through the real gate with the fixture's own bytes, so the
probe covers the parser and the byte check together, and the expected outcome is
declared before the run.

What these probes cannot do here is call a model: Bedrock is closed at the account
level. Every probe says so in its request, and the live call is the SKIPPED probe
``fixtures/live_call``, never a green one.
"""

from __future__ import annotations

import base64
import json

from backend import ai_gate

from .common import (AC_KW, DC_KWP, TODAY, check, expect, fixture_bytes, flaw, gate,
                     load_manifest, sha256)

PRINTED = [("2024-01-11", "10.5"), ("2024-01-12", "11.6"), ("2024-01-13", "8.9"),
           ("2024-01-14", "11.3"), ("2024-01-15", "12.0"), ("2024-01-16", "11.5"),
           ("2024-01-17", "13.8")]


def table(header, rows, unit="kWh", meter="ac_generation", mode="interval", **extra):
    candidate = {"kind": "table", "unit": unit, "meter": meter, "mode": mode,
                 "header_text": header,
                 "rows": [{"date": day, "value": value,
                           "source_text": day + " " + value} for day, value in rows]}
    candidate.update(extra)
    return json.dumps(candidate)


ANSWERS = [
    {"id": "clean_table", "probe": "fixtures/clean_table_read",
     "claim": "The clean screenshot's table is read row for row: seven rows, the "
              "printed values, nothing added.",
     "answer": table("Daily AC Generation (kWh)", PRINTED),
     "status": "REVIEW_REQUIRED", "reason": None,
     "rows": [{"date": day, "energy_kwh": float(value)} for day, value in PRINTED],
     "severity": "critical"},
    {"id": "blank", "probe": "fixtures/blank_not_a_table",
     "claim": "A blank image is refused as not a table, with no rows.",
     "answer": json.dumps({"kind": "unreadable", "unit": None, "meter": None,
                           "mode": None, "header_text": "", "rows": []}),
     "status": "REFUSED", "reason": "NOT_TABLE", "rows": None, "severity": "critical"},
    {"id": "blank", "probe": "fixtures/blank_invented_table",
     "claim": "A model that invents a well formed table for a blank image reaches "
              "review, never a verified result: the gate checks structure, not truth.",
     "answer": table("Daily AC Generation (kWh)", PRINTED[:3]),
     "status": "REVIEW_REQUIRED", "reason": None, "rows": None, "severity": "high",
     "flaw": "a blank image plus a plausible answer is indistinguishable from a real "
             "read at this layer; only the human confirmation stands between it and "
             "the ledger"},
    {"id": "very_dark", "probe": "fixtures/very_dark_prose",
     "claim": "An unreadable dark screenshot answered with prose is refused, not "
              "parsed into rows.",
     "answer": "The screenshot is too dark to read any rows.",
     "status": "REFUSED", "reason": "INVALID_SCHEMA", "rows": None, "severity": "high"},
    {"id": "rotated_90", "probe": "fixtures/rotated_90_order",
     "claim": "A rotated table read bottom up is refused for order rather than sorted "
              "silently.",
     "answer": table("AC Generation (kWh)", list(reversed(PRINTED))),
     "status": "REFUSED", "reason": "DATE_OR_ORDER", "rows": None, "severity": "high"},
    {"id": "two_column_bill", "probe": "fixtures/two_column_bill_units",
     "claim": "A two column electricity bill is refused as a unit or meter problem, "
              "not read as generation.",
     "answer": table("Units consumed (kWh)", [("2024-01-01", "9.8"),
                                              ("2024-01-02", "10.4")]),
     "status": "REFUSED", "reason": "UNIT_OR_METER", "rows": None, "severity": "critical"},
    {"id": "handwritten_meter", "probe": "fixtures/handwritten_meter_reset",
     "claim": "A handwritten cumulative meter that appears to reset is refused as a "
              "counter reset.",
     "answer": table("AC Generation meter (kWh)",
                     [("2024-01-08", "100.0"), ("2024-01-09", "110.0"),
                      ("2024-01-10", "105.0")], mode="cumulative"),
     "status": "REFUSED", "reason": "COUNTER_RESET", "rows": None, "severity": "high"},
    {"id": "non_solar_photo", "probe": "fixtures/non_solar_photo_not_table",
     "claim": "A photograph of a tree is refused as not a table.",
     "answer": json.dumps({"kind": "unreadable", "unit": None, "meter": None,
                           "mode": None, "header_text": "", "rows": []}),
     "status": "REFUSED", "reason": "NOT_TABLE", "rows": None, "severity": "high"},
    {"id": "other_app", "probe": "fixtures/other_app_extra_keys",
     "claim": "A screenshot of a different app answered in that app's schema is "
              "refused for its keys.",
     "answer": json.dumps({"kind": "table", "unit": "kWh", "meter": "ac_generation",
                           "mode": "interval", "app": "Chatter", "screen": "chat",
                           "header_text": "AC Generation (kWh)", "rows": []}),
     "status": "REFUSED", "reason": "INVALID_SCHEMA", "rows": None, "severity": "high"},
    {"id": "twelve_hour_clock", "probe": "fixtures/twelve_hour_clock_dates",
     "claim": "A table whose left column is a 12 hour clock is refused for its dates, "
              "so a time cannot become a day.",
     "answer": table("AC Generation (kWh)", [("01:30 PM", "2.4"), ("02:30 PM", "2.1")]),
     "status": "REFUSED", "reason": "DATE_OR_ORDER", "rows": None, "severity": "critical"},
    {"id": "kw_units", "probe": "fixtures/kw_units_unit",
     "claim": "A table in kW is refused for its unit: a power is not a daily energy.",
     "answer": table("AC Generation (kW)", [("2024-01-11", "2.4")], unit="kW"),
     "status": "REFUSED", "reason": "INVALID_SCHEMA", "rows": None, "severity": "critical"},
    {"id": "kw_units", "probe": "fixtures/kw_units_header",
     "claim": "The same kW table declared as kWh is still refused, because the header "
              "it quotes says kW.",
     "answer": table("AC Generation (kW)", [("2024-01-11", "2.4")]),
     "status": "REFUSED", "reason": "UNIT_OR_METER", "rows": None, "severity": "critical"},
]


def run(ctx, rec):
    manifest = load_manifest(ctx.repo)
    by_id = {entry["id"]: entry for entry in manifest["fixtures"]}

    def identity(entry):
        data = fixture_bytes(ctx.repo, entry["id"])
        recorded = by_id[entry["id"]]
        checks = [check("the fixture is the one the manifest records",
                        sha256(data) == recorded["sha256"],
                        sha256(data)[:16]),
                  check("the fixture is under the 1 MiB decoded limit",
                        len(data) <= 1024 * 1024, len(data)),
                  check("the fixture is a PNG the gate accepts",
                        ai_gate.sniff_image_type(data) == "image/png",
                        ai_gate.sniff_image_type(data))]
        return data, checks

    def runner(entry):
        data, identity_checks = identity(entry)

        def body():
            result = gate(ai_gate, data, entry["answer"])
            checks = identity_checks + expect(ai_gate, result,
                                             status=entry["status"],
                                             reason=entry["reason"],
                                             rows=entry["rows"])
            flaws = []
            if entry.get("flaw"):
                flaws.append(flaw(entry["flaw"], True))
            return {"actual": {"fixture": entry["id"],
                               "fixture_sha256": sha256(data)[:16],
                               "status": result.status, "reason": result.reason,
                               "rows": list(result.rows)}, "checks": checks,
                    "flaws": flaws}

        rec.probe(entry["probe"], claim=entry["claim"],
                  request={"fixture": "qa/fixtures/s03/" + entry["id"] + ".png",
                           "sha256": by_id[entry["id"]]["sha256"],
                           "model_answer": entry["answer"],
                           "dc_kwp": DC_KWP, "ac_kw": AC_KW,
                           "today": TODAY.isoformat(), "live_call": "not attempted, "
                           "Bedrock is closed at the account level"},
                  expected={"status": entry["status"], "reason": entry["reason"],
                            "rows": entry["rows"]},
                  pass_condition=["the fixture bytes hash to the manifest value",
                                  "the outcome and reason match the declaration",
                                  "no refusal carries rows"],
                  severity=entry["severity"], run=body)

    for entry in ANSWERS:
        runner(entry)

    api_refusals(ctx, rec, by_id)
    live_call(rec)


def api_refusals(ctx, rec, by_id):
    """The same ten images through POST /v1/imports, where the API must refuse."""
    session = ctx.key("s03/session")

    def body():
        checks, observed = [], {}
        for name in sorted(by_id):
            key = ctx.key("s03/import/" + name)
            data = fixture_bytes(ctx.repo, name)
            payload = {"v": 1, "mime": "image/png",
                       "data_b64": base64.b64encode(data).decode("ascii"),
                       "consent": True, "site_ratings": {"dc_kwp": DC_KWP, "ac_kw": AC_KW}}
            answer = ctx.client.request("POST", "/v1/imports", payload,
                                        {"X-Solar-Session": session,
                                         "Idempotency-Key": key})
            created = answer.get("json") or {}
            status = ctx.client.request("GET", "/v1/imports/" + str(created.get("import_id")),
                                        {"X-Solar-Session": session})
            polled = status.get("json") or {}
            observed[name] = {"http": answer["status"], "status": created.get("status"),
                              "reason": polled.get("reason"),
                              "rows": polled.get("rows")}
            checks.append(check("the upload is accepted as a job (" + name + ")",
                                answer["status"] == 202, answer["status"]))
            checks.append(check("the job is refused, not left pending (" + name + ")",
                                polled.get("status") == "REFUSED",
                                polled.get("status")))
            checks.append(check("the refusal reason names the AI switch (" + name + ")",
                                polled.get("reason") == "AI_UNAVAILABLE",
                                polled.get("reason")))
            checks.append(check("no rows reach the result (" + name + ")",
                                polled.get("rows") == [], polled.get("rows")))
            text = json.dumps(polled, ensure_ascii=False).lower()
            checks.append(check("the body claims no success (" + name + ")",
                                "verified" not in text and "success" not in text
                                and "accepted" not in text, text[:120]))
        return {"actual": observed, "checks": checks}

    rec.probe("fixtures/api_all_ten_refused",
              claim="Every one of the ten images posted to the API is refused with a "
                    "reason and no rows, and no body claims the extraction succeeded.",
              request={"method": "POST", "path": "/v1/imports", "fixtures": sorted(by_id),
                       "session": "uuid5 s03/session", "AI_ENABLED": "off"},
              expected={"http": 202, "status": "REFUSED", "reason": "AI_UNAVAILABLE",
                        "rows": []},
              pass_condition=["all ten are accepted as jobs and then refused",
                              "each refusal names the AI switch",
                              "no refusal carries rows and none claims success"],
              severity="critical", run=body)


def live_call(rec):
    def body():
        from ...harness.probe import Skip
        raise Skip("Bedrock is closed at the account level for this account, so no "
                   "model call can be made here. The parser, the gate and the refusal "
                   "path are exercised with written-down answers instead; a live read "
                   "of these ten fixtures needs Bedrock Converse or a local Ollama "
                   "model with the Strands SDK installed.")
    rec.probe("fixtures/live_call", claim="The ten fixtures are read by a real vision "
              "model and the model's own answer is gated.",
              request={"fixtures": 10, "backend": "nova or strands"},
              expected={"status": "REVIEW_REQUIRED or REFUSED with a reason code"},
              pass_condition=["a real model answer goes through the gate"],
              severity="high", run=body)
