"""Suite 7, part C: what the page does with a string it did not write.

The API refuses a hostile string before it becomes data. The page is the second half
of the same question: if a hostile string did reach it, would it be rendered as text or
as markup? A browser would answer that directly (suite 5). What can be answered here
is whether the shipped page has any HTML sink at all, and which function each string
that reaches the screen goes through.

These are source assertions and the claims say so. They are worth having because the
sink, once added, is invisible until somebody finds it with a payload.
"""

from __future__ import annotations

from pathlib import Path

from .common import check

SINKS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
         "new Function(", "dangerouslySetInnerHTML", "createContextualFragment")
SOURCES = ("main.ts", "view_actions.ts", "view_input_why.ts", "contracts.ts")


def _sources(ctx):
    root = Path(ctx.repo) / "web" / "src"
    return {name: (root / name).read_text(encoding="utf-8")
            for name in SOURCES if (root / name).is_file()}


def run(ctx, rec):
    files = _sources(ctx)

    def no_sink():
        hits = []
        for name, text in files.items():
            for number, line in enumerate(text.splitlines(), start=1):
                for sink in SINKS:
                    if sink in line:
                        hits.append({"file": name, "line": number, "sink": sink})
        return {"actual": {"files": sorted(files), "hits": hits}, "checks": [
            check("every page source file is present", len(files) == len(SOURCES),
                  sorted(files)),
            check("no HTML sink exists in the page source", hits == [], hits),
        ]}
    rec.probe("dom/no_html_sink", claim="The page has no innerHTML, insertAdjacentHTML, "
              "document.write, eval or Function sink, so a hostile string has no path "
              "into markup.", request={"scan": ["web/src/" + name for name in SOURCES],
                                       "sinks": list(SINKS)},
              expected={"hits": []}, pass_condition=["no sink is present"],
              severity="critical", run=no_sink)

    def place_name():
        main = files.get("main.ts", "")
        window = ""
        start = main.find("function renderSiteProfile")
        if start >= 0:
            window = main[start:start + 900]
        return {"actual": {"window": window[:300]}, "checks": [
            check("the resolved place name is written with textContent",
                  "textContent =" in window and "${place}" in window,
                  "textContent" in window),
            check("the same function never assigns markup",
                  "innerHTML" not in window, "innerHTML" in window),
            check("the location status line is written with textContent",
                  "locationStatus.textContent = message" in main,
                  "locationStatus.textContent" in main),
        ]}
    rec.probe("dom/place_name_is_text", claim="The place name from the geocoder reaches "
              "the page through textContent, so a name containing markup would be shown "
              "as characters.",
              request={"scan": "web/src/main.ts", "functions": ["renderSiteProfile",
                                                                "setLocationStatus"]},
              expected={"textContent": True}, pass_condition=["no markup path for the "
                                                              "place name"],
              severity="critical", run=place_name)

    def installer_sheet():
        actions = files.get("view_actions.ts", "")
        start = actions.find("const renderSheet")
        window = actions[start:start + 2200] if start >= 0 else ""
        fields = ("sheetHeadlineEn", "sheetHeadlineHi", "sheetTarget", "sheetGap",
                  "sheetAction")
        missing = [field for field in fields if ("text(" + field) not in window]
        return {"actual": {"missing": missing, "window_len": len(window)}, "checks": [
            check("every installer sheet field is written through the text helper",
                  missing == [], missing),
            check("the text helper assigns textContent",
                  "node.textContent = value" in actions,
                  "node.textContent = value" in actions),
        ]}
    rec.probe("dom/installer_sheet_is_text", claim="Every field on the printed installer "
              "sheet is written through the text helper, so a hostile value in the "
              "ledger cannot become markup on the sheet.",
              request={"scan": "web/src/view_actions.ts", "function": "renderSheet"},
              expected={"missing": []},
              pass_condition=["all five sheet fields use the text helper"],
              severity="critical", run=installer_sheet)

    def receipt_rows():
        actions = files.get("view_actions.ts", "")
        start = actions.find("renderEvidence(items: EvidenceItem[]): void {")
        window = actions[start:start + 1800] if start >= 0 else ""
        cells = [line.strip() for line in window.splitlines()
                 if ".textContent =" in line]
        return {"actual": {"cells": cells[:8], "count": len(cells)}, "checks": [
            check("every receipt cell is assigned with textContent", len(cells) >= 4,
                  len(cells)),
            check("no receipt cell is assigned as markup",
                  "innerHTML" not in window, "innerHTML" in window),
            check("the receipt table is emptied before it is rebuilt",
                  "replaceChildren()" in window, "replaceChildren()" in window),
        ]}
    rec.probe("dom/receipt_rows_are_text", claim="Every cell of the saved receipt table "
              "is written with textContent, so a stored string is displayed and never "
              "parsed.",
              request={"scan": "web/src/view_actions.ts", "function": "renderEvidence"},
              expected={"textContent cells": ">= 4"},
              pass_condition=["all cells are text", "the table is rebuilt cleanly"],
              severity="critical", run=receipt_rows)

    def no_url_from_server():
        problems, assignments = [], []
        for name, text in files.items():
            for number, line in enumerate(text.splitlines(), start=1):
                stripped = line.strip()
                if ".href =" in stripped:
                    problems.append({"file": name, "line": number, "why": "href assigned"})
                if ".src =" in stripped:
                    assignments.append({"file": name, "line": number,
                                        "rhs": stripped.split(".src =", 1)[1].strip()})
        for entry in assignments:
            rhs = entry["rhs"]
            if not any(token in rhs for token in ("previewUrl", "recordedImageUrl",
                                                  "url")):
                problems.append({"file": entry["file"], "line": entry["line"],
                                 "why": "src from a non local value"})
        return {"actual": {"src_assignments": assignments, "problems": problems},
                "checks": [
                    check("no href is assigned from any value", 
                          all("href assigned" not in problem["why"]
                              for problem in problems), problems),
                    check("every src assignment uses a local preview or asset url",
                          all("non local" not in problem["why"] for problem in problems),
                          problems),
                ]}
    rec.probe("dom/no_url_from_server", claim="No link target is built from a server "
              "value, and every image source is a local preview or a shipped asset, so a "
              "javascript: or remote URL cannot arrive through the ledger.",
              request={"scan": ["web/src/" + name for name in SOURCES]},
              expected={"problems": []},
              pass_condition=["no href assignment", "no remote src"],
              severity="high", run=no_url_from_server)
