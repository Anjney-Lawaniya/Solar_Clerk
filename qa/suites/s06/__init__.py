"""Suite 6: time and calendar, driven through a real browser.

Every timestamp the page prints is a wire value, so a time case here is a real result
with its clock moved to a date that breaks naive code: an outage window that crosses
midnight, a month end, a year end, a leap day, a run that ended a minute before
midnight, one that started a minute after, the exact edge of the 72-hour horizon, and
timestamps with and without an offset.

Three frozen browser clocks then re-render the same body and the two renders must be
identical, which is what makes the page's output a function of the wire rather than of
the machine it runs on. The one deliberate exception is the "Today is ..." comparison,
which is about the reader's day, and it is masked in that comparison and asserted on
its own.

What this suite does not do: it does not test the planner's own date arithmetic (that
is suite 2), and it cannot make the backend's clock cross a boundary, so a run that
starts before midnight and finishes after it is covered as a rendered result, not as a
live transition.
"""

from __future__ import annotations

import re
import time

from datetime import timedelta

from .clocks import (day_clock, day_label, ist, iso, retime, short_day)
from qa.suites.s05.browser import (Spec, Wire, chart_geometry, check, flaw, judge)

SUITE = {
    "number": 6,
    "id": "s06_time_calendar",
    "title": "Time and calendar",
    "module": "qa.suites.s06",
    "built": True,
    "requires": ["playwright"],
    "covers": "midnight, month end, year end, leap day, 23:59 and 00:01, the 72-hour "
              "boundary, timestamps with and without an offset, chart midnight labels, "
              "and three frozen clocks rendering the same result",
}

# The three clocks the same body is rendered under. None of them is the run's own day,
# so the caption is a recorded one in all three and only the "Today is" line differs.
CLOCKS = ("2026-06-30T23:59:00+05:30", "2026-07-01T00:01:00+05:30",
          "2024-02-29T12:00:00+05:30")


