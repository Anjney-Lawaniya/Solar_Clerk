"""Suite 9, part B: prove the performance thresholds can fail.

A threshold that has never rejected anything is decoration. Each meta-probe takes one
comparison from part A, feeds it a value that must fail, and requires the comparison
to say so. The last one proves the browser really measured the page rather than
reporting zeroes: it re-reads the same page twice and requires the chart's path data
to change when the replay does.
"""

from __future__ import annotations

from pathlib import Path

from .common import StaticServer, browser_for, check, percentile


def run(ctx, rec):
    def threshold_control():
        def under(value, limit):
            return value is not None and value < limit

        return {"actual": {"1499": under(1499, 1500), "1500": under(1500, 1500),
                           "9000": under(9000, 1500), "None": under(None, 1500)},
                "checks": [
                    check("a value under the limit passes", under(1499, 1500) is True),
                    check("a value at the limit fails", under(1500, 1500) is False),
                    check("a value over the limit fails", under(9000, 1500) is False),
                    check("a measurement that never happened fails",
                          under(None, 1500) is False),
                ]}

    rec.probe("meta/threshold_comparator_can_fail",
              claim="The threshold test behind every performance probe rejects a value at "
                    "or over the limit, and rejects a missing measurement.",
              request={"comparator": "value is not None and value < limit",
                       "cases": [1499, 1500, 9000, None], "limit": 1500},
              expected={"1499": True, "1500": False, "9000": False, "None": False},
              pass_condition=["an over-limit value fails", "a missing value fails"],
              severity="critical", run=threshold_control)

    def percentile_control():
        fast = [10, 12, 11, 13, 10]
        slow = [10, 12, 11, 13, 900]
        return {"actual": {"fast_p95": percentile(fast, 0.95),
                           "slow_p95": percentile(slow, 0.95),
                           "empty_p95": percentile([], 0.95)},
                "checks": [
                    check("a tight sample gives a tight p95", percentile(fast, 0.95) < 50,
                          percentile(fast, 0.95)),
                    check("one slow call lifts the p95", percentile(slow, 0.95) > 50,
                          percentile(slow, 0.95)),
                    check("an empty sample reports zero, not an error",
                          percentile([], 0.95) == 0),
                ]}

    rec.probe("meta/percentile_can_fail",
              claim="The p95 used by perf/health_latency moves when one call is slow, so "
                    "a single bad request cannot hide inside a median.",
              request={"function": "percentile", "samples": [[10, 12, 11, 13, 10],
                                                             [10, 12, 11, 13, 900]]},
              expected={"tight": "< 50", "with one slow call": "> 50"},
              pass_condition=["the slow sample is reported slow", "an empty sample is 0"],
              severity="high", run=percentile_control)

    def browser_measured():
        if getattr(ctx, "_s09_page", None) is None or (ctx._s09_page or {}).get("error"):
            from ...harness.probe import Skip

            raise Skip("no browser page was available to re-measure: "
                       + str((getattr(ctx, "_s09_page", None) or {}).get("error")))
        page = ctx._s09_page
        browser, server = page["browser"], page["server"]
        browser.throttle(None)
        first = browser.load(server.url("/"), timeout=30).get("page") or {}
        variant = Path(ctx.run_dir) / "_s09_replay_100k.json"
        if not variant.exists():
            from ...harness.probe import Skip

            raise Skip("the 100k-row replay was not written in this run")
        server.overrides["/replay.json"] = variant.read_bytes()
        try:
            second = browser.load(server.url("/"), timeout=25, until=("ready",))
        finally:
            server.overrides.pop("/replay.json", None)
        refused = browser.evaluate("document.getElementById('chart-series')"
                                   ".childElementCount")
        return {"actual": {"committed_replay_path_chars": first.get("pathChars"),
                           "committed_chart_at": first.get("chartAt"),
                           "committed_chart_nodes": first.get("chartNodes"),
                           "100k_replay_chart_nodes": refused,
                           "100k_settled_ms": (second.get("page") or {}).get("ready")},
                "checks": [
                    check("the page reports a real chart path length for the committed "
                          "replay", (first.get("pathChars") or 0) > 100,
                          first.get("pathChars")),
                    check("the same page reports a different, empty chart for the 100k "
                          "replay", str(refused) == "0", refused),
                ]}

    rec.probe("meta/browser_measurement_is_real",
              claim="The browser probes measure the page rather than reporting zeroes: "
                    "the same page draws a chart for the committed replay and refuses "
                    "to draw one for the 100k replay.",
              request={"compare": ["the committed replay", "the 100k-row replay"]},
              expected={"committed": "a chart with path data", "100k": "no chart"},
              pass_condition=["the committed replay reports a path length",
                              "the 100k replay reports no chart"],
              severity="critical", run=browser_measured)
