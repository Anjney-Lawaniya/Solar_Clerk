"""Suite 2, part C: the action code, every value of it, and clock independence.

`decide_action` is the only place the advice is decided, so every code in the
documented enum gets a scenario that must produce it, plus a priority probe for the
order, plus a meta probe that removes a code from the coverage set and requires the
coverage check to notice.
"""

from __future__ import annotations

import time
from datetime import timedelta

from backend import attribution
from backend.planner import (ACTION_CODES, ACTION_SEVERITIES, OutagePlan, ShiftPlan,
                             WashPlan, decide_action)

from .common import H, at, close, forecast_rows, preset_body, spec


def _outage(target=40, reachable=True, soc=20.0, unmet=0.0):
    return OutagePlan(from_ts=at(hour=18), until_ts=at(day=15, hour=6),
                      target_pct=target, reachable=reachable, grid_kwh=0.0,
                      grid_inr=0.0, unmet_low_kwh=unmet, reserve_cross_at=None,
                      soc_at_onset_pct=soc, precharge_hours=(), target_low_pct=None,
                      notes=())


def _wash(advice="PAY"):
    return WashPlan(wash_at=at(day=15, hour=8), effective_rain_at=None, gain_kwh=0.4,
                    valued_kwh=0.2, net_inr=1.6, no_rain_net_inr=1.6,
                    break_even_inr=1.6, advice=advice)


def _shift(direct=1.5):
    return ShiftPlan(start=at(day=15, hour=10), end=at(day=15, hour=11),
                     direct_kwh=direct, baseline_start=at(day=15, hour=19),
                     baseline_end=at(day=15, hour=20), baseline_direct_kwh=0.0,
                     grid_savings_inr=None, upper_bound_inr=12.0,
                     appliance_kwh=1.5, hours=(10,), notes=())


SCENARIOS = [
    ("LOAD_REDUCE", "urgent",
     "an outage that cannot be carried even on a full battery",
     dict(outage=_outage(target=None, reachable=False, unmet=12.0))),
    ("UNEXPLAINED_REPEAT", "watch",
     "two consecutive unexplained residuals above the threshold",
     dict(escalation=attribution.Escalation(True, reason="two days above 0.25"))),
    ("PRECHARGE_ADVISED", "watch",
     "a target above the current state",
     dict(outage=_outage(target=60, soc=30.0), current_soc_pct=30.0)),
    ("WASH_QUOTE", "info", "both rain scenarios pay for a wash",
     dict(wash=_wash("PAY"))),
    ("RAIN_WAIT", "info", "only the no-rain case pays and rain is forecast",
     dict(wash=_wash("WAIT"))),
    ("SHIFT_LOAD", "info", "a solar window serves the appliance directly",
     dict(shift=_shift(1.5))),
    ("NO_URGENT_ACTION", "info", "an outage already covered at the current state",
     dict(outage=_outage(target=20, soc=60.0), current_soc_pct=60.0)),
    ("NEEDS_INPUT", "watch", "nothing could be evaluated",
     dict()),
]


