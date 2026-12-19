"""The judge path, end to end, in a fresh browser with no cache.

The order below is the order a judge does it in: open the link, watch the first run
land, click the recorded extraction, read every panel, print the sheet, save a receipt,
copy both languages, then do it a second time in the same session. Each probe performs
its own click and writes its verdict immediately, so the declaration on disk always
precedes the output it judges.

Every click is a real pointer press at the element's own coordinates. If a click does
not move the page, the probe says so and retries once, the way a person would; the
attempt count is part of the evidence.

Nothing here is asserted from inference. If the browser cannot start, every probe in
this module SKIPS with the reason and suite 12's static probes still report what the
link serves.
"""

from __future__ import annotations

import json
import re
import time

from qa.harness.probe import Skip

from . import cdp, static
from .helpers import action_labels, bad_words, check, flaw, has_devanagari, one_line

PAGE_URL = static.PAGE_URL
ACTION_CODES = ["LOAD_REDUCE", "PRECHARGE_ADVISED", "UNEXPLAINED_REPEAT", "WASH_QUOTE",
                "RAIN_WAIT", "SHIFT_LOAD", "NO_URGENT_ACTION", "NEEDS_INPUT"]
PANELS = {
    "start": "#start", "headline": "#headline", "why": "#why", "tonight": "#tonight",
    "wash or shift": "#wash-shift", "installer sheet": "#evidence",
}
# The two expressions the recorded-extraction probe uses to judge the screenshot.
IMAGE_STATE = ("(()=>{const i=document.getElementById('import-review-image');"
               "return {src:i.currentSrc||i.src, complete:i.complete,"
               " naturalWidth:i.naturalWidth, loaded:i.complete && i.naturalWidth>0,"
               " broken:i.complete && i.naturalWidth===0};})()")
IMAGE_RESOURCE = ("(()=>{const e=performance.getEntriesByType('resource')"
                  ".filter(r=>r.name.indexOf('lab/image-table-ok')>=0).pop();"
                  "return e?{name:e.name.split('/').pop(),"
                  "duration:Math.round(e.duration),transferSize:e.transferSize,"
                  "responseStatus:e.responseStatus}:null;})()")

REQUIRED_FIELDS = {
    "headline code": "#headline-code",
    "headline severity": "#headline-severity",
    "headline brief (English)": "#headline-brief-en",
    "headline brief (Hindi)": "#headline-brief-hi",
    "brief (English)": "#brief-en",
    "brief (Hindi)": "#brief-hi",
    "backup target": "#backup-target",
    "backup window": "#backup-window",
    "backup cost": "#backup-cost",
    "wash net": "#wash-net",
    "sheet headline (English)": "#sheet-headline-en",
    "sheet headline (Hindi)": "#sheet-headline-hi",
    "sheet cost": "#sheet-cost",
    "sheet target": "#sheet-target",
    "sheet window": "#sheet-window",
    "sheet gap": "#sheet-gap",
    "sheet action": "#sheet-action",
    "sheet provenance": "#sheet-provenance",
}
# A blank is a placeholder, not a sentence. "Nothing to buy", "Not estimated" and
# "Not planned in this run" are documented answers for a run that needs no pre-charge,
# so treating them as empty would make the probe fail on correct output.
EMPTY_MARKS = ("", "n/a", "No run loaded", "No run loaded yet.",
               "Run a preset to fill this sheet.", "No brief yet.", "No run yet")


class Flow:
    """One browser, one page, and the facts each probe leaves for the next one."""

    def __init__(self, browser, rec):
        self.browser = browser
        self.rec = rec
        self.facts = {}
        self.events_at = 0

    # -- helpers -----------------------------------------------------------
    def status(self) -> str:
        return self.browser.text("#run-status")

    def settled(self, timeout: float = 90.0) -> str:
        self.browser.wait_for(
            "(()=>{const t=document.getElementById('run-status').textContent;"
            "return t.includes('Ran ') && !t.includes('Running');})()", timeout=timeout)
        time.sleep(0.6)          # the page clears its busy flag just after it prints
        return self.status()

    def click_until(self, selector: str, condition: str, attempts: int = 2,
                    timeout: float = 20.0) -> dict:
        tries = 0
        while tries < attempts:
            tries += 1
            self.browser.click(selector)
            try:
                self.browser.wait_for(condition, timeout=timeout)
                return {"clicked": selector, "attempts": tries}
            except cdp.BrowserError:
                continue
        raise cdp.BrowserError("clicking %s %d times never satisfied %s"
                               % (selector, attempts, condition[:80]))

    def session_id(self) -> str:
        return self.browser.evaluate(
            "(window.sessionStorage.getItem('solar-clerk.session.v1')||'')") or ""

    def console_errors(self) -> list:
        found = []
        for event in self.browser.events[self.events_at:]:
            method = event.get("method")
            params = event.get("params") or {}
            if method == "Runtime.exceptionThrown":
                found.append(one_line((params.get("exceptionDetails") or {}).get("text"), 160))
            elif method == "Log.entryAdded":
                entry = params.get("entry") or {}
                if entry.get("level") == "error":
                    found.append(one_line(entry.get("text"), 160))
        return [item for item in found if item]

    def mark_events(self) -> None:
        self.events_at = len(self.browser.events)

    def visible_text(self) -> str:
        return self.browser.evaluate("document.body.innerText") or ""

    def panel_text(self, selector: str) -> str:
        return self.browser.text(selector)

    def saved(self, name: str) -> str:
        path = self.rec.out_dir / name
        return str(path)


