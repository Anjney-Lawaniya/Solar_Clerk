"""Suite 5, part D: the print stylesheet, judged as a rendered PDF.

A print stylesheet is the one part of the page nobody sees while they build it, so it
is judged the way a reader meets it: the PDF Chromium produces from the page, plus the
measurements of the print root in print media. The four things that matter are on the
sheet that leaves the house: one page, nothing clipped, both languages, and no note
that says the numbers were demo values.
"""

from __future__ import annotations

from .browser import Spec, check, flaw, judge

CSV_ROWS = "date,energy_kwh\n2024-01-11,10.5\n2024-01-12,11.6\n2024-01-13,8.9\n"


def specs(ctx, rig, baseline):
    out = []

    def pdf_of(session, name):
        target = session.rig.ctx.run_dir / "s05" / name
        return session.pdf(target)

    def one_page():
        session = rig.page().open()
        try:
            facts = session.print_layout()
            pdf = pdf_of(session, "installer-sheet.pdf")
            outcome = judge(session)
            outcome["actual"].update({"pdf": pdf, "print": _short(facts)})
            outcome["checks"] += [
                check("the printed sheet is exactly one page", pdf["pages"] == 1, pdf["pages"]),
                check("the print root is displayed in print media",
                      facts.get("display") != "none", facts.get("display")),
                check("the sheet carries the values, not the placeholder",
                      "n/a" not in (facts.get("text") or ""), (facts.get("text") or "")[:120]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "print/pdf_is_one_page",
        "Printing the sheet produces one A4 page, displayed from the print root, with "
        "the run's values on it.",
        {"action": "page.pdf(format=A4, print_background)"},
        {"pages": 1, "placeholder_values": 0},
        ["the PDF has one page", "the print root is displayed",
         "no placeholder value is printed"],
        "critical", one_page))

    def nothing_clipped():
        session = rig.page().open()
        try:
            facts = session.print_layout()
            pdf = pdf_of(session, "installer-sheet-clip.pdf")
            outcome = judge(session)
            outcome["actual"].update({"print": _short(facts), "pages": pdf["pages"]})
            outcome["checks"] += [
                check("no child box runs past the right edge",
                      facts["overflow_right"] == 0, facts["overflow_right"]),
                check("no child box runs past the bottom edge",
                      facts["overflow_bottom"] == 0, facts["overflow_bottom"]),
                check("no text is wider than its box", facts["tight_text"] == 0,
                      facts["tight_text"]),
                check("no scrolling container hides content", facts["clipped_boxes"] == 0,
                      facts["clipped_boxes"]),
                check("the root does not scroll, so nothing spilled to a second page",
                      facts["scroll_height"] <= facts["client_height"] + 1,
                      [facts["scroll_height"], facts["client_height"]]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "print/nothing_clipped",
        "In print media no element overflows the sheet horizontally or vertically, no "
        "text is wider than its box, and the root does not scroll.",
        {"action": "emulate print media, measure #print-sheet and its descendants"},
        {"overflow_right": 0, "overflow_bottom": 0, "tight_text": 0, "clipped_boxes": 0},
        ["no horizontal overflow", "no vertical overflow", "no clipped text",
         "the root fits its own box"],
        "critical", nothing_clipped))

    def hindi_on_the_sheet():
        session = rig.page().open()
        try:
            facts = session.print_layout()
            outcome = judge(session)
            hindi = facts.get("hindi") or []
            outcome["actual"]["hindi"] = hindi
            outcome["checks"] += [
                check("the sheet carries a Hindi line", len(hindi) >= 1, hindi),
                check("the Hindi line is the wire brief, not a placeholder",
                      any("\u0900" <= character <= "\u097f"
                          for line in hindi for character in line), hindi),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "print/hindi_is_on_the_sheet",
        "The printed sheet carries the Hindi brief in Devanagari, not only the English "
        "one and not a placeholder.",
        {"action": "read [lang=hi] inside #print-sheet in print media"},
        {"hindi_lines": ">=1", "devanagari": True},
        ["at least one Hindi line is on the sheet", "it contains Devanagari characters"],
        "high", hindi_on_the_sheet))

    def no_demo_label():
        session = rig.page().open()
        try:
            session.page.fill("#csv-paste", CSV_ROWS)
            session.page.click("#csv-apply")
            session.page.wait_for_timeout(700)
            facts = session.print_layout()
            state = session.render_state()
            outcome = judge(session)
            text = facts.get("text") or ""
            outcome["actual"].update({
                "demo_note_on_screen": state["demo_inputs"],
                "demo_note_visible": state["demo_inputs_visible"],
                "sheet_text": text[:400],
            })
            outcome["checks"] += [
                check("the readings-only run really is the declared-demo path, so the "
                      "screen carries the demo note",
                      state["demo_inputs_visible"]
                      and "demo values" in (state["demo_inputs"] or ""),
                      state["demo_inputs_visible"]),
                check("the printed sheet carries no demo label",
                      "demo" not in text.lower(), [line for line in text.splitlines()
                                                   if "demo" in line.lower()][:3]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "print/no_demo_label_on_the_sheet",
        "A readings-only run puts the declared-demo note on screen inside Data info, "
        "and the printed sheet carries no demo label at all.",
        {"action": "paste a CSV, apply it, then read the print root",
         "csv": CSV_ROWS.strip().splitlines()},
        {"demo_note_on_screen": True, "demo_on_sheet": False},
        ["the screen shows the declared-demo note",
         "the word demo does not appear on the sheet",
         "no console error, no undefined, no NaN"],
        "high", no_demo_label))

    def clone_has_no_ids():
        session = rig.page().open()
        try:
            facts = session.print_layout()
            outcome = judge(session)
            outcome["checks"] += [
                check("the cloned sheet carries no element id, so no id is duplicated",
                      facts["ids_left"] == 0, facts["ids_left"]),
                check("the clone is one article", facts["children"] == 1, facts["children"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "print/clone_has_no_duplicate_ids",
        "The print root holds one clone of the sheet with every id stripped, so the "
        "document never carries two elements with the same id.",
        {"action": "count [id] inside #print-sheet"},
        {"ids_left": 0, "children": 1},
        ["no id survives in the clone", "the clone is a single element"],
        "medium", clone_has_no_ids))

    def title_names_the_file():
        session = rig.page().open()
        try:
            before = session.page.title()
            # window.print is replaced so the title can be read at the moment of the
            # call: a headless browser fires afterprint at once and the page restores
            # the old title, which would hide the filename this probe is about.
            session.page.evaluate(
                "() => { window.__printed = []; window.print = () => {"
                " window.__printed.push(document.title); }; }")
            session.page.click("#print-sheet-button")
            session.page.wait_for_timeout(120)
            during = session.page.evaluate("() => (window.__printed || [])[0] || ''")
            outcome = judge(session)
            outcome["actual"].update({"title_before": before, "title_during": during})
            outcome["checks"] += [
                check("the print title names the run and its date",
                      during == "Solar-Clerk_installer-sheet_2024-01-14_run-a1d8d893", during),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "print/title_names_the_file",
        "Pressing Print installer sheet renames the document to the run's date and "
        "short run id, which is the filename the browser offers.",
        {"action": "click #print-sheet-button, read document.title"},
        {"title": "Solar-Clerk_installer-sheet_2024-01-14_run-a1d8d893"},
        ["the title is the sheet's filename for this run"],
        "medium", title_names_the_file))

    return out


def _short(facts):
    return {key: facts.get(key) for key in
            ("display", "height", "width", "scroll_height", "client_height",
             "overflow_right", "overflow_bottom", "clipped_boxes", "tight_text",
             "text_len", "children", "ids_left")}