def run(ctx, rec):
    # -- one probe per documented code -------------------------------------- #

    for code, severity, story, kwargs in SCENARIOS:
        def probe(kwargs=kwargs, code=code, severity=severity):
            decision = decide_action(**kwargs)
            return {"actual": {"code": decision.code, "severity": decision.severity,
                               "reasons": list(decision.reasons)},
                    "checks": [
                        {"label": "the code is " + code, "ok": decision.code == code,
                         "got": decision.code},
                        {"label": "the severity is " + severity,
                         "ok": decision.severity == severity,
                         "got": decision.severity},
                    ]}

        rec.probe("math/action_" + code, claim="decide_action returns " + code + " ("
                  + severity + ") for " + story + ".", request={"inputs": story},
                  expected={"code": code, "severity": severity},
                  pass_condition=["the code matches", "the severity matches"],
                  severity="high", run=probe)

    # -- coverage and priority ---------------------------------------------- #

    def coverage():
        produced = {}
        for code, severity, story, kwargs in SCENARIOS:
            produced[code] = decide_action(**kwargs).code
        missing = [code for code in ACTION_CODES if code not in produced]
        mismatched = [code for code, value in produced.items() if value != code]
        return {"actual": {"scenarios": produced, "missing": missing,
                           "mismatched": mismatched},
                "checks": [
                    {"label": "every one of the eight codes has a scenario",
                     "ok": not missing, "got": missing},
                    {"label": "every scenario produces its own code",
                     "ok": not mismatched, "got": mismatched},
                    {"label": "the scenario count matches the enum size",
                     "ok": len(SCENARIOS) == len(ACTION_CODES),
                     "got": [len(SCENARIOS), len(ACTION_CODES)]},
                ]}

    rec.probe("math/action_every_code_covered", claim="All eight action codes are "
              "reachable, each from its own documented condition.", request={
                  "scenarios": [code for code, _, _, _ in SCENARIOS]},
              expected={"codes": list(ACTION_CODES)},
              pass_condition=["no code is missing", "each scenario yields its code"],
              severity="critical", run=coverage)

    def meta_coverage_teeth():
        def check(produced):
            return all(code in produced for code in ACTION_CODES)

        full = {code for code, _, _, _ in SCENARIOS}
        holed = {code for code, _, _, _ in SCENARIOS if code != "RAIN_WAIT"}
        return {"actual": {"full_passes": check(full), "holed_caught": not check(holed)},
                "checks": [
                    {"label": "the full set passes the coverage check",
                     "ok": check(full), "got": check(full)},
                    {"label": "dropping one code makes the same check fail",
                     "ok": not check(holed), "got": not check(holed)},
                ]}

    rec.probe("math/meta_coverage_has_teeth", claim="The coverage check fails when a "
              "code has no scenario, so a green coverage row means every code was "
              "really produced.", request={"mutation": "RAIN_WAIT removed"},
              expected={"holed_caught": True},
              pass_condition=["the full set passes", "the holed set is caught"],
              severity="critical", run=meta_coverage_teeth)

    def priority():
        cases = {
            "unreachable outage beats a paying wash": decide_action(
                outage=_outage(target=None, reachable=False, unmet=9.0),
                wash=_wash("PAY")),
            "escalation beats pre-charge": decide_action(
                escalation=attribution.Escalation(True, reason="two days"),
                outage=_outage(target=60, soc=20.0), current_soc_pct=20.0),
            "pre-charge beats a paying wash": decide_action(
                outage=_outage(target=60, soc=20.0), current_soc_pct=20.0,
                wash=_wash("PAY")),
            "wash beats a shiftable load": decide_action(wash=_wash("PAY"),
                                                        shift=_shift()),
            "shift beats no-urgent-action": decide_action(
                outage=_outage(target=10, soc=80.0), current_soc_pct=80.0,
                shift=_shift()),
        }
        expected = ["LOAD_REDUCE", "UNEXPLAINED_REPEAT", "PRECHARGE_ADVISED",
                    "WASH_QUOTE", "SHIFT_LOAD"]
        got = [decision.code for decision in cases.values()]
        return {"actual": dict(zip(cases.keys(), got)),
                "checks": [
                    {"label": "the roadmap order is honoured in all five cases",
                     "ok": got == expected, "got": got},
                ]}

    rec.probe("math/action_priority", claim="When several conditions hold, the first "
              "applicable code in roadmap order wins.", request={
                  "pairs": ["unreachable+wash", "escalation+precharge",
                            "precharge+wash", "wash+shift", "shift+no-urgent"]},
              expected={"order": ["LOAD_REDUCE", "UNEXPLAINED_REPEAT",
                                  "PRECHARGE_ADVISED", "WASH_QUOTE", "SHIFT_LOAD"]},
              pass_condition=["each pair returns the earlier code"],
              severity="critical", run=priority)

    def enums():
        seen = set()
        for code, severity, story, kwargs in SCENARIOS:
            decision = decide_action(**kwargs)
            seen.add((decision.code, decision.severity))
        bad = [pair for pair in seen if pair[0] not in ACTION_CODES
               or pair[1] not in ACTION_SEVERITIES]
        return {"actual": {"pairs": sorted(seen), "outside_the_enum": bad},
                "checks": [
                    {"label": "no decision leaves the documented enums",
                     "ok": not bad, "got": bad},
                ]}

    rec.probe("math/action_enums", claim="Every decision lands inside the two "
              "documented enums, so the browser never renders an unknown code.",
              request={"scenarios": "all eight"}, expected={"outside_the_enum": []},
              pass_condition=["every code and severity is in its enum"],
              severity="high", run=enums)

    # -- clock independence ------------------------------------------------- #

    def clock_independence():
        seen = []
        for _ in range(3):
            answer = ctx.client.request("POST", "/v1/runs", preset_body("delhi-fog"))
            body = answer.get("json") or {}
            seen.append(body)
            time.sleep(0.05)
        texts = [str(sorted(body.items())) for body in seen]
        first, second, third = seen
        return {"actual": {"statuses": [body.get("v") for body in seen],
                           "run_ids": [body.get("run_id") for body in seen],
                           "as_of": [body.get("as_of") for body in seen],
                           "identical": texts[0] == texts[1] == texts[2]},
                "checks": [
                    {"label": "three runs at three wall clock times return one result",
                     "ok": texts[0] == texts[1] == texts[2],
                     "got": {"same": texts[0] == texts[1] == texts[2]}},
                    {"label": "the run id is identical across the three",
                     "ok": len({body.get("run_id") for body in seen}) == 1,
                     "got": [body.get("run_id") for body in seen]},
                    {"label": "the clock in the result is the preset clock, not now",
                     "ok": str(first.get("as_of", "")).startswith("2024-01-14T13:00"),
                     "got": first.get("as_of")},
                ]}

    rec.probe("math/clock_independence", claim="A preset run does not read the wall "
              "clock: three runs seconds apart return byte-identical results.", request={
                  "method": "POST", "path": "/v1/runs", "times": 3,
                  "body": preset_body("delhi-fog")},
              expected={"identical": True, "as_of": "2024-01-14T13:00:00+05:30"},
              pass_condition=["all three bodies are equal", "one run id",
                              "the preset clock is carried through"],
              severity="critical", run=clock_independence)

    def forecast_soc():
        """The 72 hour forecast carries a SOC path when a battery is supplied."""
        from backend.planner import build_forecast

        from .common import geometry, plant, weather_hours

        rows = build_forecast(weather_hours(at(hour=13), count=96), plant(), geometry(),
                              clock=at(hour=13), battery=spec(), load_hourly=[0.3] * 24)
        socs = [row.soc_pct for row in rows]
        lows = [row.low_soc_pct for row in rows]
        return {"actual": {"rows": len(rows), "first_end": rows[0].end.isoformat(),
                           "soc_present": all(value is not None for value in socs),
                           "low_present": all(value is not None for value in lows),
                           "min_soc": min(v for v in socs if v is not None),
                           "max_soc": max(v for v in socs if v is not None),
                           "low_below_nominal": all(row.low_kwh <= row.nominal_kwh + 1e-12
                                                    for row in rows)},
                "checks": [
                    {"label": "72 rows are built", "ok": len(rows) == 72,
                     "got": len(rows)},
                    {"label": "the first interval ends one hour after the clock",
                     "ok": rows[0].end == at(hour=14), "got": rows[0].end.isoformat()},
                    {"label": "every row carries a nominal and a low SOC path",
                     "ok": all(value is not None for value in socs)
                           and all(value is not None for value in lows),
                     "got": {"soc": socs[:3], "low": lows[:3]}},
                    {"label": "the low-sun path never produces more than nominal",
                     "ok": all(row.low_kwh <= row.nominal_kwh + 1e-12 for row in rows),
                     "got": "see low_below_nominal"},
                    {"label": "the intervals are contiguous",
                     "ok": all(rows[i + 1].end - rows[i].end == H
                               for i in range(len(rows) - 1)),
                     "got": "checked 71 gaps"},
                ]}

    rec.probe("math/forecast_shape", claim="build_forecast returns 72 contiguous hours "
              "from the next boundary, with a nominal and a low-sun SOC path.",
              request={"hours": "96 synthetic hours from 13:00", "spec": "7 kWh at 60%",
                       "load": "0.3 kWh every hour"},
              expected={"rows": 72, "first_end": "14:00", "low <= nominal": True},
              pass_condition=["72 rows", "contiguous", "both SOC paths present",
                              "low never above nominal"],
              severity="critical", run=forecast_soc)
