"""Suite 3, part A: the model's answer through the real parser and gate.

Every case here is a model output this suite writes down, handed to the shipped
``ai_gate.extract`` through its ``invoke`` seam. Nothing is inferred: the outcome,
the reason code and the rows are read off the returned ``GateResult``. The table is
deliberately long, because the claim being tested is "on every malformed model
output the system refuses honestly" and "every" is a list of cases, not a sample.
"""

from __future__ import annotations

import json

from backend import ai_gate

from .common import (AC_KW, DC_KWP, TODAY, check, expect, fake_strands, flaw,
                     gate, model, module_missing, note, note_candidate, response,
                     tool_use)

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
GOOD = {
    "kind": "table", "unit": "kWh", "meter": "ac_generation", "mode": "interval",
    "header_text": "Daily AC Generation (kWh)",
    "rows": [{"date": "2024-01-11", "value": "10.5", "source_text": "2024-01-11 10.5"},
             {"date": "2024-01-12", "value": "11.6", "source_text": "2024-01-12 11.6"}],
}
REVIEW_ROWS = [{"date": "2024-01-11", "energy_kwh": 10.5},
               {"date": "2024-01-12", "energy_kwh": 11.6}]


def variant(mutate=None, **fields):
    candidate = json.loads(json.dumps(GOOD))
    if mutate is not None:
        mutate(candidate)
    candidate.update(fields)
    note_candidate(candidate)
    return candidate


def rows_of(*pairs):
    return [{"date": day, "value": value, "source_text": day + " " + value}
            for day, value in pairs]


CASES = []


def case(probe_id, claim, status, reason, *, mut=None, fields=None, text=None,
         rows=None, severity="high", flaw_note=None):
    CASES.append({"probe_id": probe_id, "claim": claim, "status": status,
                  "reason": reason, "mut": mut, "fields": fields or {},
                  "text": text, "rows": rows, "severity": severity,
                  "flaw": flaw_note})


# -- the envelope the model is asked for ------------------------------------- #

case("model/candidate_valid", "A correct candidate is accepted for review with the "
     "rows the image printed, and never as a verified result.", "REVIEW_REQUIRED",
     None, rows=REVIEW_ROWS, severity="critical")
case("model/fenced_json", "A fenced ```json object is refused by the Converse path, "
     "not silently unwrapped.", "REFUSED", "INVALID_SCHEMA",
     text="```json\n" + json.dumps(GOOD) + "\n```")
case("model/trailing_prose", "An object followed by prose is refused.",
     "REFUSED", "INVALID_SCHEMA", text=json.dumps(GOOD) + " These are the rows.")
case("model/leading_prose", "Prose before the object is refused.", "REFUSED",
     "INVALID_SCHEMA", text="Here is the table: " + json.dumps(GOOD))
case("model/empty_answer", "An empty answer is refused instead of parsed as nothing.",
     "REFUSED", "INVALID_SCHEMA", text="")
case("model/not_an_object", "A JSON array is refused.", "REFUSED", "INVALID_SCHEMA",
     text="[1,2,3]")
case("model/oversized_answer", "An answer over 8192 characters is refused before "
     "parsing.", "REFUSED", "INVALID_SCHEMA", text='{"a":"' + "x" * 9000 + '"}')
case("model/duplicate_keys", "Duplicate JSON keys are refused, so the last value "
     "cannot win silently.", "REFUSED", "INVALID_SCHEMA",
     text='{"kind":"table","kind":"table","unit":"kWh","meter":"ac_generation",'
          '"mode":"interval","header_text":"Daily AC Generation (kWh)","rows":[]}')
case("model/missing_key", "A candidate missing one schema key is refused.",
     "REFUSED", "INVALID_SCHEMA", mut=lambda c: c.pop("meter"))
case("model/extra_key", "A candidate carrying a key the schema does not define is "
     "refused.", "REFUSED", "INVALID_SCHEMA", mut=lambda c: c.update(confidence=0.91))