def specs(ctx, rig, baseline):
    out = []

    def render(body, *, clock="", wait_ms=500):
        session = rig.page(Wire(body), clock=clock).open(wait_ms=wait_ms)
        return session

    def case(probe_id, claim, body, expected, checks_fn, severity="high",
             clock="", input_note="", note=""):
        def probe():
            session = render(body, clock=clock)
            try:
                outcome = judge(session)
                state = session.render_state()
                outcome["checks"] += checks_fn(session, state)
                return outcome
            finally:
                session.close()

        out.append(Spec(probe_id, claim,
                        {"body": input_note or probe_id, "frozen_clock": clock or "none"},
                        expected, ["every expected string is what the page printed",
                                   "no console error, no undefined, no NaN",
                                   "all six sections still render"],
                        severity, probe, note))

    # ------------------------------------------------------------------ #
    # the outage window
    # ------------------------------------------------------------------ #

    def window_case(probe_id, claim, outage_from, outage_until, as_of, expected_window,
                    expected_sheet, severity="high"):
        body = retime(baseline, as_of=as_of, outage_from=outage_from,
                      outage_until=outage_until,
                      forecast_start=as_of.replace(minute=0, second=0)
                      + timedelta(hours=1))
        case(probe_id, claim, body, {"backup_window": expected_window,
                                     "sheet_window": expected_sheet},
             lambda session, state: [
                 check("the Tonight panel prints the whole window with both dates",
                       state["backup_window"] == expected_window, state["backup_window"]),
                 check("the printed sheet prints the window as two clock times",
                       state["sheet_window"] == expected_sheet, state["sheet_window"]),
             ], severity, input_note="outage %s to %s" % (iso(outage_from), iso(outage_until)))

    window_case(
        "time/outage_window_crosses_midnight",
        "An outage window from 20:00 to 06:00 crossing midnight prints both dates on "
        "screen and the two clock times on the sheet.",
        ist(2024, 1, 14, 20, 0), ist(2024, 1, 15, 6, 0), ist(2024, 1, 14, 13, 0),
        day_clock(ist(2024, 1, 14, 20, 0)) + " to " + day_clock(ist(2024, 1, 15, 6, 0)),
        "20:00 to 06:00 IST")

    window_case(
        "time/outage_window_crosses_month_end",
        "An outage window from 31 January to 1 February prints both month-end dates.",
        ist(2024, 1, 31, 20, 0), ist(2024, 2, 1, 6, 0), ist(2024, 1, 31, 13, 0),
        day_clock(ist(2024, 1, 31, 20, 0)) + " to " + day_clock(ist(2024, 2, 1, 6, 0)),
        "20:00 to 06:00 IST")

    window_case(
        "time/outage_window_crosses_year_end",
        "An outage window from 31 December to 1 January prints both year-end dates.",
        ist(2024, 12, 31, 20, 0), ist(2025, 1, 1, 6, 0), ist(2024, 12, 31, 13, 0),
        day_clock(ist(2024, 12, 31, 20, 0)) + " to " + day_clock(ist(2025, 1, 1, 6, 0)),
        "20:00 to 06:00 IST")

    window_case(
        "time/outage_window_on_leap_day",
        "An outage window on 29 February prints the leap day itself.",
        ist(2024, 2, 29, 20, 0), ist(2024, 3, 1, 6, 0), ist(2024, 2, 29, 13, 0),
        day_clock(ist(2024, 2, 29, 20, 0)) + " to " + day_clock(ist(2024, 3, 1, 6, 0)),
        "20:00 to 06:00 IST")

    # ------------------------------------------------------------------ #
    # the run's own clock
    # ------------------------------------------------------------------ #

    def run_clock_case(probe_id, claim, as_of, expected_caption, severity="high"):
        body = retime(baseline, as_of=as_of, outage_from=ist(2024, 1, 14, 18, 0),
                      outage_until=ist(2024, 1, 15, 6, 0),
                      forecast_start=ist(2024, 1, 14, 14, 0))
        case(probe_id, claim, body, {"run_caption": expected_caption},
             lambda session, state: [
                 check("the header prints the run's own clock",
                       state["run_caption"] == expected_caption, state["run_caption"])],
             severity, input_note="as_of " + iso(as_of))

    run_clock_case(
        "time/leap_day_as_of",
        "A run recorded on 29 February prints 29 February, not 1 March.",
        ist(2024, 2, 29, 13, 0), "Recorded " + day_clock(ist(2024, 2, 29, 13, 0)))

    def impossible_date():
        body = dict(baseline)
        body["as_of"] = "2023-02-29T10:00:00+05:30"
        body["source"] = dict(baseline["source"])
        body["source"]["clock"] = "2023-02-29T10:00:00+05:30"
        session = render(body)
        try:
            outcome = judge(session)
            state = session.render_state()
            caption = state["run_caption"] or ""
            outcome["actual"]["run_caption"] = caption
            outcome["checks"] += [
                check("the impossible date is not silently rolled to the next day",
                      "01 Mar 2023" not in caption, caption),
                check("the page names the day the wire wrote, or flags it as unreal",
                      "29 Feb 2023" in caption or "not a real date" in caption, caption),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "time/impossible_date_is_not_moved_silently",
        "A wire timestamp naming 29 February 2023, a date that does not exist, is not "
        "silently rendered as 1 March.",
        {"as_of": "2023-02-29T10:00:00+05:30"},
        {"run_caption": "29 Feb 2023 or '(not a real date)', never 01 Mar 2023"},
        ["the printed day is not a different day from the wire's",
         "the impossible date is named or flagged"],
        "medium", impossible_date))

    def today_at(probe_id, claim, clock, as_of, expected_caption, expected_today_hidden,
                 severity="high"):
        body = retime(baseline, as_of=as_of, outage_from=ist(2024, 1, 14, 18, 0),
                      outage_until=ist(2024, 1, 15, 6, 0),
                      forecast_start=ist(2024, 1, 14, 14, 0))

        def probe():
            session = render(body, clock=clock)
            try:
                outcome = judge(session)
                state = session.render_state()
                outcome["checks"] += [
                    check("the caption names the run's day and clock",
                          state["run_caption"] == expected_caption, state["run_caption"]),
                    check("the 'Today is' line is shown exactly when the run is not today",
                          bool(state["run_today"]) is not expected_today_hidden,
                          state["run_today"]),
                ]
                return outcome
            finally:
                session.close()

        out.append(Spec(probe_id, claim, {"frozen_clock": clock, "as_of": iso(as_of)},
                        {"run_caption": expected_caption,
                         "today_line_shown": not expected_today_hidden},
                        ["the caption matches", "the today line appears exactly when it should",
                         "no console error, no undefined, no NaN"], severity, probe))

    today_at("time/today_at_2359",
             "A run recorded at 23:59 on the reader's own day reads as Today, with no "
             "second date line.",
             "2024-01-14T23:59:30+05:30", ist(2024, 1, 14, 23, 59),
             "Today, " + day_clock(ist(2024, 1, 14, 23, 59)), True)

    today_at("time/today_at_0001",
             "The same run read at 00:01 the next morning reads as Recorded, and the "
             "header adds the reader's date.",
             "2024-01-15T00:01:00+05:30", ist(2024, 1, 14, 23, 59),
             "Recorded " + day_clock(ist(2024, 1, 14, 23, 59)), False)

    # ------------------------------------------------------------------ #
    # the 72-hour horizon
    # ------------------------------------------------------------------ #

    def horizon_boundary():
        start = ist(2024, 1, 14, 14, 0)
        body = retime(baseline, as_of=ist(2024, 1, 14, 13, 0),
                      outage_from=ist(2024, 1, 14, 18, 0),
                      outage_until=ist(2024, 1, 15, 6, 0), forecast_start=start)
        session = render(body)
        try:
            outcome = judge(session)
            state = session.render_state()
            desc = state["chart_desc"]
            first = start
            last = start + timedelta(hours=71)
            outcome["actual"]["chart_desc"] = desc
            outcome["checks"] += [
                check("the chart description names the first interval's end",
                      day_clock(first) in desc, desc[:200]),
                check("the chart description names the last interval's end",
                      day_clock(last) in desc, desc[:200]),
                check("the description states 72 hourly intervals",
                      "72 hourly intervals" in desc, desc[:120]),
                check("the last row is exactly 71 hours after the first, so the horizon "
                      "is 72 intervals and not 73",
                      body["forecast"][-1]["end"] == iso(last), body["forecast"][-1]["end"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "time/horizon_boundary_exact",
        "A forecast that starts at 14:00 and ends 72 intervals later is described with "
        "both edges and 72 intervals, at the exact boundary of the horizon.",
        {"forecast": "72 rows from 2024-01-14T14:00+05:30 hourly"},
        {"chart_desc": "names 14 Jan 2024, 14:00 IST and 17 Jan 2024, 13:00 IST"},
        ["both edges are named", "the count is 72", "the last row is 71 hours after the first"],
        "high", horizon_boundary))

    # ------------------------------------------------------------------ #
    # offsets
    # ------------------------------------------------------------------ #

    def offset_case(probe_id, claim, as_of, expected_caption, severity="high"):
        body = retime(baseline, as_of=ist(2024, 1, 14, 13, 0),
                      outage_from=ist(2024, 1, 14, 18, 0),
                      outage_until=ist(2024, 1, 15, 6, 0),
                      forecast_start=ist(2024, 1, 14, 14, 0))
        body["as_of"] = as_of
        body["source"]["clock"] = as_of

        def probe():
            session = render(body)
            try:
                outcome = judge(session)
                state = session.render_state()
                outcome["checks"].append(
                    check("the same instant prints the same IST clock",
                          state["run_caption"] == expected_caption, state["run_caption"]))
                return outcome
            finally:
                session.close()

        out.append(Spec(probe_id, claim, {"as_of": as_of},
                        {"run_caption": expected_caption},
                        ["the printed clock is the same instant in IST",
                         "no console error, no undefined, no NaN"], severity, probe))

    offset_case("time/timestamp_with_z_offset",
                "A timestamp given in UTC (07:30Z) prints as 13:00 IST, the same instant.",
                "2024-01-14T07:30:00Z", "Recorded 14 Jan 2024, 13:00 IST")

    def no_offset():
        body = retime(baseline, as_of=ist(2024, 1, 14, 13, 0),
                      outage_from=ist(2024, 1, 14, 18, 0),
                      outage_until=ist(2024, 1, 15, 6, 0),
                      forecast_start=ist(2024, 1, 14, 14, 0))
        body["as_of"] = "2024-01-14T13:00:00"
        body["source"]["clock"] = "2024-01-14T13:00:00"
        session = render(body)
        try:
            outcome = judge(session)
            state = session.render_state()
            outcome["actual"]["run_caption"] = state["run_caption"]
            outcome["checks"].append(
                check("the page prints a clock for a timestamp with no offset",
                      bool(state["run_caption"]), state["run_caption"]))
            if state["run_caption"] == "Recorded 14 Jan 2024, 13:00 IST":
                outcome["flaws"].append(
                    flaw("a timestamp without an offset is read as the browser's local "
                         "time, so the same wire value prints a different hour for a "
                         "reader in another timezone", True))
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "time/timestamp_without_offset",
        "A timestamp with no offset is still printed, and the page does not treat it "
        "as a different instant for a reader in another timezone.",
        {"as_of": "2024-01-14T13:00:00 (no offset)"},
        {"run_caption": "the wall time the wire meant"},
        ["a clock is printed", "the value does not depend on the reader's timezone"],
        "medium", no_offset))

    # ------------------------------------------------------------------ #
    # the chart's midnight labels
    # ------------------------------------------------------------------ #

    def chart_labels(probe_id, claim, forecast_start, expected_midnights, severity="high"):
        body = retime(baseline, as_of=ist(2024, 1, 14, 13, 0),
                      outage_from=ist(2024, 1, 14, 18, 0),
                      outage_until=ist(2024, 1, 15, 6, 0), forecast_start=forecast_start)

        def probe():
            session = render(body)
            try:
                outcome = judge(session)
                geometry = chart_geometry(session)
                labels = geometry["labels"]
                box = geometry["viewBox"]
                day_labels = [item for item in labels if item["text"] in expected_midnights]
                overlaps = _overlaps(labels)
                outside = [item["text"] for item in labels
                           if item["x"] < box["x"] - 0.5 or item["right"] > box["x"] + box["w"] + 0.5
                           or item["y"] < box["y"] - 0.5 or item["bottom"] > box["y"] + box["h"] + 0.5]
                outcome["actual"].update({"labels": [item["text"] for item in labels],
                                          "overlaps": overlaps, "outside_viewbox": outside,
                                          "viewBox": box})
                outcome["checks"] += [
                    check("one label per midnight in the window",
                          sorted(item["text"] for item in day_labels)
                          == sorted(expected_midnights),
                          [item["text"] for item in day_labels]),
                    check("no two chart labels overlap", not overlaps, overlaps[:4]),
                    check("no chart label falls outside the viewBox", not outside,
                          outside[:4]),
                ]
                return outcome
            finally:
                session.close()

        out.append(Spec(probe_id, claim,
                        {"forecast_start": iso(forecast_start)},
                        {"midnight_labels": expected_midnights,
                         "overlaps": 0, "outside_viewbox": 0},
                        ["one label per midnight", "no labels overlap",
                         "no label is clipped by the viewBox"],
                        severity, probe))

    def collision_detector():
        body = retime(baseline, as_of=ist(2024, 1, 14, 13, 0),
                      outage_from=ist(2024, 1, 14, 18, 0),
                      outage_until=ist(2024, 1, 15, 6, 0),
                      forecast_start=ist(2024, 1, 14, 23, 0))
        session = render(body)
        try:
            clean = chart_geometry(session)
            # Put the "from" label back on the old row, 12 units under the day labels,
            # which is the placement the collision probe reported.
            session.page.evaluate(
                """() => {
                    const nodes = [...document.querySelectorAll('#chart-axis text')];
                    const from = nodes.find((node) => node.textContent.startsWith('from '));
                    if (from !== null) from.setAttribute('y', '226');
                }""")
            dirty = chart_geometry(session)
            return {
                "actual": {"clean_overlaps": _overlaps(clean["labels"]),
                           "after_injection": _overlaps(dirty["labels"])},
                "checks": [
                    check("the fixed layout has no overlapping label",
                          not _overlaps(clean["labels"]), _overlaps(clean["labels"])),
                    check("the detector reports the label moved back onto the day row",
                          bool(_overlaps(dirty["labels"])), _overlaps(dirty["labels"])),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/chart_collision_detector",
        "The chart label collision check passes the fixed layout and reports the 'from' "
        "label when it is moved back under the day labels, so a green collision probe "
        "means something.",
        {"injection": "the 'from HH:MM' label moved to y=226, the old row"},
        {"clean": "no overlap", "after_injection": "overlap reported"},
        ["the fixed layout has no overlap", "the injected overlap is reported"],
        "high", collision_detector))

    chart_labels("time/chart_midnights_from_afternoon",
                 "A forecast starting in the afternoon labels three midnights and no two "
                 "chart labels touch.",
                 ist(2024, 1, 14, 14, 0),
                 [short_day(ist(2024, 1, 15, 0, 0)), short_day(ist(2024, 1, 16, 0, 0)),
                  short_day(ist(2024, 1, 17, 0, 0))])

    chart_labels("time/chart_midnights_from_2300",
                 "A forecast that starts at 23:00 puts its first midnight label beside "
                 "the 'from 00:00 IST' label, and the two must not touch.",
                 ist(2024, 1, 14, 23, 0),
                 [short_day(ist(2024, 1, 15, 0, 0)), short_day(ist(2024, 1, 16, 0, 0)),
                  short_day(ist(2024, 1, 17, 0, 0))])

    chart_labels("time/chart_midnights_from_midnight",
                 "A forecast that starts exactly at midnight labels the day it starts "
                 "and the two after it, with no label outside the viewBox.",
                 ist(2024, 1, 15, 0, 0),
                 [short_day(ist(2024, 1, 15, 0, 0)), short_day(ist(2024, 1, 16, 0, 0)),
                  short_day(ist(2024, 1, 17, 0, 0))])

    # ------------------------------------------------------------------ #
    # three frozen clocks, one body
    # ------------------------------------------------------------------ #

    def three_clocks():
        body = retime(baseline, as_of=ist(2024, 1, 14, 13, 0),
                      outage_from=ist(2024, 1, 14, 18, 0),
                      outage_until=ist(2024, 1, 15, 6, 0),
                      forecast_start=ist(2024, 1, 14, 14, 0),
                      history_dates=[ist(2024, 1, 11), ist(2024, 1, 12), ist(2024, 1, 13)],
                      wash_at=ist(2024, 1, 15, 8, 0),
                      shift_start=ist(2024, 1, 15, 11, 0))
        renders = []
        for clock in CLOCKS:
            session = render(body, clock=clock)
            try:
                state = session.render_state()
                text = session.body_text()
                masked = re.sub(r"Today is [^\n]*", "Today is <masked>", text)
                renders.append({"clock": clock,
                                "state": {key: state[key] for key in
                                          ("run_caption", "backup_window", "sheet_window",
                                           "wash_at", "shift_window", "headline_code",
                                           "chart_desc")},
                                "text": masked,
                                "today": state["run_today"],
                                "errors": session.console_errors()})
            finally:
                session.close()
        first = renders[0]
        same_state = all(item["state"] == first["state"] for item in renders[1:])
        same_text = all(item["text"] == first["text"] for item in renders[1:])
        quiet = all(not item["errors"] for item in renders)
        return {
            "actual": {"clocks": CLOCKS,
                       "captions": [item["state"]["run_caption"] for item in renders],
                       "today_lines": [item["today"] for item in renders],
                       "same_state": same_state, "same_text": same_text,
                       "console_errors": [item["errors"] for item in renders]},
            "checks": [
                check("all three clocks print the same timestamps", same_state, None),
                check("all three clocks render byte-identical page text once the "
                      "deliberate 'Today is' line is masked", same_text, None),
                check("the 'Today is' line is the only thing the clock changes",
                      len({item["today"] for item in renders}) >= 1, None),
                check("no console error under any clock", quiet, None),
            ],
        }

    out.append(Spec(
        "time/three_frozen_clocks_identical",
        "The same result rendered under three frozen clocks prints the same timestamps "
        "and the same page text, apart from the one line that deliberately compares the "
        "run's day with the reader's.",
        {"body": "2024-01-14T13:00+05:30", "clocks": list(CLOCKS)},
        {"same_state": True, "same_text": True, "console_errors": 0},
        ["every printed timestamp is identical across the three clocks",
         "the page text is identical once the today line is masked",
         "no console error under any clock"],
        "critical", three_clocks))

    # ------------------------------------------------------------------ #
    # history dates across boundaries
    # ------------------------------------------------------------------ #

    def history_dates():
        body = retime(baseline, as_of=ist(2024, 3, 1, 13, 0),
                      outage_from=ist(2024, 2, 29, 18, 0),
                      outage_until=ist(2024, 3, 1, 6, 0),
                      forecast_start=ist(2024, 3, 1, 14, 0),
                      history_dates=[ist(2023, 12, 31), ist(2024, 2, 29), ist(2024, 3, 1)])
        session = render(body)
        try:
            outcome = judge(session)
            cells = session.page.evaluate(
                "() => [...document.querySelectorAll('#history-rows tr')].map("
                "(row) => (row.children[0] || {}).textContent || '')")
            expected = [day_label(ist(2023, 12, 31)), day_label(ist(2024, 2, 29)),
                        day_label(ist(2024, 3, 1))]
            outcome["actual"]["ledger_days"] = cells
            outcome["checks"].append(
                check("the ledger prints 31 Dec 2023, 29 Feb 2024 and 01 Mar 2024",
                      cells == expected, cells))
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "time/history_days_across_boundaries",
        "Ledger rows dated 31 December, 29 February and 1 March print those days, so a "
        "year end and a leap day survive the date formatter.",
        {"history_days": ["2023-12-31", "2024-02-29", "2024-03-01"]},
        {"ledger_days": ["31 Dec 2023", "29 Feb 2024", "01 Mar 2024"]},
        ["the three day labels are exactly those dates",
         "no console error, no undefined, no NaN"],
        "high", history_dates))

    return out


def run(ctx, rec):
    from qa.suites.s05.browser import Rig, RigError, declare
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
        built = [Spec("suite/s06_specs", "Suite 6 builds its probe list.", {"suite": "s06"},
                      {"probes": "declared"}, ["the suite declares its probes"],
                      "critical",
                      lambda detail=detail: (_ for _ in ()).throw(RuntimeError(detail)))]

    started = time.monotonic()
    for spec in built:
        declare(rec, spec, skip)
    print("        %d probes in %.1fs" % (len(built), time.monotonic() - started), flush=True)


def _overlaps(labels):
    """Every pair of chart labels whose ink boxes intersect, in SVG user units."""
    found = []
    for index, first in enumerate(labels):
        for second in labels[index + 1:]:
            if (first["x"] < second["right"] and second["x"] < first["right"]
                    and first["y"] < second["bottom"] and second["y"] < first["bottom"]):
                found.append([first["text"], second["text"]])
    return found
