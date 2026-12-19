"""Suite 13: language and accessibility, driven through a real browser.

Two halves, both judged from what the browser measured rather than from the markup:

    Hindi      the wire brief is the whole Hindi surface. A run with a long Hindi
               brief is rendered end to end, the copy button is read back, every
               element carrying Devanagari is measured for clipping, and the printed
               sheet is checked for a Devanagari font in the PDF Chromium produced.
    keyboard   the focus order through the whole page, whether focus is visible at
               every stop, whether the skip link lands where it says, and whether a
               run can be started with the keyboard alone.
    labels     heading order, the chart's accessible name and description, and the
               accessible name of every control.

Contrast is measured on every element that carries its own text, from computed
colours composited over the real background. An element whose background is a
gradient is reported as not measurable rather than guessed at.

What this suite does not do: no screen reader, no second browser engine, no zoom or
reflow test at 400%, and no colour-blindness simulation. Those are named in the
report as uncovered.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from qa.suites.s05.browser import Spec, Wire, check, declare, flaw, judge

from . import checks

SUITE = {
    "number": 13,
    "id": "s13_language_a11y",
    "title": "Language and accessibility",
    "module": "qa.suites.s13",
    "built": True,
    "requires": ["playwright"],
    "covers": "the Hindi brief end to end, Devanagari fit in the panels and on the "
              "printed sheet, the copy button, keyboard-only navigation and focus "
              "order, contrast on every text and badge, chart and control labels, "
              "heading order",
}

HINDI = Path(__file__).resolve().parents[2] / "fixtures" / "s13" / "hindi.json"
DEVANAGARI = "\u0900"


def has_devanagari(text: str) -> bool:
    return any(DEVANAGARI <= character <= "\u097f" for character in text or "")


def specs(ctx, rig, baseline):
    briefs = json.loads(HINDI.read_text(encoding="utf-8"))["briefs"]
    out = []

    def hindi_body(text: str) -> dict:
        body = json.loads(json.dumps(baseline))
        body["brief"]["hi"] = text
        return body

    # ------------------------------------------------------------------ #
    # meta: the three measurements can fail
    # ------------------------------------------------------------------ #

    def meta_contrast():
        session = rig.page().open()
        try:
            clean = session.page.evaluate(checks.CONTRAST_JS)
            session.page.evaluate(
                """() => {
                    const node = document.getElementById('sheet-window');
                    node.style.color = 'rgb(238, 238, 238)';
                    node.style.backgroundColor = 'rgb(255, 255, 255)';
                }""")
            dirty = session.page.evaluate(checks.CONTRAST_JS)
            flagged = [row for row in dirty if not row["ok"]]
            return {
                "actual": {"clean_violations": len([row for row in clean if not row["ok"]]),
                           "after_injection": flagged[:3]},
                "checks": [
                    check("the checker found the injected light-on-white text",
                          any("#sheet-window" in row["element"] for row in flagged),
                          [row["element"] for row in flagged][:5]),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/contrast_checker_catches_a_failure",
        "The contrast checker flags an element painted #eeeeee on white, so a green "
        "contrast probe means something.",
        {"injection": "#sheet-window colour #eee on #fff"},
        {"flagged": "the injected element"},
        ["the injected element is reported below its required ratio"],
        "high", meta_contrast))

    def meta_headings():
        session = rig.page().open()
        try:
            before = session.page.evaluate(checks.HEADINGS_JS)
            before_levels = [item["level"] for item in before]
            session.page.evaluate(
                """() => {
                    const h = document.createElement('h5');
                    h.textContent = 'qa meta heading';
                    document.getElementById('why').appendChild(h);
                }""")
            after = session.page.evaluate(checks.HEADINGS_JS)
            levels = [item["level"] for item in after]
            skipped = [(levels[index], levels[index + 1])
                       for index in range(len(levels) - 1)
                       if levels[index + 1] - levels[index] > 1]
            return {
                "actual": {"before": levels, "after": levels, "skipped": skipped},
                "checks": [
                    check("the injected h5 shows up as a skipped level", bool(skipped), skipped),
                    check("the page's own headings are a clean sequence",
                          all(before_levels[index + 1] - before_levels[index] <= 1
                              for index in range(len(before_levels) - 1)),
                          before_levels),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/heading_checker_catches_a_skip",
        "The heading check reports a skipped level when one is injected, and the page's "
        "own headings do not skip.",
        {"injection": "an h5 appended to the Why panel"},
        {"skipped": "reported"},
        ["the injected skip is reported", "the page's own order is clean"],
        "high", meta_headings))

    def meta_clip():
        session = rig.page(Wire(hindi_body(briefs["compound"]))).open()
        try:
            clean = session.page.evaluate(checks.DEVANAGARI_JS)
            session.page.evaluate(
                """() => {
                    const node = document.getElementById('sheet-window');
                    node.style.width = '40px';
                    node.style.overflow = 'hidden';
                    node.style.whiteSpace = 'nowrap';
                    node.textContent = '\\u0935\\u093f\\u0926\\u094d\\u092f\\u0941\\u0924\\u094d\\u092a\\u094d\\u0930\\u0935\\u093e\\u0939';
                }""")
            dirty = session.page.evaluate(checks.DEVANAGARI_JS)
            overflowing = [row for row in dirty["rows"] if row["overflow_x"]]
            return {
                "actual": {"clean_overflow": [row["element"] for row in clean["rows"]
                                              if row["overflow_x"]],
                           "after_injection": overflowing[:3]},
                "checks": [
                    check("the fit check reports the injected overflow",
                          any("#sheet-window" in row["element"] for row in overflowing),
                          [row["element"] for row in overflowing][:5]),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/devanagari_fit_catches_an_overflow",
        "The Devanagari fit check reports an element whose text is wider than its box, "
        "so a green fit probe means something.",
        {"injection": "#sheet-window forced to 40px with a long Devanagari word"},
        {"reported": "the injected element"},
        ["the injected overflow is reported"],
        "high", meta_clip))

    # ------------------------------------------------------------------ #
    # Hindi end to end
    # ------------------------------------------------------------------ #

    def hindi_renders():
        text = briefs["long"]
        session = rig.page(Wire(hindi_body(text))).open()
        try:
            outcome = judge(session)
            state = session.render_state()
            outcome["actual"].update({
                "headline_hi": state["headline_hi"], "brief_hi": state["brief_hi"],
                "sheet_hi": state["sheet_headline_hi"],
                "characters": len(text)})
            outcome["checks"] += [
                check("the headline Hindi line is the wire brief, in full",
                      state["headline_hi"] == text, state["headline_hi"]),
                check("the brief under the sheet is the wire brief, in full",
                      state["brief_hi"] == text, state["brief_hi"]),
                check("the installer sheet carries the Hindi brief, in full",
                      state["sheet_headline_hi"] == text, state["sheet_headline_hi"]),
                check("the Hindi text is Devanagari, not transliterated",
                      has_devanagari(state["headline_hi"]), None),
                check("no mojibake in the Hindi text",
                      not any(marker in (state["brief_hi"] or "")
                              for marker in ("\ufffd", "Ã", "â€")), None),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "lang/hindi_brief_renders_end_to_end",
        "A long Hindi brief reaches all three places it is shown, in full, in "
        "Devanagari, with no mojibake.",
        {"brief.hi": "the long Hindi fixture", "characters": len(briefs["long"])},
        {"headline": "identical", "brief": "identical", "sheet": "identical"},
        ["all three copies equal the wire text", "the text is Devanagari",
         "no replacement characters", "no console error, no undefined, no NaN"],
        "critical", hindi_renders))

    def hindi_fits_panels():
        session = rig.page(Wire(hindi_body(briefs["long"]))).open()
        try:
            outcome = judge(session)
            measured = session.page.evaluate(checks.DEVANAGARI_JS)
            rows = measured["rows"]
            overflow = [row for row in rows if row["overflow_x"] or row["overflow_y"]]
            clipped = [row for row in rows if row["clipped_by"]]
            # tofu_suspect is recorded, not judged: a canvas measurement of a font
            # stack is a weak signal, and the real glyph check is the Devanagari font
            # embedded in the printed PDF (lang/devanagari_fits_on_the_printed_sheet).
            outcome["actual"].update({"elements": len(rows), "overflow": overflow[:4],
                                      "clipped": clipped[:4],
                                      "tofu_suspect": measured["tofu_suspect"],
                                      "sample_widths": measured.get("sample_widths")})
            outcome["checks"] += [
                check("at least one element carries Devanagari", len(rows) >= 3, len(rows)),
                check("the font stack of a Devanagari element names a Devanagari family",
                      any("Devanagari" in (row["font"] or "") or "Nirmala" in (row["font"] or "")
                          for row in rows),
                      [row["font"] for row in rows][:3]),
                check("no Devanagari element is wider or taller than its box",
                      not overflow, [row["element"] for row in overflow]),
                check("no ancestor with hidden overflow clips a Devanagari element",
                      not clipped, [row["element"] for row in clipped]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "lang/devanagari_fits_in_the_panels",
        "Every element carrying the long Hindi brief fits its box, with no ancestor "
        "clipping it, on screen.",
        {"brief.hi": "the long Hindi fixture"},
        {"overflow": 0, "clipped": 0},
        ["no Devanagari element overflows", "no ancestor clips it",
         "no console error, no undefined, no NaN"],
        "critical", hindi_fits_panels))

    def hindi_fits_the_sheet():
        session = rig.page(Wire(hindi_body(briefs["long"]))).open()
        try:
            facts = session.print_layout()
            target = session.rig.ctx.run_dir / "s13" / "hindi-sheet.pdf"
            pdf = session.pdf(target)
            devanagari_fonts = [name for name in pdf["fonts"]
                                if "Devanagari" in name or "Nirmala" in name or "Mangal" in name]
            outcome = judge(session)
            outcome["actual"].update({"print": {key: facts.get(key) for key in
                                                ("overflow_right", "overflow_bottom",
                                                 "tight_text", "clipped_boxes", "ids_left")},
                                      "pdf_pages": pdf["pages"], "fonts": pdf["fonts"]})
            outcome["checks"] += [
                check("the sheet's Hindi line fits its box",
                      facts.get("tight_text") == 0 and facts.get("clipped_boxes") == 0,
                      [facts.get("tight_text"), facts.get("clipped_boxes")]),
                check("the printed sheet is still one page", pdf["pages"] == 1, pdf["pages"]),
                check("a Devanagari font is embedded in the PDF, so the Hindi printed as "
                      "glyphs and not as boxes", bool(devanagari_fonts), pdf["fonts"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "lang/devanagari_fits_on_the_printed_sheet",
        "The printed sheet carries the long Hindi brief without clipping, stays one "
        "page, and embeds a Devanagari font in the PDF.",
        {"brief.hi": "the long Hindi fixture", "action": "print, then read the PDF"},
        {"tight_text": 0, "pages": 1, "devanagari_font": True},
        ["no clipped text on the sheet", "one page",
         "a Devanagari font is embedded"],
        "critical", hindi_fits_the_sheet))

    def compound_word():
        session = rig.page(Wire(hindi_body(briefs["compound"]))).open()
        try:
            outcome = judge(session)
            measured = session.page.evaluate(checks.DEVANAGARI_JS)
            rows = measured["rows"]
            overflow = [row for row in rows if row["overflow_x"]]
            outcome["actual"]["overflow"] = overflow[:4]
            outcome["checks"].append(
                check("one unbreakable compound word does not overflow its box",
                      not overflow, [row["element"] for row in overflow]))
            if overflow:
                outcome["flaws"].append(
                    flaw("a long unbreakable Devanagari compound overflows "
                         + str([row["element"] for row in overflow][:2]), True))
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "lang/unbreakable_compound_word",
        "A single long Devanagari compound word does not overflow the panel it is in.",
        {"brief.hi": "compound", "word": briefs["compound"]},
        {"overflow": 0},
        ["no element overflows", "no console error, no undefined, no NaN"],
        "medium", compound_word))

    def empty_hindi():
        session = rig.page(Wire(hindi_body(briefs["empty"]))).open()
        try:
            outcome = judge(session)
            state = session.render_state()
            outcome["actual"].update({"headline_hi": state["headline_hi"],
                                      "brief_hi": state["brief_hi"]})
            outcome["checks"].append(
                check("an empty Hindi brief leaves an empty line, not the English one "
                      "or a placeholder", state["headline_hi"] == "", state["headline_hi"]))
            if state["headline_hi"] == "":
                outcome["flaws"].append(
                    flaw("an empty brief.hi renders an empty paragraph with no fallback "
                         "to English, so a Hindi reader sees a blank line", True))
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "lang/empty_hindi_brief",
        "An empty Hindi brief renders as an empty line rather than falling back to "
        "English, which leaves a Hindi reader with nothing.",
        {"brief.hi": ""},
        {"headline_hi": ""},
        ["the page renders", "no console error, no undefined, no NaN"],
        "medium", empty_hindi))

    # ------------------------------------------------------------------ #
    # the copy button
    # ------------------------------------------------------------------ #

    CAPTURE = """
    () => {
      window.__copied = [];
      const clip = navigator.clipboard;
      if (clip === undefined) { navigator.clipboard = {}; }
      navigator.clipboard.writeText = (text) => {
        window.__copied.push(text);
        return Promise.resolve();
      };
    }
    """

    def copy_both():
        text = briefs["shipped"]
        session = rig.page(Wire(hindi_body(text))).open()
        try:
            session.page.evaluate(CAPTURE)
            session.page.click("#copy-brief")
            session.page.wait_for_timeout(200)
            copied = session.page.evaluate("() => window.__copied")
            state = session.render_state()
            expected = state["brief_en"] + "\n\n" + text
            outcome = judge(session)
            outcome["actual"].update({"copied": copied, "expected": expected,
                                      "status": state["evidence_status"]})
            outcome["checks"] += [
                check("the copy button wrote exactly one clipboard entry",
                      len(copied) == 1, copied),
                check("the clipboard holds the English brief, a blank line, then the "
                      "Hindi brief", copied == [expected], copied),
                check("the page says both languages were copied",
                      "Both languages" in (state["evidence_status"] or ""),
                      state["evidence_status"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "lang/copy_button_gives_both_languages",
        "The copy button puts the English brief, a blank line and the Hindi brief on "
        "the clipboard, and says so.",
        {"brief.hi": "the shipped Hindi fixture", "action": "click #copy-brief"},
        {"clipboard": "brief.en + '\\n\\n' + brief.hi"},
        ["one clipboard write", "the text is both briefs in that order",
         "the status line confirms it"],
        "high", copy_both))

    def copy_disabled_before_a_run():
        body = json.loads(json.dumps(baseline))
        body["v"] = 2
        session = rig.page(Wire(body)).open()
        try:
            state = session.render_state()
            outcome = judge(session, require_render=False)
            outcome["checks"] += [
                check("the copy button is disabled with no run", state["save_disabled"] is not None
                      and session.page.evaluate(
                          "() => document.getElementById('copy-brief').disabled"),
                      None),
                check("the print button is disabled with no run",
                      session.page.evaluate(
                          "() => document.getElementById('print-sheet-button').disabled"),
                      None),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "lang/copy_is_disabled_without_a_run",
        "With no result on the page, Copy English + Hindi and Print installer sheet are "
        "both disabled, so neither can copy or print an empty sheet.",
        {"wire": "a refused result (v=2)"},
        {"copy_disabled": True, "print_disabled": True},
        ["both buttons are disabled"],
        "medium", copy_disabled_before_a_run))

    # ------------------------------------------------------------------ #
    # headings, labels, contrast
    # ------------------------------------------------------------------ #

    def heading_order():
        session = rig.page().open()
        try:
            headings = session.page.evaluate(checks.HEADINGS_JS)
            levels = [item["level"] for item in headings]
            skipped = [(levels[index], levels[index + 1]) for index in range(len(levels) - 1)
                       if levels[index + 1] - levels[index] > 1]
            ones = [item for item in headings if item["level"] == 1]
            outcome = judge(session)
            outcome["actual"].update({"headings": headings, "skipped": skipped})
            outcome["checks"] += [
                check("there is exactly one h1", len(ones) == 1, len(ones)),
                check("the heading levels never skip a step", not skipped, skipped),
                check("every heading has text", all(item["text"] for item in headings),
                      [item for item in headings if not item["text"]]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "a11y/heading_order",
        "The page has one h1 and its headings step down without skipping a level.",
        {"action": "read every h1..h6 in document order"},
        {"h1_count": 1, "skipped": 0},
        ["one h1", "no skipped level", "every heading has text"],
        "high", heading_order))

    def chart_label():
        session = rig.page().open()
        try:
            facts = session.page.evaluate(checks.CHART_LABEL_JS)
            outcome = judge(session)
            outcome["actual"]["chart"] = facts
            outcome["checks"] += [
                check("the chart is exposed as an image", facts["role"] == "img", facts["role"]),
                check("the chart points at a title and a description",
                      facts["labelledby"] == "chart-title chart-desc", facts["labelledby"]),
                check("the chart has a title", bool(facts["title"]), facts["title"]),
                check("the description is a real sentence about this run, not a placeholder",
                      len(facts["desc"] or "") > 80 and "kWh" in (facts["desc"] or "")
                      and "No run loaded" not in (facts["desc"] or ""), facts["desc"]),
                check("the chart drew its series", facts["series_children"] >= 3,
                      facts["series_children"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "a11y/chart_has_a_name_and_a_description",
        "The chart is an image with a title and a description that describes this run's "
        "own numbers.",
        {"action": "read role, aria-labelledby, #chart-title and #chart-desc"},
        {"role": "img", "labelledby": "chart-title chart-desc", "desc": ">80 chars with kWh"},
        ["role img", "labelled by title and desc", "the description is data, not a placeholder"],
        "high", chart_label))

    def controls_named():
        session = rig.page().open()
        try:
            rows = session.page.evaluate(checks.UNNAMED_CONTROLS_JS)
            unnamed = [row for row in rows if not row["labelled"]]
            outcome = judge(session)
            outcome["actual"].update({"controls": len(rows), "unnamed": unnamed[:6]})
            outcome["checks"] += [
                check("every visible control has an accessible name", not unnamed, unnamed),
                check("the icon-only file buttons take their name from their label",
                      all(row["labelled"] for row in rows
                          if row["element"].startswith("input#csv-file")
                          or row["element"].startswith("input#import-file")),
                      [row for row in rows if row["element"].startswith("input#")][:4]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "a11y/every_control_has_a_name",
        "Every visible button, link, input, select, textarea and summary has an "
        "accessible name from text, a label, aria-label or title.",
        {"action": "walk every control and resolve its accessible name"},
        {"unnamed": 0},
        ["no control is unnamed"],
        "critical", controls_named))

    def contrast():
        session = rig.page().open()
        try:
            rows = session.page.evaluate(checks.CONTRAST_JS)
            measurable = [row for row in rows if not row["gradient"]]
            unmeasurable = [row for row in rows if row["gradient"]]
            failures = [row for row in measurable if not row["ok"]]
            worst = sorted(measurable, key=lambda row: row["ratio"])[:5]
            outcome = judge(session)
            outcome["actual"].update({"measured": len(measurable),
                                      "unmeasurable_gradients": len(unmeasurable),
                                      "failures": failures[:8],
                                      "worst": worst})
            outcome["checks"] += [
                check("every text element with a flat background meets WCAG AA",
                      not failures,
                      [(row["element"], row["ratio"], row["required"]) for row in failures]),
            ]
            for row in failures:
                outcome["flaws"].append(
                    flaw("%s: %.2f:1 against %s, needs %.1f:1"
                         % (row["element"], row["ratio"], row["background"],
                            row["required"]), True))
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "a11y/contrast_on_every_text_element",
        "Every element that carries text and sits on a flat background meets WCAG AA "
        "(4.5:1, or 3:1 for large text).",
        {"action": "compute contrast for every element with its own text"},
        {"failures": 0},
        ["no element is below its required ratio"],
        "critical", contrast))

    # ------------------------------------------------------------------ #
    # keyboard
    # ------------------------------------------------------------------ #

    def keyboard_path():
        session = rig.page().open()
        try:
            tabbable = session.page.evaluate(checks.TABBABLE_JS)
            usable = [row for row in tabbable
                      if not row["hidden"] and not row["disabled"]
                      and not row["in_closed_details"]
                      and (row["tabindex"] is None or row["tabindex"] >= 0)]
            stops = []
            for _ in range(70):
                session.page.keyboard.press("Tab")
                focus = session.page.evaluate(checks.FOCUS_JS)
                if focus is None or focus["is_body"]:
                    break
                stops.append(focus)
                if len(stops) > len(usable) + 2:
                    break
            order = [row["order"] for row in usable]
            observed = [stop["element"] for stop in stops]
            # The document index is stamped on each control before the walk, so the
            # order check does not depend on two controls being describable apart.
            visited = [int(stop["order"]) for stop in stops if stop.get("order") is not None]
            monotonic = all(visited[index] < visited[index + 1]
                            for index in range(len(visited) - 1))
            unknown = [stop["element"] for stop in stops if stop.get("order") is None]
            invisible = [stop for stop in stops if not stop["visible"]]
            outcome = judge(session)
            outcome["actual"].update({"tabbable": len(usable), "stops": len(stops),
                                      "order": observed, "unknown": unknown,
                                      "invisible_focus": invisible[:3]})
            outcome["checks"] += [
                check("every focusable control is reachable by Tab",
                      set(order) - set(visited) == set(),
                      sorted(set(order) - set(visited))[:6]),
                check("focus follows the document order", monotonic, observed),
                check("focus is visible at every stop", not invisible,
                      [stop["element"] for stop in invisible][:5]),
                check("the skip link is the first stop",
                      observed[:1] == ["a.skip-link"], observed[:2]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "a11y/keyboard_focus_order",
        "Tabbing from the top reaches every focusable control in document order, with "
        "a visible focus ring at every stop, starting at the skip link.",
        {"action": "press Tab up to 70 times and read document.activeElement"},
        {"unreachable": 0, "out_of_order": 0, "invisible_focus": 0},
        ["every control is reachable", "the order is the document order",
         "focus is always visible", "the skip link comes first"],
        "critical", keyboard_path))

    def skip_link():
        session = rig.page().open()
        try:
            session.page.keyboard.press("Tab")
            first = session.page.evaluate(checks.FOCUS_JS)
            session.page.keyboard.press("Enter")
            session.page.wait_for_timeout(150)
            after = session.page.evaluate(
                "() => ({hash: location.hash,"
                " target: (document.activeElement || {}).id || '',"
                " scroll: window.scrollY})")
            outcome = judge(session)
            outcome["actual"].update({"first_stop": first, "after_enter": after})
            outcome["checks"] += [
                check("the first Tab lands on the skip link",
                      (first or {}).get("element") == "a.skip-link", first),
                check("Enter on the skip link moves the page to the first panel",
                      after["hash"] == "#start" or after["target"] == "start"
                      or after["scroll"] > 0, after),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "a11y/skip_link_works",
        "The first Tab stop is the skip link and Enter on it moves the page to the "
        "Start panel.",
        {"action": "Tab, then Enter"},
        {"first_stop": "a.skip-link", "after": "#start"},
        ["the skip link is first", "Enter lands on the Start panel"],
        "high", skip_link))

    def keyboard_run():
        session = rig.page().open()
        try:
            session.page.evaluate(
                "() => document.querySelector('button[data-preset=\"delhi-dust\"]').focus()")
            session.clear()
            pressed = session.page.evaluate("() => document.activeElement.dataset.preset")
            with session.page.expect_response("**/v1/runs", timeout=15000) as seen:
                session.page.keyboard.press("Enter")
            status = seen.value.status
            session.page.wait_for_timeout(200)
            outcome = judge(session)
            state = session.render_state()
            outcome["actual"].update({"focused_preset": pressed, "response": status,
                                      "status_line": state["run_status"]})
            outcome["checks"] += [
                check("the preset chip was focused", pressed == "delhi-dust", pressed),
                check("Enter on the chip started a run", status == 200, status),
                check("the run is reported on the page",
                      "Ran preset delhi-dust" in (state["run_status"] or ""),
                      state["run_status"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "a11y/keyboard_starts_a_run",
        "A run can be started with the keyboard alone: focus a preset chip, press "
        "Enter, and the page reports the run.",
        {"action": "focus button[data-preset=delhi-dust], press Enter"},
        {"response": 200, "status_line": "Ran preset delhi-dust"},
        ["the chip takes focus", "Enter starts the run", "the run is reported"],
        "high", keyboard_run))

    return out


def run(ctx, rec):
    from qa.suites.s05.browser import Rig
    from qa.suites.s05.wire_mutations import baseline_body

    rig = None
    baseline = None
    skip = ""
    try:
        baseline, source = baseline_body(ctx)
        rig = Rig.get(ctx)
        rig.baseline = baseline
        rig.start()
        ctx.closers.append(rig.stop)
        print("        baseline " + source, flush=True)
    except Exception as error:
        skip = "the browser rig could not start: " + str(error)[:800]
        print("        " + skip, flush=True)
        rig = None

    try:
        built = specs(ctx, rig, baseline)
    except Exception:
        import traceback
        detail = traceback.format_exc(limit=4)
        print("        specs failed: " + detail.splitlines()[-1], flush=True)
        built = [Spec("suite/s13_specs", "Suite 13 builds its probe list.", {"suite": "s13"},
                      {"probes": "declared"}, ["the suite declares its probes"],
                      "critical",
                      lambda detail=detail: (_ for _ in ()).throw(RuntimeError(detail)))]

    started = time.monotonic()
    for spec in built:
        declare(rec, spec, skip)
    print("        %d probes in %.1fs" % (len(built), time.monotonic() - started), flush=True)