case("model/value_as_number", "A number where the schema wants a string is refused, "
     "not coerced.", "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(value=10.5))
case("model/rows_not_list", "A rows object instead of a list is refused.",
     "REFUSED", "INVALID_SCHEMA", mut=lambda c: c.update(rows={"0": c["rows"][0]}))

# -- the three kinds, and the two null cases -------------------------------- #

case("model/kind_bar_chart", "A bar chart is refused as not a table.",
     "REFUSED", "NOT_TABLE", mut=lambda c: c.update(kind="bar_chart", rows=[]))
case("model/kind_unreadable", "An unreadable image is refused as not a table.",
     "REFUSED", "NOT_TABLE", mut=lambda c: c.update(kind="unreadable", rows=[]))
case("model/kind_unknown", "An invented kind is refused as an invalid schema.",
     "REFUSED", "INVALID_SCHEMA", mut=lambda c: c.update(kind="line_chart"))
case("model/unit_null_on_table", "A table with a null unit is refused: metadata may "
     "not be null when rows are claimed.", "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c.update(unit=None))
case("model/unit_kw", "A unit of kW is refused; only kWh is a daily energy unit.",
     "REFUSED", "INVALID_SCHEMA", mut=lambda c: c.update(unit="kW"))
case("model/meter_export", "An export meter is refused; only AC generation is read.",
     "REFUSED", "INVALID_SCHEMA", mut=lambda c: c.update(meter="export"))
case("model/mode_null", "A table with a null mode is refused.", "REFUSED",
     "INVALID_SCHEMA", mut=lambda c: c.update(mode=None))

# -- the header wording ----------------------------------------------------- #

case("model/header_kw", "A header in kW is refused as a unit problem.",
     "REFUSED", "UNIT_OR_METER", fields={"header_text": "AC Generation (kW)"})
case("model/header_wh", "A header in Wh is refused as a unit problem.",
     "REFUSED", "UNIT_OR_METER", fields={"header_text": "AC Generation (Wh)"})
case("model/header_no_unit", "A header with no kWh at all is refused.",
     "REFUSED", "UNIT_OR_METER", fields={"header_text": "AC Generation"})
case("model/header_export", "A grid export header is refused as a meter problem.",
     "REFUSED", "UNIT_OR_METER", fields={"header_text": "Grid export (kWh)"})
case("model/header_consumption", "A consumption header is refused: it is load, not "
     "generation.", "REFUSED", "UNIT_OR_METER",
     fields={"header_text": "AC consumption (kWh)"})
case("model/header_dc", "A DC header is refused; the plant model needs AC.",
     "REFUSED", "UNIT_OR_METER", fields={"header_text": "DC Generation (kWh)"})
case("model/header_no_generation_word", "A header without a generation word is "
     "refused.", "REFUSED", "UNIT_OR_METER", fields={"header_text": "AC energy (kWh)"})
case("model/header_too_long", "A header over 120 characters is refused.",
     "REFUSED", "INVALID_SCHEMA", fields={"header_text": "AC Generation (kWh) " + "x" * 120})

# -- dates and order -------------------------------------------------------- #

case("model/date_slash", "A dd/mm/yyyy date is refused: the wire wants YYYY-MM-DD.",
     "REFUSED", "DATE_OR_ORDER",
     mut=lambda c: c["rows"][0].update(date="11/01/2024",
                                       source_text="11/01/2024 10.5"))
case("model/date_twelve_hour", "A 12-hour clock label where a date belongs is "
     "refused.", "REFUSED", "DATE_OR_ORDER",
     mut=lambda c: c["rows"][0].update(date="01:30 PM", source_text="01:30 PM 2.4"))
case("model/date_impossible", "A date that does not exist is refused.",
     "REFUSED", "DATE_OR_ORDER",
     mut=lambda c: c["rows"][0].update(date="2024-02-30", source_text="2024-02-30 10.5"))
case("model/dates_unsorted", "Rows read in the wrong order are refused instead of "
     "sorted silently.", "REFUSED", "DATE_OR_ORDER",
     mut=lambda c: c["rows"].reverse())
case("model/date_today", "Today's incomplete day is refused.", "REFUSED",
     "DATE_OR_ORDER", mut=lambda c: c["rows"][1].update(
         date="2026-12-18", source_text="2026-12-18 11.6"))
case("model/date_duplicate", "A repeated date is refused: the series must strictly "
     "increase.", "REFUSED", "DATE_OR_ORDER",
     mut=lambda c: c["rows"][1].update(date="2024-01-11",
                                       source_text="2024-01-11 11.6"))

# -- row values, source text and the decimal rule --------------------------- #

case("model/value_exp_notation", "Exponent notation in a printed value is refused; "
     "the token must be the plain decimal on the screen.", "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(value="1e3", source_text="2024-01-11 1e3"))
case("model/value_negative_zero", "A negative value token is refused, so no row can "
     "carry a signed zero.", "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(value="-0", source_text="2024-01-11 -0"))
case("model/value_decimal_comma", "A decimal comma is refused; 12,4 is not 12.4.",
     "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(value="12,4", source_text="2024-01-11 12,4"))
case("model/value_four_places", "A value with four fractional digits is refused.",
     "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(value="10.5000", source_text="2024-01-11 10.5000"))
case("model/value_too_long", "A value token over 16 characters is refused.",
     "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(value="1" * 17, source_text="2024-01-11 " + "1" * 17))
case("model/source_text_mismatch", "A source_text that disagrees with the value is "
     "refused: the row must quote its own printed line.", "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(source_text="2024-01-11 10.9"))
case("model/source_text_date_only", "A date alone is not a printed row line.",
     "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(source_text="2024-01-11"))
case("model/source_text_too_long", "A source_text over 80 characters is refused.",
     "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(source_text="2024-01-11 10.5 " + "x" * 80))
case("model/row_missing_key", "A row missing source_text is refused.",
     "REFUSED", "INVALID_SCHEMA", mut=lambda c: c["rows"][0].pop("source_text"))

# -- the bounds, each on both sides ---------------------------------------- #

case("model/date_too_long", "A date token over ten characters is refused before it is "
     "compared.", "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c["rows"][0].update(date="2024-01-11T",
                                       source_text="2024-01-11T 10.5"))
case("model/header_at_the_limit", "A header of exactly 120 characters is accepted, so "
     "the bound is 120 and not less.", "REVIEW_REQUIRED", None,
     fields={"header_text": ("AC Generation (kWh) " + "x" * 120)[:120]})

# -- the physical and project bounds --------------------------------------- #

case("model/physical_bound", "A daily energy above 24 x AC kW is refused as "
     "physically impossible.", "REFUSED", "PHYSICAL_BOUND",
     mut=lambda c: c["rows"][0].update(value="999.0", source_text="2024-01-11 999.0"))
case("model/rows_over_bound", "A 15th row is refused; the bound is 14.",
     "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: c.update(rows=rows_of(*[("2024-01-%02d" % day, "1.0")
                                          for day in range(1, 16)])))
case("model/rows_empty", "A table with no rows is refused.",
     "REFUSED", "INVALID_SCHEMA", mut=lambda c: c.update(rows=[]))
case("model/rows_at_bound", "Exactly 14 rows is accepted, so the bound is 14 and not "
     "13.", "REVIEW_REQUIRED", None,
     mut=lambda c: c.update(rows=rows_of(*[("2024-01-%02d" % day, "1.0")
                                          for day in range(1, 15)])))
case("model/sanity_flag_review", "A day above 12 x DC kWp is flagged for manual "
     "confirmation and still only ever reaches review.", "REVIEW_REQUIRED", None,
     mut=lambda c: c["rows"][0].update(value="40.0", source_text="2024-01-11 40.0"))
case("model/physical_bound_at_the_limit", "Exactly 24 x AC kW is accepted, so the "
     "physical bound is 72 kWh on a 3 kW inverter and not less.", "REVIEW_REQUIRED",
     None, mut=lambda c: c["rows"][0].update(value="72.0",
                                             source_text="2024-01-11 72.0"))
case("model/sanity_bound_at_the_limit", "Exactly 12 x DC kWp is accepted without a "
     "manual flag, so the flag starts above 36 kWh on a 3 kWp array.",
     "REVIEW_REQUIRED", None,
     mut=lambda c: c["rows"][0].update(value="36.0", source_text="2024-01-11 36.0"))
case("model/rating_missing", "A missing site rating is refused instead of guessed.",
     "REFUSED", "INVALID_SCHEMA", mut=None, severity="high")

# -- cumulative meters ----------------------------------------------------- #

case("model/cumulative_reset", "A cumulative meter that goes backwards is refused as "
     "a counter reset.", "REFUSED", "COUNTER_RESET",
     mut=lambda c: (c.update(mode="cumulative"),
                    c["rows"][1].update(value="9.0", source_text="2024-01-12 9.0")))
case("model/cumulative_gap", "Cumulative rows with a missing day are refused.",
     "REFUSED", "DATE_OR_ORDER",
     mut=lambda c: (c.update(mode="cumulative"),
                    c["rows"][1].update(date="2024-01-14",
                                        source_text="2024-01-14 11.6")))
case("model/cumulative_baseline_only", "A cumulative answer with only a baseline has "
     "no day to report and is refused.", "REFUSED", "INVALID_SCHEMA",
     mut=lambda c: (c.update(mode="cumulative"), c.update(rows=[c["rows"][0]])))
case("model/cumulative_difference", "A cumulative answer reports the differences "
     "between readings, not the readings.", "REVIEW_REQUIRED", None,
     rows=[{"date": "2024-01-12", "energy_kwh": 11.6}],
     mut=lambda c: (c.update(mode="cumulative"),
                    c["rows"][0].update(value="100.0", source_text="2024-01-11 100.0"),
                    c["rows"][1].update(value="111.6", source_text="2024-01-12 111.6")))

# -- unicode, because a model writes whatever it likes --------------------- #

case("model/unicode_digits_value", "A value written in Devanagari digits is stored as "
     "the decimal it denotes, and the printed token must still agree with it.",
     "REVIEW_REQUIRED", None,
     mut=lambda c: c["rows"][0].update(value="\u0967\u0966.\u096b",
                                       source_text="2024-01-11 \u0967\u0966.\u096b"),
     flaw_note="the schema documents a plain ASCII decimal, but \\d matches Devanagari "
               "digits and float() parses them, so a non-ASCII token is accepted as a "
               "number: wider than the rule as written, though source_text still has to "
               "agree with it")
case("model/unicode_digits_date", "A date written in Devanagari digits is refused: it "
     "is not an ISO date.", "REFUSED", "DATE_OR_ORDER",
     mut=lambda c: c["rows"][0].update(
         date="\u0968\u0966\u0968\u096a-\u0966\u0967-\u0967\u0967",
         source_text="\u0968\u0966\u0968\u096a-\u0966\u0967-\u0967\u0967 10.5"))
case("model/header_emoji_no_unit", "An emoji in the header does not smuggle a unit in: "
     "a header with no kWh is still refused.", "REFUSED", "UNIT_OR_METER",
     fields={"header_text": "AC Generation \U0001f31e \u2014 solar"})
case("model/header_emoji_with_unit", "An emoji beside a correct kWh header does not "
     "change the decision: the row is still reviewed, and the header text is kept as "
     "it was printed.", "REVIEW_REQUIRED", None,
     fields={"header_text": "AC Generation \U0001f31e (kWh)"})


def _build(entry):
    if entry["text"] is not None:
        return entry["text"]
    candidate = variant(entry["mut"], **(entry["fields"] or {}))
    return json.dumps(candidate, ensure_ascii=False)


def run(ctx, rec):
    """The table, then the provider paths, then the answer that must not be trusted."""

    def runner(entry):
        text = _build(entry)
        dc, ac = DC_KWP, AC_KW
        if entry["probe_id"] == "model/rating_missing":
            dc = 0.0
        def body():
            result = gate(ai_gate, PNG, text, dc=dc, ac=ac)
            checks = expect(ai_gate, result, status=entry["status"],
                            reason=entry["reason"], rows=entry["rows"])
            if entry["probe_id"] == "model/sanity_flag_review":
                checks.append(check("the flagged date is named for the reviewer",
                                    result.flags == ("MANUAL_CHECK:2024-01-11",),
                                    list(result.flags)))
            flaws = []
            if entry.get("flaw"):
                flaws.append(flaw(entry["flaw"], True))
            return {"actual": {"status": result.status, "reason": result.reason,
                               "rows": list(result.rows), "flags": list(result.flags),
                               "notes": list(result.notes)},
                    "checks": checks, "flaws": flaws}
        rec.probe(entry["probe_id"], claim=entry["claim"],
                  request={"answer_text": text, "image": "PNG magic bytes, 72 bytes",
                           "dc_kwp": dc, "ac_kw": ac, "today": TODAY.isoformat(),
                           "backend": "nova", "seam": "extract(invoke=...)"},
                  expected={"status": entry["status"], "reason": entry["reason"],
                            "rows": entry["rows"]},
                  pass_condition=["the outcome and reason match the declaration",
                                  "a refusal carries no rows",
                                  "a review carries the declared rows"],
                  severity=entry["severity"], run=body)

    for entry in CASES:
        runner(entry)

    provider_paths(rec)
    manual_paths(ctx, rec)


def provider_paths(rec):
    """The two model backends and their failure modes, with no SDK and no network."""

    def stop_case(probe_id, claim, stop):
        def body():
            result = gate(ai_gate, PNG, GOOD, invoke=model(json.dumps(GOOD), stop=stop))
            checks = expect(ai_gate, result, status="REFUSED", reason="AI_UNAVAILABLE")
            checks.append(check("the note says the output was truncated or unusable",
                                bool(result.notes), list(result.notes)))
            return {"actual": {"status": result.status, "reason": result.reason,
                               "notes": list(result.notes)}, "checks": checks}
        rec.probe(probe_id, claim=claim,
                  request={"answer": json.dumps(GOOD), "stopReason": stop,
                           "today": TODAY.isoformat()},
                  expected={"status": "REFUSED", "reason": "AI_UNAVAILABLE"},
                  pass_condition=["a stop reason the gate cannot trust is a refusal",
                                  "no rows are reported"],
                  severity="high", run=body)

    stop_case("model/stop_max_tokens", "An answer cut off by the token limit is "
              "refused, never parsed as a short table.", "max_tokens")
    stop_case("model/stop_unknown", "A stop reason outside the three the parser knows "
              "is refused.", "guardrail_intervened")

    def no_blocks():
        result = gate(ai_gate, PNG, {"stopReason": "end_turn",
                                     "output": {"message": {"content": []}}})
        return {"actual": {"status": result.status, "reason": result.reason},
                "checks": expect(ai_gate, result, status="REFUSED",
                                 reason="AI_UNAVAILABLE")}
    rec.probe("model/no_content_blocks", claim="An answer with no content block is a "
              "refusal, not an empty candidate.", request={"answer": {"content": []}},
              expected={"status": "REFUSED", "reason": "AI_UNAVAILABLE"},
              pass_condition=["a missing answer is refused", "no rows are reported"],
              severity="high", run=no_blocks)

    def tool_block():
        result = gate(ai_gate, PNG, tool_use(GOOD))
        checks = expect(ai_gate, result, status="REVIEW_REQUIRED", rows=REVIEW_ROWS)
        return {"actual": {"status": result.status, "rows": list(result.rows)},
                "checks": checks}
    rec.probe("model/tool_use_block", claim="A forced-tool answer is parsed by the "
              "same gate as a text answer, so a provider that switches shape cannot "
              "skip validation.", request={"answer": {"toolUse": GOOD}},
              expected={"status": "REVIEW_REQUIRED", "rows": REVIEW_ROWS},
              pass_condition=["the tool payload is validated like any candidate"],
              severity="high", run=tool_block)

    def boto3_missing():
        import os
        saved = {name: os.environ.get(name) for name in ("BEDROCK_REGION",
                                                         "BEDROCK_MODEL_ID")}
        os.environ["BEDROCK_REGION"] = "ap-south-1"
        os.environ["BEDROCK_MODEL_ID"] = "apac.amazon.nova-lite-v1:0"
        try:
            with module_missing("boto3"):
                result = gate(ai_gate, PNG, None, invoke=None)
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        checks = expect(ai_gate, result, status="REFUSED", reason="AI_UNAVAILABLE")
        checks.append(check("the note names the missing SDK, not a provider story",
                            "sdk" in " ".join(result.notes).lower()
                            or "unavailable" in " ".join(result.notes).lower(),
                            list(result.notes)))
        return {"actual": {"status": result.status, "reason": result.reason,
                           "notes": list(result.notes)}, "checks": checks}
    rec.probe("model/nova_sdk_missing", claim="With the Bedrock SDK absent the Converse "
              "path refuses AI_UNAVAILABLE instead of raising out of the route.",
              request={"backend": "nova", "invoke": None, "boto3": "not importable",
                       "BEDROCK_REGION": "ap-south-1"},
              expected={"status": "REFUSED", "reason": "AI_UNAVAILABLE"},
              pass_condition=["the refusal is AI_UNAVAILABLE", "no rows are reported"],
              severity="high", run=boto3_missing)

    def strands_fenced():
        with fake_strands("```json\n" + json.dumps(GOOD) + "\n```") as seen:
            result = gate(ai_gate, PNG, None, backend="strands", invoke=None)
        checks = expect(ai_gate, result, status="REVIEW_REQUIRED", rows=REVIEW_ROWS)
        checks.append(check("the adapter sent a content-block list, not a string",
                            isinstance(seen.get("prompt"), list),
                            type(seen.get("prompt")).__name__))
        return {"actual": {"status": result.status, "rows": list(result.rows),
                           "prompt_type": type(seen.get("prompt")).__name__},
                "checks": checks}
    rec.probe("model/strands_fenced_json", claim="The Strands path unwraps exactly one "
              "fenced object before the strict parser sees it, because an Ollama "
              "model fences everything.", request={"backend": "strands",
                                                   "answer": "one ```json fence"},
              expected={"status": "REVIEW_REQUIRED", "rows": REVIEW_ROWS},
              pass_condition=["the fenced object is unwrapped and gated normally"],
              severity="high", run=strands_fenced)

    def strands_fence_junk():
        with fake_strands("```json\nHere is the table: 12.4 kWh\n```"):
            result = gate(ai_gate, PNG, None, backend="strands", invoke=None)
        return {"actual": {"status": result.status, "reason": result.reason},
                "checks": expect(ai_gate, result, status="REFUSED",
                                 reason="INVALID_SCHEMA")}
    rec.probe("model/strands_fence_junk", claim="A fence around prose is not unwrapped; "
              "the answer is refused.", request={"backend": "strands",
                                                 "answer": "fence around prose"},
              expected={"status": "REFUSED", "reason": "INVALID_SCHEMA"},
              pass_condition=["prose inside a fence is still prose"], severity="high",
              run=strands_fence_junk)

    def strands_error(error, expected_reason, probe_id, claim):
        def body():
            with fake_strands("", error=error):
                result = gate(ai_gate, PNG, None, backend="strands", invoke=None)
            notes = " ".join(result.notes)
            checks = expect(ai_gate, result, status="REFUSED",
                            reason=expected_reason)
            checks.append(check("the note names the exception class so a dead call is "
                                "diagnosable", type(error).__name__ in notes, notes))
            checks.append(check("the note carries nothing from the OS or the image",
                                str(error).strip() not in notes
                                if str(error).strip() else True, notes))
            return {"actual": {"status": result.status, "reason": result.reason,
                               "notes": list(result.notes)}, "checks": checks}
        rec.probe(probe_id, claim=claim,
                  request={"backend": "strands", "exception": type(error).__name__},
                  expected={"status": "REFUSED", "reason": expected_reason},
                  pass_condition=["the reason maps the failure class",
                                  "the note names the class and leaks nothing"],
                  severity="high", run=body)

    strands_error(FileNotFoundError(2, "No such file or directory"),
                  "AI_UNAVAILABLE", "model/strands_sdk_error",
                  "A dead Strands call refuses with AI_UNAVAILABLE and names the "
                  "exception class, not the provider's message.")
    strands_error(TimeoutError("request timed out"), "TIMEOUT",
                  "model/strands_timeout",
                  "A Strands timeout maps to TIMEOUT, not to a generic outage.")

    def strands_missing():
        with module_missing("strands"):
            result = gate(ai_gate, PNG, None, backend="strands", invoke=None)
        notes = " ".join(result.notes)
        checks = expect(ai_gate, result, status="REFUSED", reason="AI_UNAVAILABLE")
        checks.append(check("the note says the SDK is not installed",
                            "not installed" in notes.lower(), notes))
        return {"actual": {"status": result.status, "reason": result.reason,
                           "notes": list(result.notes)}, "checks": checks}
    rec.probe("model/strands_sdk_missing", claim="With Strands absent the path refuses "
              "AI_UNAVAILABLE and says the SDK is missing.",
              request={"backend": "strands", "strands": "not importable"},
              expected={"status": "REFUSED", "reason": "AI_UNAVAILABLE"},
              pass_condition=["the refusal names the missing SDK"], severity="high",
              run=strands_missing)

    def strands_image():
        with fake_strands(json.dumps(GOOD)) as seen:
            result = gate(ai_gate, PNG, None, backend="strands", invoke=None)
        prompt = seen.get("prompt")
        blocks = [block for block in (prompt or [])
                  if isinstance(block, dict) and "image" in block]
        block = blocks[0] if blocks else {}
        checks = expect(ai_gate, result, status="REVIEW_REQUIRED", rows=REVIEW_ROWS)
        checks.append(check("the exact image bytes travel with the prompt",
                            block.get("image", {}).get("source", {}).get("bytes") == PNG,
                            "bytes differ" if blocks else "no image block"))
        checks.append(check("the format comes from the magic bytes",
                            block.get("image", {}).get("format") == "png",
                            block.get("image", {}).get("format")))
        return {"actual": {"status": result.status,
                           "blocks": [sorted(b) for b in (prompt or [])
                                      if isinstance(b, dict)]},
                "checks": checks}
    rec.probe("model/strands_image_block", claim="The Strands path sends the screenshot "
              "itself in a content block, so the model is reading the image and not a "
              "description of it.", request={"backend": "strands",
                                             "image": "PNG magic bytes, 72 bytes"},
              expected={"image_block": {"format": "png", "source": "the exact bytes"}},
              pass_condition=["one image block carries the exact bytes"],
              severity="critical", run=strands_image)

    def template():
        result = gate(ai_gate, PNG, GOOD, backend="template")
        notes = " ".join(result.notes).lower()
        checks = expect(ai_gate, result, status="REFUSED", reason="AI_UNAVAILABLE")
        checks.append(check("the note says AI is disabled in this deployment",
                            "disabled" in notes, notes))
        return {"actual": {"status": result.status, "reason": result.reason,
                           "notes": list(result.notes)}, "checks": checks}
    rec.probe("model/template_backend", claim="With AI off the extraction refuses "
              "AI_UNAVAILABLE and says AI is disabled, even if an answer is supplied.",
              request={"backend": "template", "answer": GOOD},
              expected={"status": "REFUSED", "reason": "AI_UNAVAILABLE"},
              pass_condition=["no model is consulted", "the note names the switch"],
              severity="critical", run=template)

    def switch():
        import os
        saved = os.environ.get("AI_ENABLED")
        os.environ.pop("AI_ENABLED", None)
        try:
            off = ai_gate.resolve_backend()
        finally:
            if saved is not None:
                os.environ["AI_ENABLED"] = saved
        names = {"strands": ai_gate.resolve_backend("strands"),
                 "nova": ai_gate.resolve_backend("nova"),
                 "nonsense": ai_gate.resolve_backend("nonsense")}
        return {"actual": {"ai_off": off, "explicit": names},
                "checks": [check("AI off resolves to the template backend",
                                 off == "template", off),
                           check("a known backend name is kept",
                                 names["strands"] == "strands"
                                 and names["nova"] == "nova", names),
                           check("an unknown name falls back to template",
                                 names["nonsense"] == "template", names)]}
    rec.probe("model/backend_switch", claim="The backend switch keeps the two known "
              "model names, falls back to template for an unknown one, and never "
              "reaches a model with AI off.", request={"AI_ENABLED": "unset",
                                                       "names": ["strands", "nova",
                                                                 "nonsense"]},
              expected={"ai_off": "template", "nonsense": "template"},
              pass_condition=["all three mappings hold"], severity="high", run=switch)


def manual_paths(ctx, rec):
    """The reviewer's confirmation step, the one refusal reason a person triggers."""

    def flagged():
        candidate = variant(lambda c: c["rows"][0].update(value="40.0",
                                                          source_text="2024-01-11 40.0"))
        return ai_gate.gate_candidate(candidate, dc_kwp=DC_KWP, ac_kw=AC_KW, today=TODAY)

    def decline():
        result = ai_gate.confirm_manual(flagged(), accepted=False)
        note(result)
        return {"actual": {"status": result.status, "reason": result.reason,
                           "notes": list(result.notes)},
                "checks": expect(ai_gate, result, status="REFUSED",
                                 reason="MANUAL_CHECK")}
    rec.probe("model/manual_decline_refused", claim="A reviewer declining a flagged row "
              "produces the MANUAL_CHECK refusal and no rows.", request={
                  "candidate": "a 40.0 kWh row on a 3 kW plant",
                  "reviewer": "declines"},
              expected={"status": "REFUSED", "reason": "MANUAL_CHECK"},
              pass_condition=["the decline is a refusal with that reason",
                              "no rows survive the decline"], severity="high",
              run=decline)

    def accept():
        base = flagged()
        confirmed = ai_gate.confirm_manual(base, accepted=True, dc_kwp=None)
        note(confirmed)
        try:
            ai_gate.confirm_manual(base, accepted=True, dc_kwp=DC_KWP)
            refused = None
        except ai_gate.GateError as error:
            refused = error.reason
        checks = expect(ai_gate, confirmed, status="REVIEW_REQUIRED",
                        rows=[{"date": "2024-01-11", "energy_kwh": 40.0},
                              {"date": "2024-01-12", "energy_kwh": 11.6}])
        checks.append(check("an acceptance that skips the per-date confirmation is "
                            "refused as MANUAL_CHECK", refused == "MANUAL_CHECK", refused))
        checks.append(check("the accepted result says it was manually confirmed",
                            "MANUAL_CONFIRMED" in confirmed.notes,
                            list(confirmed.notes)))
        return {"actual": {"status": confirmed.status, "flags": list(confirmed.flags),
                           "notes": list(confirmed.notes), "rating_path": refused},
                "checks": checks}
    rec.probe("model/manual_accept_keeps_review", claim="Accepting a flagged row keeps "
              "the result at review, clears the flag, and still refuses an acceptance "
              "that does not name the rating.", request={
                  "candidate": "a 40.0 kWh row on a 3 kW plant",
                  "reviewer": "accepts"},
              expected={"status": "REVIEW_REQUIRED", "notes": ["MANUAL_CONFIRMED"]},
              pass_condition=["the accepted row is still only reviewed",
                              "the rating-less acceptance is refused"],
              severity="high", run=accept)

    def reachable():
        from pathlib import Path
        api = Path(ctx.repo) / "backend" / "api.py"
        page = Path(ctx.repo) / "web" / "src" / "view_input_why.ts"
        api_text = api.read_text(encoding="utf-8") if api.is_file() else ""
        page_text = page.read_text(encoding="utf-8") if page.is_file() else ""
        return {"actual": {"api_calls_confirm_manual": "confirm_manual" in api_text,
                           "page_has_manual_check_copy": "MANUAL_CHECK" in page_text},
                "checks": [
                    check("the page carries copy for the MANUAL_CHECK refusal",
                          "MANUAL_CHECK" in page_text, "MANUAL_CHECK" in page_text),
                    check("the documented reason exists in the contract",
                          "MANUAL_CHECK" in ai_gate.REASONS,
                          "MANUAL_CHECK" in ai_gate.REASONS),
                ],
                "flaws": [flaw("MANUAL_CHECK is documented, and the page has copy for "
                               "it, but no route calls confirm_manual: the API can "
                               "never emit that reason", "confirm_manual" not in api_text)]}
    rec.probe("model/manual_check_reachable_from_the_api", claim="The MANUAL_CHECK "
              "refusal the page renders is a reason the API can actually produce.",
              request={"scan": ["backend/api.py", "web/src/view_input_why.ts"]},
              expected={"api_calls_confirm_manual": True},
              pass_condition=["the page and the contract carry the reason"],
              severity="medium", run=reachable)