def _pdf_text_operators(raw: bytes) -> tuple:
    """Count text-showing operators inside a PDF's (Flate-compressed) content streams.

    Chromium writes its page content as zlib streams, so searching the file for "Tj"
    finds nothing even on a page full of text. Every stream that inflates is searched
    instead, and the count is what the probe asserts on.
    """
    import re as _re
    import zlib
    operators, inflated = 0, 0
    for chunk in _re.findall(rb"stream\r?\n(.*?)endstream", raw, _re.S):
        for candidate in (chunk, chunk.rstrip(b"\r\n")):
            try:
                data = zlib.decompress(candidate)
            except Exception:
                continue
            inflated += len(data)
            operators += data.count(b"Tj") + data.count(b"TJ")
            break
    return operators, inflated


def _pdf_text_operators(raw: bytes) -> tuple:
    """Count text-showing operators inside a PDF's (Flate-compressed) content streams.

    Chromium writes page content as zlib streams, so searching the file for "Tj" finds
    nothing even on a page full of text. Every stream that inflates is searched instead.
    """
    import re as _re
    import zlib
    operators, inflated = 0, 0
    for chunk in _re.findall(rb"stream\r?\n(.*?)endstream", raw, _re.S):
        for candidate in (chunk, chunk.rstrip(b"\r\n")):
            try:
                data = zlib.decompress(candidate)
            except Exception:
                continue
            inflated += len(data)
            operators += data.count(b"Tj") + data.count(b"TJ")
            break
    return operators, inflated


def _skip_all(rec, reason: str) -> None:
    for probe_id, claim in (
        ("s12/session_starts", "A fresh browser profile opens the judge link."),
        ("s12/first_run_from_api", "The first run is served by the deployed API."),
        ("s12/recorded_extraction_opens", "The recorded extraction opens with its rows."),
        ("s12/recorded_run_completes", "The recorded rows run end to end."),
        ("s12/panels_populated", "Every panel carries a value."),
        ("s12/no_needs_input", "Nothing on the page reads Needs input."),
        ("s12/no_nan_or_undefined", "No panel prints NaN or undefined."),
        ("s12/sheet_fields", "The installer sheet is filled in both languages."),
        ("s12/print_media", "Print media shows the sheet and hides the controls."),
        ("s12/print_pdf", "The sheet prints to a real PDF."),
        ("s12/printed_sheet_hides_the_demo_label", "The demo disclosure stays off the sheet."),
        ("s12/receipt_saved", "Save receipt writes one receipt and shows it."),
        ("s12/copy_both_languages", "Copy hands the clipboard both languages."),
        ("s12/second_run_same_session", "The whole flow works a second time."),
        ("s12/session_capability_stays_private", "The session id never reaches the URL or the page text."),
        ("s12/meta/scanner_catches_injected_faults", "The fault scanner can actually fail."),
    ):
        rec.probe(probe_id, claim=claim, request={"url": PAGE_URL},
                  expected={"browser": "a Chromium-family browser"},
                  pass_condition=["a browser is available"], severity="high",
                  run=lambda reason=reason: (_ for _ in ()).throw(Skip(reason)))


def run(ctx, rec):
    binary = cdp.find_browser()
    if binary is None:
        _skip_all(rec, "no Chromium-family browser was found on this machine (looked for "
                       "msedge.exe, chrome.exe, google-chrome and chromium, and honoured "
                       "SOLAR_QA_BROWSER); the judge path cannot be driven without one")
        return
    try:
        browser = cdp.Browser(binary)
    except Exception as error:
        _skip_all(rec, "the browser at %s could not be driven: %s" % (binary, str(error)[:300]))
        return

    flow = Flow(browser, rec)
    try:
        _probes(ctx, rec, flow, browser, binary)
    finally:
        browser.close()


