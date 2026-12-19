"""Suite 5, part C: the page away from the happy path.

Offline, a slow link, a refresh while the request is still in flight, corrupt local
storage, full storage, and a receipt saved while the browser cannot store anything.
Each probe states what the page must still do, and the verdict is decided from what
the page actually rendered afterwards.
"""

from __future__ import annotations

import time

from .browser import Spec, check, flaw, judge

CORRUPT_SCRIPT = """
(() => {
  try {
    localStorage.setItem('solar-clerk.session.v1', '{not json');
    localStorage.setItem('solar-clerk.result.v1', 'undefined');
    localStorage.setItem('solar-clerk.receipts.v1', '[{');
    localStorage.setItem('solar-clerk', '');
  } catch (error) { /* storage may be unavailable, which is also fine */ }
})()
"""

FILL_LOCAL = """
() => {
  const chunk = 'x'.repeat(64 * 1024);
  let written = 0;
  try {
    for (let index = 0; index < 400; index += 1) {
      localStorage.setItem('qa.fill.' + index, chunk);
      written += 1;
    }
  } catch (error) { /* the quota is full, which is the point */ }
  let bytes = 0;
  for (let index = 0; index < localStorage.length; index += 1) {
    bytes += (localStorage.getItem(localStorage.key(index)) || '').length;
  }
  return {writes: written, bytes: bytes};
}
"""

FILL_SESSION = """
() => {
  const chunk = 'x'.repeat(64 * 1024);
  let written = 0;
  try {
    for (let index = 0; index < 400; index += 1) {
      sessionStorage.setItem('qa.fill.' + index, chunk);
      written += 1;
    }
  } catch (error) { /* full */ }
  let hadSession = true;
  try {
    sessionStorage.removeItem('solar-clerk.session.v1');
  } catch (error) { hadSession = false; }
  return {writes: written, had_session_key: hadSession};
}
"""

BLOCK_SESSION = """
(() => {
  const proto = Storage.prototype;
  const original = proto.setItem;
  proto.setItem = function (key, value) {
    if (String(key).indexOf('qa.') !== 0) throw new Error('qa: storage is blocked');
    return original.call(this, key, value);
  };
})()
"""


