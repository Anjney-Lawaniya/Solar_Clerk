"""Suite 3, part D: the brief is the second model path, and it may not write numbers.

The module's promise is that the model picks phrase IDs and code formats every
number. These probes hand the brief path answers a model might really give (an
invented figure, a disallowed action, prose in Hindi, a fenced object) and check two
things every time: the answer is not used, and no number reaches the text that the
code would not have written itself.
"""

from __future__ import annotations

import json

from backend import ai_gate

from .common import (COVERED, check, flaw, ledger, model, number_tokens)

ALLOWED = '{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED","caveat":"SCENARIO_ONLY"}'


def run(ctx, rec):
    base = ledger()
    fixed = ai_gate.build_brief(base, backend="template")
    fixed_tokens = number_tokens(fixed.en) | number_tokens(fixed.hi)

    def probe(probe_id, claim, answer, *, style, severity="high", extra=None,
              backend="nova"):
        def body():
            invoke = None if answer is None else model(answer)
            brief = ai_gate.build_brief(base, backend=backend, invoke=invoke)
            COVERED["brief_styles"].add(brief.style)
            text = brief.en + " " + brief.hi
            tokens = number_tokens(text)
            invented = sorted(tokens - fixed_tokens)
            checks = [
                check("the brief style is " + style, brief.style == style, brief.style),
                check("both languages are present", bool(brief.en) and bool(brief.hi),
                      [len(brief.en), len(brief.hi)]),
                check("no number appears that code did not format", invented == [],
                      invented),
                check("the wire body carries en, hi and style",
                      sorted(brief.to_wire()) == ["en", "hi", "style"],
                      sorted(brief.to_wire())),
            ]
            flaws = []
            if extra is not None:
                extra(brief, checks, flaws)
            return {"actual": {"style": brief.style, "en": brief.en, "hi": brief.hi,
                               "ids": brief.ids, "invented_numbers": invented},
                    "checks": checks, "flaws": flaws}
        rec.probe(probe_id, claim=claim,
                  request={"ledger": base, "model_answer": answer,
                           "backend": backend, "seam": "build_brief(invoke=...)"},
                  expected={"style": style, "invented_numbers": []},
                  pass_condition=["the declared style is what came back",
                                  "both languages are non-empty",
                                  "every number in the text is one code formatted"],
                  severity=severity, run=body)

    probe("brief/template_fixed", "With AI off the brief is the fixed template and "
          "carries the slots code formatted.", None, style="fixed", severity="critical",
          backend="template")
    probe("brief/model_picks_allowed", "A model that picks the three permitted IDs is "
          "used, and its pick is labelled nova_ids.", ALLOWED, style="nova_ids",
          severity="critical")
    probe("brief/model_invented_number", "A model answer carrying an extra figure is "
          "discarded whole, not partly used.",
          '{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED",'
          '"caveat":"SCENARIO_ONLY","note":"9999 kWh lost"}', style="fixed",
          severity="critical")
    probe("brief/model_free_text", "A model that answers in prose instead of IDs falls "
          "back to the fixed template.",
          "Charge the battery to 91% before the outage and save 40%.", style="fixed")
    probe("brief/model_disallowed_action", "A model that picks an action the outcome "
          "does not permit falls back, so the advice cannot be reworded into another "
          "action.", '{"opener":"OBSERVED_GAP","action":"WASH_QUOTE",'
                     '"caveat":"SCENARIO_ONLY"}', style="fixed", severity="critical")
    probe("brief/model_unknown_caveat", "An invented caveat ID falls back.",
          '{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED","caveat":"MADE_UP"}',
          style="fixed")
    probe("brief/model_fenced", "A fenced object on the brief path falls back: the "
          "strict parser is the same one.",
          "```json\n" + ALLOWED + "\n```", style="fixed")
    probe("brief/model_devanagari_prose", "Hindi prose in place of IDs falls back, so "
          "the model cannot author the Hindi sentence either.",
          '{"opener":"\u0905\u0902\u0924\u0930 \u0939\u0948","action":"PRECHARGE_ADVISED",'
          '"caveat":"SCENARIO_ONLY"}', style="fixed")
    probe("brief/model_missing_group", "An answer missing one of the three groups "
          "falls back.", '{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED"}',
          style="fixed")

    def hindi_check():
        brief = ai_gate.build_brief(base, backend="template")
        devanagari = sum(1 for char in brief.hi if "\u0900" <= char <= "\u097f")
        return {"actual": {"hi": brief.hi, "devanagari_chars": devanagari},
                "checks": [
                    check("the Hindi sentence is real Devanagari, not transliteration",
                          devanagari >= 20, devanagari),
                    check("the formatted target appears in both languages",
                          "82%" in brief.en and "82%" in brief.hi,
                          [brief.en, brief.hi]),
                    check("the residual slot is formatted with its unit",
                          "1.20 kWh" in brief.en, brief.en),
                ]}
    rec.probe("brief/devanagari_and_slots", claim="The fixed brief carries the same "
              "formatted slot in both languages, in real Devanagari.",
              request={"ledger": base, "backend": "template"},
              expected={"devanagari_chars": ">= 20", "target": "82%"},
              pass_condition=["Hindi is Devanagari", "both languages carry the slot"],
              severity="high", run=hindi_check)

    def no_number_from_model():
        """The invariant, over every answer above, in one place."""
        answers = [ALLOWED, "Charge to 91% and save 40%.", None,
                   '{"opener":"OBSERVED_GAP","action":"WASH_QUOTE",'
                   '"caveat":"SCENARIO_ONLY","target":"99%"}']
        seen, bad = {}, []
        for index, answer in enumerate(answers):
            invoke = None if answer is None else model(answer)
            brief = ai_gate.build_brief(base, backend="nova", invoke=invoke)
            tokens = number_tokens(brief.en) | number_tokens(brief.hi)
            outside = sorted(tokens - fixed_tokens)
            seen[str(index)] = {"style": brief.style, "outside": outside}
            if outside:
                bad.append(outside)
        return {"actual": seen, "checks": [
            check("no answer put a number into the brief that code did not format",
                  bad == [], bad)]}
    rec.probe("brief/model_never_writes_a_number", claim="Across a permitted pick, a "
              "prose answer, a template fallback and an answer carrying a figure, "
              "every number in the brief comes from the slots.",
              request={"answers": 4, "ledger": base},
              expected={"numbers_outside_the_slots": []},
              pass_condition=["no number outside the slot set in any of the four"],
              severity="critical", run=no_number_from_model)