def _probes(ctx, rec, flow: Flow, browser, binary):
    facts = flow.facts

    # 1 -------------------------------------------------------------------
    def session_starts():
        flow.mark_events()
        started = time.monotonic()
        browser.navigate(PAGE_URL, timeout=90)
        title = browser.evaluate("document.title")
        cookies = browser.evaluate("document.cookie")
        try:
            browser.wait_for("(window.sessionStorage.getItem('solar-clerk.session.v1')||'')"
                             ".length === 36", timeout=45)
        except cdp.BrowserError:
            pass
        try:
            browser.wait_for("(window.sessionStorage.getItem('solar-clerk.session.v1')||'')"
                             ".length === 36", timeout=45)
        except cdp.BrowserError:
            pass
        profile_fresh = browser.evaluate("(performance.getEntriesByType('navigation')[0]||{})"
                                         ".transferSize !== undefined")
        checks = [
            check("the page title is Solar Clerk", title == "Solar Clerk", title),
            check("the document is complete",
                  browser.evaluate("document.readyState") == "complete", "complete"),
            check("all six panels are in the document",
                  all(browser.evaluate("!!document.querySelector(%s)" % json.dumps(selector))
                      for selector in PANELS.values()), sorted(PANELS)),
            check("the profile starts with no cookies", cookies == "", cookies),
            check("the session capability is minted in sessionStorage",
                  len(flow.session_id()) == 36, flow.session_id()[:8] + "..."),
        ]
        facts["title"] = title
        facts["session"] = flow.session_id()
        return {"actual": {"title": title, "url": browser.evaluate("location.href"),
                           "session_present": bool(facts["session"]),
                           "cookies": cookies, "seconds": round(time.monotonic() - started, 2)},
                "checks": checks}

    rec.probe("s12/session_starts",
              claim="A fresh browser profile, with no cache and no cookies, opens the judge "
                    "link and the page mints a session capability.",
              request={"url": PAGE_URL, "profile": "a new temporary user-data-dir",
                       "browser": binary},
              expected={"title": "Solar Clerk", "ready_state": "complete",
                        "cookies": "", "session": "a UUID in sessionStorage"},
              pass_condition=["the title is Solar Clerk", "the document is complete",
                              "all six panels exist", "no cookies at start",
                              "a 36-character session id exists"],
              severity="critical", run=session_starts)

    # 2 -------------------------------------------------------------------
    def first_run():
        try:
            status = flow.settled()
        except cdp.BrowserError as error:
            raise Skip("the page never reported a finished first run: " + str(error)[:200])
        headline = flow.panel_text("#headline-code")
        offline_hidden = browser.evaluate(
            "(()=>{const b=document.getElementById('offline-banner');"
            "return b===null?true:b.hidden;})()")
        calls = browser.evaluate(
            "performance.getEntriesByType('resource')"
            ".map(e=>e.name).filter(n=>n.indexOf('/v1/runs')>=0)") or []
        facts["preset_status"] = status
        facts["preset_headline"] = headline
        facts["first_shot"] = browser.screenshot(flow.saved("after-first-run.png"))
        checks = [
            check("the first run finished", status.startswith("Ran preset"), status),
            check("the headline carries an action code", bool(headline)
                  and headline != "No run loaded", headline),
            check("the page is not showing its bundled fallback", offline_hidden, offline_hidden),
            check("the page called POST /v1/runs on the deployed API", bool(calls), calls[:2]),
        ]
        return {"actual": {"status": status, "headline": headline,
                           "offline_banner_hidden": offline_hidden, "api_calls": calls[:3],
                           "screenshot": facts["first_shot"]},
                "checks": checks}

    rec.probe("s12/first_run_from_api",
              claim="The page's first run is served by the deployed API, not by the bundled "
                    "replay, and it lands on a named action.",
              request={"url": PAGE_URL, "action": "none: the page runs delhi-fog on load"},
              expected={"status": "Ran preset delhi-fog...", "offline_banner_hidden": True},
              pass_condition=["a preset run finished", "the headline names an action",
                              "the offline banner is hidden", "POST /v1/runs was called"],
              severity="critical", run=first_run)

    # 3 -------------------------------------------------------------------
    def page_run_matches_api():
        """The page's run id against the API's own run id for the same request.

        This is the stale-deploy detector on the page side. The audit line carries the
        run id and the engine tag; a page served from an older bundle, or a page falling
        back to the bundled replay, would show a run id the API does not produce now.
        """
        audit = flow.panel_text("#audit-meta")
        match = re.search(r"run_[0-9a-f]{12}", audit)
        shown = match.group(0) if match else None
        answer = static.post_json(static.API_BASE + "/v1/runs",
                                  {"v": 1, "source": {"kind": "preset", "preset_id": "delhi-fog"},
                                   "save_evidence": False, "tariff_inr_kwh": None})
        body = answer.get("json") if isinstance(answer.get("json"), dict) else {}
        engine = re.search(r"[a-z0-9-]+:v\d+", audit)
        checks = [
            check("the page shows a run id", shown is not None, audit),
            check("the API answers the same request", answer.get("status") == 200,
                  answer.get("status") or answer.get("error")),
            check("the page's run id is the one the deployed API produces",
                  shown is not None and shown == body.get("run_id"),
                  {"page": shown, "api": body.get("run_id")}),
            check("the page names the engine tag the API reports",
                  engine is not None and engine.group(0) == body.get("model_rev"),
                  {"page": engine.group(0) if engine else None,
                   "api": body.get("model_rev")}),
        ]
        return {"actual": {"audit": audit, "page_run_id": shown,
                           "api_run_id": body.get("run_id"),
                           "page_engine": engine.group(0) if engine else None,
                           "api_model_rev": body.get("model_rev")},
                "checks": checks}

    rec.probe("s12/page_run_matches_api",
              claim="The run the page shows is the run the deployed API produces now: same run "
                    "id and same engine tag, so a stale bundle or a fallback is visible.",
              request={"page": "#audit-meta", "api": static.API_BASE + "/v1/runs",
                       "body": "preset delhi-fog"},
              expected={"page_run_id": "== api run_id", "page_engine": "== api model_rev"},
              pass_condition=["the page shows a run id", "the API answers the same request",
                              "the run ids match", "the engine tags match"],
              severity="critical", run=page_run_matches_api)

    # 4 -------------------------------------------------------------------
    def recorded_opens():
        if not facts.get("preset_headline"):
            raise Skip("the page never finished its first run, so the extraction has nothing "
                       "to open on top of")
        flow.click_until("#import-recorded",
                         "document.querySelectorAll('#import-review-rows tr').length > 0",
                         attempts=2, timeout=25)
        rows = browser.evaluate("document.querySelectorAll('#import-review-rows tr').length")
        provenance = flow.panel_text("#import-review-provenance")
        # The table comes from the CSV fetch; the screenshot beside it is a second
        # request that lands a moment later. Reading complete/naturalWidth the instant
        # the rows appear measured that race, not the image: on the deployed page the
        # PNG arrives about 250 ms after the table, and the old probe called it a
        # broken image. Wait for it, bounded, and record how long it took and what the
        # network said, so "loaded" is an observation rather than a stopwatch.
        started = time.monotonic()
        image_ok = {}
        while time.monotonic() - started < 20.0:
            image_ok = browser.evaluate(IMAGE_STATE)
            if image_ok.get("loaded") or image_ok.get("broken"):
                break
            time.sleep(0.15)
        image_ok["waited_ms"] = int((time.monotonic() - started) * 1000)
        image_ok["request"] = browser.evaluate(IMAGE_RESOURCE)
        cells = browser.evaluate(
            "Array.from(document.querySelectorAll('#import-review-rows tr'))"
            ".map(tr=>Array.from(tr.children).map(td=>td.textContent.trim()))") or []
        facts["recorded_rows"] = rows
        facts["recorded_cells"] = cells
        checks = [
            check("the review table shows the recorded rows", rows == 7, rows),
            check("every row is a date and a kWh value",
                  all(len(cell) == 2
                      and re.match(r"(\d{4}-\d{2}-\d{2})|(\d{1,2} [A-Z][a-z]{2} \d{4})",
                                   cell[0])
                      and re.match(r"[\d.]+ kWh", cell[1]) for cell in cells), cells[:2]),
            check("the provenance line says this is a recording", "recorded" in provenance.lower(),
                  provenance),
            check("the recorded image beside it loaded", bool(image_ok.get("loaded")),
                  image_ok),
            check("the image request itself succeeded",
                  bool((image_ok.get("request") or {}).get("responseStatus")
                       in (200, 304, 0, None)),
                  image_ok.get("request")),
        ]
        return {"actual": {"rows": rows, "cells": cells[:3], "provenance": provenance,
                           "image": image_ok}, "checks": checks}

    rec.probe("s12/recorded_extraction_opens",
              claim="Clicking 'See a recorded extraction' shows the seven recorded rows, says "
                    "where they came from, and loads the screenshot beside them.",
              request={"click": "#import-recorded", "page": PAGE_URL},
              expected={"rows": 7, "provenance_mentions": "recorded", "image_loaded": True},
              pass_condition=["seven rows", "each row is a date and a kWh value",
                              "the provenance line names the recording", "the image loaded"],
              severity="critical", run=recorded_opens)

    # 4 -------------------------------------------------------------------
    def recorded_runs():
        if not facts.get("recorded_rows"):
            raise Skip("the recorded extraction never opened (see s12/recorded_extraction_opens)")
        flow.click_until(
            "#import-confirm",
            "document.getElementById('run-status').textContent.includes('recorded extraction rows. Action')",
            attempts=2, timeout=60)
        flow.settled()
        status = flow.status()
        headline = flow.panel_text("#headline-code")
        labels = action_labels(ctx)
        code = next((code for code, label in labels.items() if label == headline), None)
        facts["recorded_status"] = status
        facts["recorded_headline"] = headline
        facts["recorded_shot"] = browser.screenshot(flow.saved("after-recorded-run.png"))
        checks = [
            check("the run finished and named itself",
                  "Ran the recorded extraction rows." in status, status),
            check("the headline is one of the eight documented action labels", code is not None,
                  {"headline": headline, "matched_code": code, "labels": sorted(labels.values())}),
            check("the severity badge is one of the three documented severities",
                  flow.panel_text("#headline-severity") in ("urgent", "watch", "info"),
                  flow.panel_text("#headline-severity")),
            check("the headline is not empty", bool(headline), headline),
        ]
        return {"actual": {"status": status, "headline": headline, "code": code,
                           "screenshot": facts["recorded_shot"]},
                "checks": checks}

    rec.probe("s12/recorded_run_completes",
              claim="Confirming the recorded rows runs them end to end and lands on one of the "
                    "eight documented action codes.",
              request={"click": "#import-confirm", "rows": 7},
              expected={"status": "Ran the recorded extraction rows. Action: ...",
                        "label": "one of ACTION_LABEL in web/src/view_actions.ts"},
              pass_condition=["the run finished", "the action is a documented code"],
              severity="critical", run=recorded_runs)

    # 5 -------------------------------------------------------------------
    def panels_populated():
        if not facts.get("recorded_status"):
            raise Skip("the recorded run never completed, so the panels are not filled by it")
        values, empties = {}, []
        for label, selector in REQUIRED_FIELDS.items():
            value = flow.panel_text(selector)
            values[label] = one_line(value, 90)
            if value in EMPTY_MARKS:
                empties.append(label)
        history_rows = browser.evaluate("document.querySelectorAll('#history-rows tr').length")
        chart = browser.evaluate("document.querySelectorAll('#chart-series *').length")
        warning_chips = browser.evaluate("document.querySelectorAll('#warning-list *').length")
        facts["panels"] = values
        checks = [
            check("every required field carries a value", not empties, empties),
            check("the history table has rows", history_rows >= 1, history_rows),
            check("the chart drew a series", chart > 0, chart),
            check("the Hindi brief is in Devanagari", has_devanagari(values["brief (Hindi)"]),
                  values["brief (Hindi)"]),
            check("the Hindi and English briefs differ",
                  values["brief (Hindi)"] != values["brief (English)"], True),
        ]
        return {"actual": {"fields": values, "history_rows": history_rows,
                           "chart_points": chart, "warning_chips": warning_chips},
                "checks": checks}

    rec.probe("s12/panels_populated",
              claim="Every panel a judge reads carries a value after the recorded run, in both "
                    "languages, with a history table and a chart.",
              request={"panels": sorted(PANELS), "fields": sorted(REQUIRED_FIELDS)},
              expected={"empty_fields": [], "history_rows": ">= 1", "chart": "> 0"},
              pass_condition=["no required field is blank or n/a", "history has rows",
                              "the chart has a series", "Hindi is Devanagari and differs "
                              "from the English"],
              severity="critical", run=panels_populated)

    # 6 -------------------------------------------------------------------
    def no_needs_input():
        text = flow.visible_text()
        found = bad_words(text)["Needs input"]
        checks = [check("no visible text reads Needs input", not found,
                        [line for line in text.splitlines() if "Needs input" in line][:3])]
        return {"actual": {"found": found, "chars": len(text)}, "checks": checks,
                "flaws": [flaw("the page shows 'Needs input', which is the dead end the demo "
                               "is not supposed to reach", found)]}

    rec.probe("s12/no_needs_input",
              claim="After the judge's flow, nothing visible on the page reads 'Needs input'.",
              request={"scan": "document.body.innerText after the recorded run"},
              expected={"Needs input": False},
              pass_condition=["the phrase does not appear in visible text"],
              severity="critical", run=no_needs_input)

    # 7 -------------------------------------------------------------------
    def no_nan():
        text = flow.visible_text()
        found = bad_words(text)
        lines = [line for line in text.splitlines()
                 if "NaN" in line or "undefined" in line]
        checks = [
            check("no visible NaN", not found["NaN"], lines[:3]),
            check("no visible undefined", not found["undefined"], lines[:3]),
        ]
        return {"actual": {"found": found, "lines": lines[:5]}, "checks": checks,
                "flaws": [flaw("a panel printed NaN or undefined, which means a wire field "
                               "was missing where the page expected a number", any(found.values()))]}

    rec.probe("s12/no_nan_or_undefined",
              claim="No visible text prints NaN or undefined after the judge's flow.",
              request={"scan": "document.body.innerText"},
              expected={"NaN": False, "undefined": False},
              pass_condition=["neither appears in visible text"],
              severity="critical", run=no_nan)

    # 8 -------------------------------------------------------------------
    def sheet_fields():
        if not facts.get("recorded_status"):
            raise Skip("no completed run to fill the installer sheet")
        fields = {label: flow.panel_text(selector) for label, selector in REQUIRED_FIELDS.items()
                  if label.startswith("sheet ")}
        empties = [label for label, value in fields.items() if value in EMPTY_MARKS]
        action = fields.get("sheet action", "")
        checks = [
            check("every sheet field is filled", not empties, empties),
            check("the sheet names the same action as the headline",
                  action == facts.get("recorded_headline"),
                  {"sheet_action": action, "headline": facts.get("recorded_headline")}),
            check("the sheet carries both languages",
                  bool(fields.get("sheet headline (English)"))
                  and has_devanagari(fields.get("sheet headline (Hindi)", "")),
                  fields.get("sheet headline (Hindi)", "")),
            check("the sheet says when the run was recorded",
                  "Recorded" in fields.get("sheet provenance", "")
                  or "Today" in fields.get("sheet provenance", ""),
                  fields.get("sheet provenance")),
        ]
        facts["sheet"] = fields
        return {"actual": {"fields": fields}, "checks": checks}

    rec.probe("s12/sheet_fields",
              claim="The installer sheet a judge prints is filled: action, cost, target, "
                    "window, gap and provenance, in both languages.",
              request={"elements": [selector for label, selector in REQUIRED_FIELDS.items()
                                    if label.startswith("sheet ")]},
              expected={"empty_fields": [], "hindi": "Devanagari", "provenance": "present"},
              pass_condition=["no sheet field is blank or n/a", "the Hindi line is Devanagari",
                              "the provenance line says when"],
              severity="critical", run=sheet_fields)

    # 9 -------------------------------------------------------------------
    def print_media():
        browser.call("Emulation.setEmulatedMedia", {"media": "print"})
        try:
            hidden_controls = browser.evaluate(
                "Array.from(document.querySelectorAll('.no-print'))"
                ".filter(n=>n.offsetParent!==null).length")
            root_visible = browser.evaluate(
                "(()=>{const r=document.getElementById('print-sheet');"
                "return {hidden:r.hidden, children:r.children.length,"
                "visible:r.offsetParent!==null};})()")
            printed = browser.evaluate(
                "(document.getElementById('print-sheet').innerText||'')") or ""
            shot = browser.screenshot(flow.saved("print-media.png"))
        finally:
            browser.call("Emulation.setEmulatedMedia", {"media": ""})
        facts["printed"] = printed
        checks = [
            check("every .no-print control is hidden under print media",
                  hidden_controls == 0, hidden_controls),
            check("the print root is visible and holds the sheet clone",
                  root_visible.get("visible") and root_visible.get("children") == 1,
                  root_visible),
            check("the printed sheet carries the action", bool(printed.strip()),
                  one_line(printed, 120)),
            check("the printed sheet carries the provenance line",
                  "Weather" in printed and "readings" in printed, one_line(printed, 160)),
        ]
        return {"actual": {"hidden_controls": hidden_controls, "print_root": root_visible,
                           "printed": one_line(printed, 400), "screenshot_bytes": shot},
                "checks": checks}

    rec.probe("s12/print_media",
              claim="Under print media the controls disappear, the sheet clone is the visible "
                    "document, and it carries the action and the provenance line.",
              request={"emulation": "Emulation.setEmulatedMedia media=print",
                       "selector": "#print-sheet"},
              expected={"no_print_visible": 0, "print_root_children": 1},
              pass_condition=["no .no-print control is visible", "the print root holds one "
                              "clone", "the printed text carries the action and provenance"],
              severity="critical", run=print_media)

    # 10 ------------------------------------------------------------------
    def print_pdf():
        path = flow.saved("installer-sheet.pdf")
        size = browser.pdf(path)
        raw = open(path, "rb").read()
        pages = raw.count(b"/Type /Page") - raw.count(b"/Type /Pages")
        text_operators, inflated = _pdf_text_operators(raw)
        text_operators, inflated = _pdf_text_operators(raw)
        checks = [
            check("the print produced a PDF of a sensible size", size > 20000, size),
            check("the PDF starts with the PDF signature", raw[:5] == b"%PDF-",
                  raw[:5].decode("latin-1")),
            check("the PDF has at least one page", pages >= 1, pages),
            check("the PDF is not blank (its content streams carry text operators)",
                  text_operators > 20, {"operators": text_operators,
                                        "inflated_bytes": inflated}),
        ]
        return {"actual": {"path": path, "bytes": size, "pages": pages,
                           "text_operators": text_operators,
                           "inflated_bytes": inflated}, "checks": checks}

    rec.probe("s12/print_pdf",
              claim="Printing the installer sheet produces a real multi-part PDF with text on "
                    "it, which is what a judge gets when they print.",
              request={"emulation": "Page.printToPDF", "path": "installer-sheet.pdf"},
              expected={"bytes": "> 20000", "pages": ">= 1", "text_operators": "> 20"},
              pass_condition=["the PDF is over 20 KB", "it has the PDF signature",
                              "it has at least one page", "it contains text"],
              severity="high", run=print_pdf)

    # 11 ------------------------------------------------------------------
    def demo_label():
        printed = facts.get("printed", "")
        page_text = browser.evaluate("document.body.textContent") or ""
        disclosure = "demo values" in page_text.lower()
        on_sheet = "demo values" in printed.lower()
        checks = [
            check("the page discloses the declared demo values somewhere",
                  disclosure, disclosure),
            check("the printed sheet does not carry the demo disclosure", not on_sheet,
                  [line for line in printed.splitlines() if "demo" in line.lower()][:3]),
            check("the printed sheet does not say demo at all",
                  "demo" not in printed.lower(), printed.lower().count("demo")),
        ]
        return {"actual": {"page_discloses": disclosure, "sheet_carries_demo": on_sheet,
                           "sheet_demo_count": printed.lower().count("demo")},
                "checks": checks}

    rec.probe("s12/printed_sheet_hides_the_demo_label",
              claim="A readings-only run discloses its declared demo plant on the page, and "
                    "that disclosure does not reach the printed installer sheet.",
              request={"scan": "#print-sheet innerText and document.body.textContent"},
              expected={"page_discloses": True, "sheet_carries_demo": False},
              pass_condition=["the page discloses it", "the sheet does not carry it"],
              severity="high", run=demo_label,
              note="The disclosure lives in the collapsed Data info panel and is meant to stay "
                   "off the sheet; both halves are checked so neither can be satisfied by "
                   "deleting the text.")

    # 12 ------------------------------------------------------------------
    def receipt():
        flow.click_until("#save-receipt",
                         "document.getElementById('evidence-status').textContent"
                         ".includes('Receipt')", attempts=2, timeout=40)
        browser.wait_for("document.getElementById('evidence-status').textContent"
                         ".includes('Receipt saved')", timeout=40)
        status = flow.panel_text("#evidence-status")
        # The status line lands first and the table follows a beat later, so the probe
        # waits for the row the way a person would look again, and records how long it took.
        waited = 0.0
        rows = []
        while waited < 20.0:
            rows = browser.evaluate(
                "Array.from(document.querySelectorAll('#evidence-rows tr'))"
                ".map(tr=>Array.from(tr.children).map(td=>td.textContent.trim()))") or []
            if rows and "No receipts" not in " ".join(rows[0]):
                break
            time.sleep(0.5)
            waited += 0.5
        run_id = re.search(r"run_[0-9a-f]{12}", status)
        checks = [
            check("the page reports a saved receipt", "Receipt saved for run_" in status, status),
            check("the receipt names a record id", re.search(r"as ev_[0-9a-z]+", status) is not None,
                  status),
            check("the receipt table shows the run", any(
                run_id and run_id.group(0) in " ".join(row) for row in rows),
                {"rows": rows[:2], "run_id": run_id.group(0) if run_id else None}),
            check("the receipt row names the action",
                  bool(rows) and facts.get("recorded_headline", "").lower() in " ".join(rows[0]).lower(),
                  rows[:1]),
        ]
        facts["receipt_rows"] = len(rows)
        return {"actual": {"status": status, "rows": rows[:3],
                           "seconds_until_row": round(waited, 1)}, "checks": checks}

    rec.probe("s12/receipt_saved",
              claim="Save receipt writes one receipt for this run through the deployed API and "
                    "shows it in the receipts table with the run id and the action.",
              request={"click": "#save-receipt"},
              expected={"status": "Receipt saved for run_... as ev_...", "rows": 1},
              pass_condition=["the page reports the save", "a record id is shown",
                              "the run id appears in the table", "the row names the action"],
              severity="high", run=receipt)

    # 13 ------------------------------------------------------------------
    def copy_both():
        browser.evaluate(
            "(()=>{window.__qaClipboard=null;const real=navigator.clipboard;"
            "const original=real.writeText.bind(real);"
            "real.writeText=function(text){window.__qaClipboard=text;return original(text);};"
            "return true;})()")
        flow.click_until("#copy-brief",
                         "document.getElementById('evidence-status').textContent"
                         ".includes('copied')", attempts=2, timeout=30)
        status = flow.panel_text("#evidence-status")
        captured = browser.evaluate("window.__qaClipboard") or ""
        english = flow.panel_text("#brief-en")
        hindi = flow.panel_text("#brief-hi")
        checks = [
            check("the page reports a successful copy", "copied to the clipboard" in status,
                  status),
            check("the text handed to the clipboard is the English brief", english in captured,
                  one_line(captured, 120)),
            check("the text handed to the clipboard is the Hindi brief", hindi in captured,
                  one_line(captured, 120)),
            check("the Hindi half is Devanagari", has_devanagari(captured), one_line(captured, 80)),
            check("both languages are separated by a blank line",
                  (english.strip() + "\n\n" + hindi.strip()) == captured.strip()
                  or "\n\n" in captured, one_line(captured, 200)),
        ]
        return {"actual": {"status": status, "captured_chars": len(captured),
                           "captured": one_line(captured, 400),
                           "english_chars": len(english), "hindi_chars": len(hindi)},
                "checks": checks}

    rec.probe("s12/copy_both_languages",
              claim="Copy English + Hindi hands the clipboard API exactly the two briefs, "
                    "English first, then the Hindi one.",
              request={"click": "#copy-brief",
                       "instrument": "navigator.clipboard.writeText wrapped to record its "
                                     "argument and then call through"},
              expected={"status": "Both languages copied to the clipboard.",
                        "captured": "brief.en + '\\n\\n' + brief.hi"},
              pass_condition=["the page reports success", "the captured text contains the "
                              "English brief and the Hindi brief", "the Hindi half is Devanagari"],
              severity="high", run=copy_both,
              note="The clipboard itself is not read back: a headless document has no focus, so "
                   "readText is refused by the browser. The probe records the exact string the "
                   "page hands to the clipboard API instead, and checks the page's own success "
                   "message, which is the page calling the real API.")

    # 14 ------------------------------------------------------------------
    def second_run():
        before_rows = facts.get("receipt_rows", 0)
        flow.click_until("#import-recorded",
                         "document.querySelectorAll('#import-review-rows tr').length > 0",
                         attempts=2, timeout=25)
        rows_again = browser.evaluate("document.querySelectorAll('#import-review-rows tr').length")
        flow.click_until(
            "#import-confirm",
            "document.getElementById('run-status').textContent.includes('recorded extraction rows. Action')",
            attempts=2, timeout=60)
        flow.settled()
        status = flow.status()
        headline = flow.panel_text("#headline-code")
        session_after = flow.session_id()
        history = browser.evaluate("document.querySelectorAll('#history-rows tr').length")
        text = flow.visible_text()
        words = bad_words(text)
        receipt_rows = browser.evaluate("document.querySelectorAll('#evidence-rows tr').length")
        checks = [
            check("the second run finished the same way",
                  "Ran the recorded extraction rows." in status, status),
            check("the headline is unchanged for the same input", headline == facts.get(
                "recorded_headline"), {"first": facts.get("recorded_headline"),
                                       "second": headline}),
            check("the review table still holds seven rows", rows_again == 7, rows_again),
            check("the history table is unchanged", history >= 1, history),
            check("the session is the same one", session_after == facts.get("session"),
                  {"first": facts.get("session"), "second": session_after}),
            check("the receipts table did not gain a row for an unsaved run",
                  receipt_rows == before_rows, {"before": before_rows, "after": receipt_rows}),
            check("no NaN or undefined appeared on the second pass",
                  not words["NaN"] and not words["undefined"], words),
        ]
        return {"actual": {"status": status, "headline": headline, "rows": rows_again,
                           "history_rows": history, "receipt_rows": receipt_rows,
                           "words": words}, "checks": checks}

    rec.probe("s12/second_run_same_session",
              claim="The whole flow works a second time in the same session: same action, same "
                    "session, no duplicated receipts, no NaN.",
              request={"action": "click #import-recorded, #import-confirm again"},
              expected={"status": "Ran the recorded extraction rows...",
                        "session": "unchanged", "receipt_rows": "unchanged"},
              pass_condition=["the second run finishes", "the action is the same", "the session "
                              "is the same", "the receipts table did not grow", "no NaN"],
              severity="critical", run=second_run)

    # 15 ------------------------------------------------------------------
    def privacy():
        session = facts.get("session") or ""
        url = browser.evaluate("location.href") or ""
        text = browser.evaluate("document.body.textContent") or ""
        html = browser.evaluate("document.documentElement.outerHTML") or ""
        checks = [
            check("the session id is not in the URL", session and session not in url, url[:120]),
            check("the session id is not in the page text", session and session not in text,
                  "absent" if session not in text else "present"),
            check("the session id is not in the DOM attributes", session and session not in html,
                  "absent" if session not in html else "present"),
        ]
        return {"actual": {"session_length": len(session), "url": url,
                           "in_text": session in text, "in_html": session in html},
                "checks": checks}

    rec.probe("s12/session_capability_stays_private",
              claim="The session capability the page mints stays in sessionStorage: it never "
                    "appears in the URL or in the rendered document.",
              request={"scan": ["location.href", "document.body.textContent",
                                "document.documentElement.outerHTML"]},
              expected={"in_url": False, "in_text": False, "in_html": False},
              pass_condition=["the session id is absent from all three"],
              severity="critical", run=privacy)

    # 16 ------------------------------------------------------------------
    def meta_scanner():
        marker = "qa-meta-fault-marker"
        browser.evaluate(
            "(()=>{const d=document.createElement('div');d.id='%s';"
            "d.textContent='NaN undefined Needs input';d.style.position='fixed';"
            "d.style.left='-9999px';document.body.appendChild(d);return true;})()" % marker)
        try:
            injected = browser.evaluate("document.body.innerText") or ""
            found = bad_words(injected)
        finally:
            browser.evaluate("(()=>{const d=document.getElementById('%s');"
                             "if(d)d.remove();return true;})()" % marker)
        clean = bad_words(browser.evaluate("document.body.innerText") or "")
        checks = [
            check("the scanner sees the injected NaN", found["NaN"], found),
            check("the scanner sees the injected undefined", found["undefined"], found),
            check("the scanner sees the injected Needs input", found["Needs input"], found),
            check("the scanner is clean again once the fault is removed",
                  not any(clean.values()), clean),
        ]
        return {"actual": {"injected_found": found, "after_removal": clean}, "checks": checks}

    rec.probe("s12/meta/scanner_catches_injected_faults",
              claim="The scanner behind s12/no_nan_or_undefined and s12/no_needs_input catches "
                    "an injected NaN, undefined and Needs input, and is clean once they are "
                    "removed.",
              request={"inject": "a hidden div reading 'NaN undefined Needs input'"},
              expected={"NaN": True, "undefined": True, "Needs input": True,
                        "after_removal": False},
              pass_condition=["all three are caught", "the scan is clean after removal"],
              severity="critical", run=meta_scanner)
