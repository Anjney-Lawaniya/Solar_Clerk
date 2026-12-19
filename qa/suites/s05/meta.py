"""Suite 5, part A: the detectors have to be able to fail.

Every other part of this suite decides a verdict from four readings of the page: the
console collector, the uncaught-error collector, the undefined/NaN scan, and the
per-section render check. A detector that can never fire would make those verdicts
worthless, so each one is proved here against a page that is deliberately broken, and
the mutation plumbing is proved against a value the page is known to display.

These probes assert about the harness, not about Solar Clerk. They fail when the
harness stops working, which is exactly when a green run would start lying.
"""

from __future__ import annotations

from .browser import Spec, apply_mutation, check, judge, section_verdicts

SENTINEL = "QA MUTATION SENTINEL 7f3a"


def specs(ctx, rig, baseline=None):
    out = []

    def console_detector():
        session = rig.page().open()
        try:
            session.clear()
            before = session.console_errors()
            session.page.evaluate("() => { console.error('qa meta console probe'); }")
            session.page.wait_for_timeout(120)
            after = session.console_errors()
            return {
                "actual": {"before": before, "after": after},
                "checks": [
                    check("the collector was empty before the injection", before == [], before),
                    check("the collector saw the injected console.error",
                          any("qa meta console probe" in item["text"] for item in after),
                          after),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/console_error_detector",
        "The console-error collector records an error a page raises, so a console "
        "error on any probe path can be a FAIL.",
        {"injection": "console.error('qa meta console probe')"},
        {"console_errors_before": 0, "console_errors_after": 1},
        ["the collector is empty before the injection",
         "the collector holds the injected message afterwards"],
        "high", console_detector))

    def page_error_detector():
        session = rig.page().open()
        try:
            session.clear()
            session.page.evaluate(
                "() => { setTimeout(() => { throw new Error('qa meta page error'); }, 0); }")
            session.page.wait_for_timeout(250)
            return {
                "actual": {"page_errors": session.errors, "console": session.console},
                "checks": [
                    check("the uncaught-error collector saw the thrown error",
                          any("qa meta page error" in item for item in session.errors),
                          session.errors),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/page_error_detector",
        "The uncaught-error collector records a page error, so an exception thrown "
        "outside a promise chain can be a FAIL.",
        {"injection": "setTimeout(() => { throw new Error('qa meta page error'); }, 0)"},
        {"page_errors": 1},
        ["the collector holds the injected error"],
        "high", page_error_detector))

    def scanner_detects_tokens():
        session = rig.page().open()
        try:
            clean = session.scan()
            session.page.evaluate(
                """() => {
                    document.getElementById('headline-code').textContent = 'undefined';
                    document.getElementById('sheet-window').textContent = 'NaN to NaN';
                    const path = document.querySelector('#chart-series path');
                    if (path !== null) path.setAttribute('d', 'M NaN,NaN L NaN,NaN');
                }""")
            dirty = session.scan()
            return {
                "actual": {"clean": {k: clean[k] for k in
                                     ("undefined_hits", "nan_hits", "nan_attrs")},
                           "dirty": {k: dirty[k] for k in
                                     ("undefined_hits", "nan_hits", "nan_attrs")}},
                "checks": [
                    check("the unmodified page scans clean",
                          clean["undefined_hits"] == 0 and clean["nan_hits"] == 0
                          and clean["nan_attrs"] == 0, clean),
                    check("the scan finds an injected 'undefined'", dirty["undefined_hits"] >= 1,
                          dirty["undefined_hits"]),
                    check("the scan finds an injected 'NaN' text", dirty["nan_hits"] >= 2,
                          dirty["nan_hits"]),
                    check("the scan finds a NaN in an SVG coordinate",
                          dirty["nan_attrs"] >= 1, dirty["nan_attrs"]),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/undefined_nan_scanner",
        "The undefined/NaN scan is silent on a clean page and finds an injected "
        "'undefined', an injected 'NaN' and a NaN inside an SVG path.",
        {"injection": "headline-code='undefined', sheet-window='NaN to NaN', one path d='M NaN,NaN'"},
        {"clean_hits": 0, "undefined_hits": ">=1", "nan_hits": ">=2", "nan_attrs": ">=1"},
        ["a clean page scans clean", "each injected token is found"],
        "high", scanner_detects_tokens))

    def section_check_detects_blank():
        session = rig.page().open()
        try:
            state = session.render_state()
            scan = session.scan()
            before = section_verdicts(scan, state)
            session.page.evaluate(
                """() => {
                    document.getElementById('history-rows').replaceChildren();
                    document.getElementById('waterfall-list').replaceChildren();
                }""")
            after = section_verdicts(session.scan(), session.render_state())
            return {
                "actual": {"before": before, "after": after},
                "checks": [
                    check("the untouched page renders every section",
                          all(ok for _, ok, _ in before),
                          [name for name, ok, _ in before if not ok]),
                    check("the section check reports the emptied Why panel",
                          not dict((name, ok) for name, ok, _ in after)["why"], after),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/section_render_check",
        "The per-section render check passes a page that rendered every section and "
        "reports the section whose data anchors were emptied.",
        {"injection": "empty #history-rows and #waterfall-list"},
        {"before": "all six render", "after": "why is reported as not rendered"},
        ["all six sections render before the injection",
         "the emptied section is reported afterwards"],
        "high", section_check_detects_blank))

    def mutation_reaches_the_page():
        session = rig.page().open()
        try:
            baseline = session.wire.body
            session.wire.reset(apply_mutation(baseline, "brief.en", "string"))
            session.clear()
            session.trigger()
            seen = session.render_state()["brief_en"]
            return {
                "actual": {"brief_en": seen},
                "checks": [
                    check("the page shows the mutated brief, so the route really "
                          "delivers the mutated body", seen == "not-a-number", seen),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/mutation_reaches_the_page",
        "A mutation of brief.en reaches the renderer and is what the page displays, "
        "so a mutation probe cannot pass because the mutation never arrived.",
        {"mutation": {"path": "brief.en", "op": "string", "value": "not-a-number"}},
        {"brief_en": "not-a-number"},
        ["the rendered brief equals the mutated value"],
        "high", mutation_reaches_the_page))

    def refusal_path_is_reachable():
        session = rig.page().open()
        try:
            baseline = session.wire.body
            good = session.render_state()["headline_code"]
            session.wire.reset(apply_mutation(baseline, "v", "unknown_enum"))
            session.clear()
            session.trigger()
            state = session.render_state()
            scan = session.scan()
            return {
                "actual": {"before": good, "after_status": state["run_status"],
                           "headline": state["headline_code"],
                           "console": session.console_errors()},
                "checks": [
                    check("the status line states the refusal",
                          "UNAVAILABLE" in (state["run_status"] or ""), state["run_status"]),
                    check("the previous result stays on screen",
                          state["headline_code"] == good, state["headline_code"]),
                    check("no console error is raised by the refusal",
                          not session.console_errors(), session.console_errors()),
                    check("no 'undefined' is printed by the refusal",
                          scan["undefined_hits"] == 0, scan["undefined_hits"]),
                ],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/refusal_path_reachable",
        "A result the client refuses (v is not 1) is reported in the status line, "
        "leaves the previous result on screen, and raises nothing.",
        {"mutation": {"path": "v", "op": "unknown_enum"}},
        {"run_status": "contains UNAVAILABLE", "headline": "unchanged",
         "console_errors": 0},
        ["the refusal is stated", "the last good result stays", "nothing is thrown"],
        "high", refusal_path_is_reachable))

    def judge_is_not_always_red():
        session = rig.page().open()
        try:
            outcome = judge(session)
            return {
                "actual": {"checks": outcome["checks"]},
                "checks": [check("the untouched baseline passes every judge check",
                                 all(item["ok"] for item in outcome["checks"]),
                                 [item for item in outcome["checks"] if not item["ok"]])],
            }
        finally:
            session.close()

    out.append(Spec(
        "meta/judge_on_a_clean_page",
        "The judge passes the untouched page, so a red judge elsewhere is evidence "
        "about the mutation and not about the judge.",
        {"page": "baseline result rendered"},
        {"judge": "all checks hold"},
        ["every judge check holds on the clean page"],
        "high", judge_is_not_always_red))

    return out