def specs(ctx, rig, baseline):
    out = []

    def offline_render():
        wire = _wire(baseline)
        wire.mode = "abort"
        session = rig.page(wire).open(wait_ms=1200)
        try:
            outcome = judge(session)
            state = session.render_state()
            outcome["checks"] += [
                check("the offline banner is shown", state["offline_visible"], None),
                check("the provenance badge says the run is an offline replay",
                      state["run_badge"] == "Offline replay", state["run_badge"]),
                check("the result on screen is the bundled replay, which is a real run",
                      (state["run_caption"] or "").startswith("Recorded"), state["run_caption"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "env/offline_shows_the_saved_result",
        "With every /v1 call failing, the page shows the bundled replay behind the "
        "offline banner, labelled Offline replay, with every section rendered.",
        {"wire": "every /v1 request aborted"},
        {"offline_banner": True, "run_badge": "Offline replay", "sections": "all six render"},
        ["the banner is shown", "the badge says Offline replay",
         "all six sections render from the replay", "no console error"],
        "critical", offline_render))

    def offline_retry():
        wire = _wire(baseline)
        wire.mode = "abort"
        session = rig.page(wire).open(wait_ms=1200)
        try:
            before = session.render_state()
            wire.mode = "json"
            session.clear()
            try:
                with session.page.expect_response("**/v1/runs", timeout=15000):
                    session.page.click("#offline-retry")
            except Exception:
                pass
            session.page.wait_for_timeout(250)
            after = session.render_state()
            outcome = judge(session)
            outcome["checks"] += [
                check("the page was offline before the retry", before["offline_visible"], None),
                check("the banner is gone after a successful retry",
                      not after["offline_visible"], after["offline_visible"]),
                check("the badge says the run came from the API",
                      after["run_badge"] == "API run", after["run_badge"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "env/offline_retry_recovers",
        "Pressing Try the API again after the API comes back hides the offline banner "
        "and replaces the replay with the API run.",
        {"wire": "aborted, then answering again", "action": "click #offline-retry"},
        {"before": "offline banner shown", "after": "banner hidden, badge API run"},
        ["the banner clears", "the badge changes to API run",
         "all six sections still render", "no console error"],
        "high", offline_retry))

    def slow_network():
        wire = _wire(baseline)
        wire.delay_ms = 350
        started = time.monotonic()
        session = rig.page(wire).open(wait_ms=2600)
        try:
            elapsed = time.monotonic() - started
            outcome = judge(session)
            state = session.render_state()
            outcome["actual"]["first_render_s"] = round(elapsed, 2)
            outcome["actual"]["calls"] = len(session.requests)
            outcome["checks"] += [
                check("the first render completed with a 350 ms delay per call",
                      state["headline_code"] == "Pre-charge advised", state["headline_code"]),
                check("the page did not fall back to the replay for a slow answer",
                      state["run_badge"] == "API run", state["run_badge"]),
            ]
            if elapsed > 12.0:
                outcome["flaws"].append(
                    flaw("a 350 ms per-call delay took %.1fs to first render" % elapsed, True))
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "env/slow_network_still_completes",
        "A 350 ms delay on every API call still produces the API run, not a fallback "
        "and not an error, with every section rendered.",
        {"wire": "350 ms added to every /v1 answer"},
        {"run_badge": "API run", "sections": "all six render"},
        ["the action label is rendered", "the badge says API run",
         "no console error, no undefined, no NaN"],
        "high", slow_network))

    def refresh_mid_flight():
        wire = _wire(baseline)
        wire.mode = "hang"
        session = rig.page(wire).open(wait_ms=900)
        try:
            during = session.render_state()
            wire.mode = "json"
            session.clear()
            session.reload()
            after = session.render_state()
            outcome = judge(session)
            outcome["checks"] += [
                check("the request was still unanswered when the page was refreshed",
                      during["headline_code"] == "No run loaded", during["headline_code"]),
                check("after the refresh the page renders the run",
                      after["headline_code"] == "Pre-charge advised", after["headline_code"]),
                check("no uncaught error from the abandoned request",
                      not session.errors, session.errors),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "env/refresh_mid_flight",
        "Reloading while the first run is still in flight leaves a page that renders "
        "the next answer, with no uncaught error from the abandoned request.",
        {"wire": "first request never answered, then a reload with the API answering"},
        {"during": "No run loaded", "after": "Pre-charge advised", "page_errors": 0},
        ["the page renders after the reload", "no uncaught error",
         "all six sections render"],
        "high", refresh_mid_flight))

    def local_storage_corrupt():
        wire = _wire(baseline)
        session = rig.page(wire)
        session.context.add_init_script(CORRUPT_SCRIPT)
        session.open()
        try:
            outcome = judge(session)
            state = session.render_state()
            keys = session.page.evaluate(
                "() => ({local: Object.keys(localStorage).sort(),"
                " session: Object.keys(sessionStorage).sort()})")
            outcome["actual"]["storage_keys"] = keys
            outcome["checks"] += [
                check("the run renders with a corrupt localStorage",
                      state["headline_code"] == "Pre-charge advised", state["headline_code"]),
                check("the page does not read or write localStorage, so nothing corrupt "
                      "can reach the render",
                      keys["local"] == ["solar-clerk", "solar-clerk.receipts.v1",
                                        "solar-clerk.result.v1", "solar-clerk.session.v1"],
                      keys["local"]),
                check("the session capability lives in sessionStorage",
                      any(key.startswith("solar-clerk.session") for key in keys["session"]),
                      keys["session"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "env/localstorage_corrupt",
        "A corrupt localStorage changes nothing: the page keeps its state in memory "
        "and in sessionStorage, so the run still renders.",
        {"injection": "four corrupt solar-clerk keys in localStorage before load"},
        {"headline": "Pre-charge advised", "localStorage_writes": 0},
        ["the run renders", "localStorage still holds only the injected keys",
         "no console error, no undefined, no NaN"],
        "medium", local_storage_corrupt))

    def local_storage_full_save():
        wire = _wire(baseline)
        wire.evidence_items = [{"record_id": "ev-qa-0001",
                                "recorded_at": "2024-01-14T13:05:00+05:30",
                                "run_id": baseline["run_id"],
                                "weather": "replay", "telemetry": "simulated",
                                "model_rev": baseline["model_rev"],
                                "action_code": baseline["action"]["code"]}]
        session = rig.page(wire).open()
        try:
            filled = session.page.evaluate(FILL_LOCAL)
            session.clear()
            try:
                with session.page.expect_response("**/v1/runs", timeout=15000):
                    session.page.click("#save-receipt")
            except Exception:
                pass
            session.page.wait_for_timeout(300)
            outcome = judge(session)
            state = session.render_state()
            outcome["actual"]["local_storage"] = filled
            outcome["checks"] += [
                check("localStorage really was full", filled["bytes"] > 100000,
                      filled["bytes"]),
                check("the receipt was saved", "Receipt saved" in (state["evidence_status"] or ""),
                      state["evidence_status"]),
                check("the receipt row is in the table", state["evidence_rows"] >= 1,
                      state["evidence_rows"]),
            ]
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "env/localstorage_full_during_save",
        "With localStorage filled to its quota, Save receipt still saves: the receipt "
        "is a server write, and nothing in the save path touches browser storage.",
        {"injection": "localStorage filled until the quota throws", "action": "click #save-receipt"},
        {"evidence_status": "Receipt saved", "evidence_rows": ">=1"},
        ["the storage is full", "the receipt is reported saved", "the row is listed",
         "no console error, no undefined, no NaN"],
        "high", local_storage_full_save))

    def session_storage_full():
        wire = _wire(baseline)
        session = rig.page(wire).open()
        try:
            filled = session.page.evaluate(FILL_SESSION)
            session.clear()
            session.trigger()
            outcome = judge(session, require_render=False)
            state = session.render_state()
            outcome["actual"]["session_storage"] = filled
            outcome["checks"] += [
                check("the session store really was full", filled["writes"] > 0,
                      filled["writes"]),
                check("the failure is stated in the status line",
                      (state["run_status"] or "") != "", state["run_status"]),
                check("the page raises nothing uncaught when the session cannot be stored",
                      not session.errors, session.errors),
            ]
            if state["headline_code"] != "Pre-charge advised":
                outcome["flaws"].append(
                    flaw("with a full sessionStorage no run can be made at all: the page "
                         "reports the storage error and stays on 'No run loaded'", True))
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "env/sessionstorage_full",
        "A full sessionStorage does not crash the page: the session write fails, the "
        "page says so in the status line, and the rendered run stays on screen.",
        {"injection": "sessionStorage filled until the quota throws"},
        {"page_errors": 0, "run_status": "non-empty", "headline": "unchanged"},
        ["the store is full", "no uncaught error", "the status line states the failure",
         "all six sections still render"],
        "high", session_storage_full))

    def session_storage_blocked():
        wire = _wire(baseline)
        session = rig.page(wire)
        session.context.add_init_script(BLOCK_SESSION)
        session.open()
        try:
            outcome = judge(session, require_render=False)
            state = session.render_state()
            outcome["checks"] += [
                check("the failure is stated in the status line",
                      (state["run_status"] or "") != "", state["run_status"]),
                check("the page raises nothing uncaught when storage throws",
                      not session.errors, session.errors),
            ]
            if state["headline_code"] != "Pre-charge advised":
                outcome["flaws"].append(
                    flaw("with sessionStorage writes throwing there is no in-memory "
                         "session fallback, so the page cannot produce any run", True))
            return outcome
        finally:
            session.close()

    out.append(Spec(
        "env/sessionstorage_blocked",
        "With every sessionStorage write throwing, the page states the failure, keeps "
        "its shell, and raises nothing uncaught.",
        {"injection": "Storage.prototype.setItem throws for solar-clerk keys"},
        {"page_errors": 0, "run_status": "non-empty"},
        ["the failure is stated", "no uncaught error", "no undefined, no NaN"],
        "medium", session_storage_blocked))

    return out


def _wire(baseline):
    from .browser import Wire
    return Wire(baseline)
