"""Suite 2, part B: tonight's block, the pre-charge target and the action code.

The window, the target and the action are the three things a judge reads first, so
each one gets hand-computed cases plus the boundary times that used to break: the
evening block where no whole hour is left before the outage.
"""

from __future__ import annotations

from backend.planner import (outage_window, plan_outage, plan_outage_pair,
                             plan_precharge, simulate_battery, _outage_feasible,
                             _slots, decide_action, OutagePlan)

from .common import H, at, close, forecast_rows, slot, slots, spec


def run(ctx, rec):
    # -- the window --------------------------------------------------------- #

    def window_edges():
        cases = {
            "13:00": (at(hour=13), at(hour=18), at(day=15, hour=6)),
            "17:59": (at(hour=17, minute=59), at(hour=18), at(day=15, hour=6)),
            "18:00": (at(hour=18), at(hour=18), at(day=15, hour=6)),
            "20:00": (at(hour=20), at(hour=20), at(day=15, hour=6)),
            "23:00": (at(hour=23), at(hour=23), at(day=15, hour=6)),
            "05:30": (at(day=15, hour=5, minute=30), at(day=15, hour=18),
                      at(day=16, hour=6)),
            "06:00": (at(day=15, hour=6), at(day=15, hour=18), at(day=16, hour=6)),
            "month end": (at(month=1, day=31, hour=20), at(month=1, day=31, hour=20),
                          at(month=2, day=1, hour=6)),
            "year end": (at(month=12, day=31, hour=20), at(month=12, day=31, hour=20),
                         at(year=2025, month=1, day=1, hour=6)),
            "leap day": (at(year=2028, month=2, day=29, hour=20),
                         at(year=2028, month=2, day=29, hour=20),
                         at(year=2028, month=3, day=1, hour=6)),
        }
        rows, checks = {}, []
        for name, (clock, want_from, want_until) in cases.items():
            got_from, got_until = outage_window(clock)
            rows[name] = {"from": got_from.strftime("%Y-%m-%d %H:%M"),
                          "until": got_until.strftime("%Y-%m-%d %H:%M")}
            checks.append({"label": name + " gives the documented block",
                           "ok": got_from == want_from and got_until == want_until,
                           "got": rows[name]})
        return {"actual": rows, "checks": checks}

    rec.probe("math/outage_window_edges", claim="The 18:00 to 06:00 block is computed "
              "correctly at every boundary, including a month end, a year end and a "
              "leap day.", request={"clocks": ["13:00", "17:59", "18:00", "20:00",
                                               "23:00", "05:30", "06:00", "month end",
                                               "year end", "leap day"]},
              expected={"window": "18:00 to 06:00 local, next block before 18:00"},
              pass_condition=["each of the ten clocks gives its documented window"],
              severity="critical", run=window_edges)

    def window_shape():
        clock = at(hour=13)
        start, until = outage_window(clock)
        inside_start, inside_until = outage_window(at(hour=20))
        return {"actual": {"before": [start.strftime("%H:%M"), until.strftime("%H:%M")],
                           "inside": [inside_start.strftime("%H:%M"),
                                      inside_until.strftime("%H:%M")],
                           "hours_before": (until - start).total_seconds() / 3600,
                           "hours_inside": (inside_until - inside_start).total_seconds() / 3600},
                "checks": [
                    {"label": "the whole block is 12 hours",
                     "ok": close((until - start).total_seconds() / 3600, 12.0),
                     "got": (until - start).total_seconds() / 3600},
                    {"label": "inside the block the window starts at the clock, not at "
                              "18:00 tomorrow", "ok": inside_start.hour == 20,
                     "got": inside_start.strftime("%H:%M")},
                    {"label": "the remainder is 10 hours, not 12",
                     "ok": close((inside_until - inside_start).total_seconds() / 3600,
                                 10.0),
                     "got": (inside_until - inside_start).total_seconds() / 3600},
                    {"label": "the window never ends before it starts",
                     "ok": inside_until > inside_start and until > start,
                     "got": [start.isoformat(), until.isoformat()]},
                ]}

    rec.probe("math/outage_window_shape", claim="Before the block the window is twelve "
              "hours; inside it, the window is the remainder and still ends at 06:00.",
              request={"clocks": ["13:00", "20:00"]},
              expected={"before": 12.0, "inside": 10.0},
              pass_condition=["12 hours before the block", "10 hours at 20:00",
                              "no inverted window"],
              severity="high", run=window_shape)

    # -- pre-charge --------------------------------------------------------- #

    def precharge_no_window():
        onset, _ = outage_window(at(hour=20))
        above = plan_precharge(spec(soc_pct=50.0), [], onset, 60)
        below = plan_precharge(spec(soc_pct=50.0), [], onset, 40)
        return {"actual": {"above": {"reachable": above.reachable,
                                     "reason": above.reason,
                                     "grid": above.grid_kwh},
                           "below": {"reachable": below.reachable,
                                     "grid": below.grid_kwh,
                                     "soc": below.soc_at_onset_pct}},
                "checks": [
                    {"label": "a target above the current state with no hour left is "
                              "unreachable, with reason NO_CHARGE_WINDOW",
                     "ok": above.reachable is False
                           and above.reason == "NO_CHARGE_WINDOW",
                     "got": {"reachable": above.reachable, "reason": above.reason}},
                    {"label": "a target at or below the current state is already met",
                     "ok": below.reachable is True and close(below.grid_kwh, 0.0),
                     "got": {"reachable": below.reachable, "grid": below.grid_kwh}},
                    {"label": "nothing is billed for a target already met",
                     "ok": close(below.grid_kwh or 0.0, 0.0), "got": below.grid_kwh},
                ]}

    rec.probe("math/precharge_no_window", claim="With no whole hour before the outage, "
              "a target above the current state is unreachable and a target below it is "
              "already met. This is the evening bug that was fixed tonight.", request={
                  "spec": "7 kWh at 50%, no slots before onset, onset 20:00",
                  "targets": [60, 40]},
              expected={"60%": "unreachable NO_CHARGE_WINDOW", "40%": "reachable, 0 kWh"},
              pass_condition=["above is refused with NO_CHARGE_WINDOW",
                              "below is met with zero grid energy"],
              severity="critical", run=precharge_no_window)

    def precharge_one_hour():
        onset, _ = outage_window(at(hour=17))
        one = [slot(at(hour=16), 0.0, 0.5)]
        plan = plan_precharge(spec(soc_pct=20.0), one, onset, 60)
        # wanted_dc = 7*0.60 = 4.2; baseline ends at the floor 1.4, so shortfall 2.8;
        # 2.8/0.95 = 2.947 AC needed, but one hour at 2 kW holds 2.0.
        return {"actual": {"reachable": plan.reachable, "reason": plan.reason,
                           "charges": plan.charges, "soc": plan.soc_at_onset_pct,
                           "hours": plan.hours},
                "checks": [
                    {"label": "one 2 kW hour cannot lift 20% to 60%",
                     "ok": plan.reachable is False
                           and plan.reason == "TARGET_UNREACHABLE_IN_WINDOW",
                     "got": {"reachable": plan.reachable, "reason": plan.reason}},
                    {"label": "the hour was filled to its 2.0 kWh cap",
                     "ok": plan.charges and close(max(plan.charges), 2.0),
                     "got": plan.charges},
                    {"label": "no grid figure is offered for an unreachable target",
                     "ok": plan.grid_kwh is None, "got": plan.grid_kwh},
                ]}

    rec.probe("math/precharge_one_hour_short", claim="A window that cannot hold the "
              "charge is reported unreachable instead of returning a partial plan.",
              request={"spec": "7 kWh at 20%, target 60%",
                       "slots": "one hour before onset, PV 0, load 0.5"},
              expected={"reachable": False, "reason": "TARGET_UNREACHABLE_IN_WINDOW"},
              pass_condition=["the plan is refused", "the charge cap is respected",
                              "no grid figure is invented"],
              severity="critical", run=precharge_one_hour)

    def precharge_reference():
        onset, _ = outage_window(at(hour=17))
        four = [slot(at(hour=hour), 0.0, 0.5) for hour in (13, 14, 15, 16)]
        plan = plan_precharge(spec(soc_pct=20.0), four, onset, 60)
        # shortfall 4.2 - 1.4 = 2.8 kWh DC; 2.8/0.95 = 2.9473684210526314 AC.
        # Filled last hour first: 16:00 takes 2.0, 15:00 takes 0.9473684210526314.
        return {"actual": {"reachable": plan.reachable, "soc": plan.soc_at_onset_pct,
                           "grid": plan.grid_kwh, "hours": plan.hours,
                           "charges": plan.charges,
                           "baseline_soc": plan.baseline_soc_pct},
                "checks": [
                    {"label": "four hours reach 60%",
                     "ok": plan.reachable is True, "got": plan.reachable},
                    {"label": "the state at onset is 60.0%",
                     "ok": close(plan.soc_at_onset_pct, 60.0, 1e-9),
                     "got": plan.soc_at_onset_pct},
                    {"label": "grid energy is 2.8/0.95 = 2.9473684210526314 kWh",
                     "ok": close(plan.grid_kwh, 2.8 / 0.95, 1e-9), "got": plan.grid_kwh},
                    {"label": "the charge is filled last hour first: 15:00 and 16:00",
                     "ok": plan.hours == (15, 16), "got": plan.hours},
                    {"label": "16:00 takes its 2.0 kWh cap, 15:00 takes the remainder",
                     "ok": close(plan.charges[3], 2.0)
                           and close(plan.charges[2], 2.8 / 0.95 - 2.0, 1e-9),
                     "got": plan.charges},
                    {"label": "the baseline without grid charging stays at the floor",
                     "ok": close(plan.baseline_soc_pct, 20.0), "got": plan.baseline_soc_pct},
                ]}

    rec.probe("math/precharge_reference", claim="Four hours reach a 60% target and the "
              "billed energy is the shortfall divided by the charge efficiency, not an "
              "estimate of it.", request={
                  "spec": "7 kWh at 20%, target 60%, charge 2 kW, eta_c 0.95",
                  "slots": "four hours before onset, PV 0, load 0.5"},
              expected={"soc_at_onset_pct": 60.0, "grid_kwh": 2.9473684210526314,
                        "hours": [15, 16]},
              pass_condition=["the target is met exactly", "the grid figure is the "
                              "shortfall over eta", "the hours are last-first"],
              severity="critical", run=precharge_reference)

    def precharge_monotone():
        onset, _ = outage_window(at(hour=17))
        four = [slot(at(hour=hour), 0.0, 0.5) for hour in (13, 14, 15, 16)]
        rows, reachable_all, monotone_soc, monotone_grid = [], True, True, True
        previous = None
        for target in range(0, 101):
            plan = plan_precharge(spec(soc_pct=20.0), four, onset, target)
            reachable_all = reachable_all and plan.reachable
            if not plan.reachable:
                rows.append({"target": target, "reachable": False})
                continue
            if previous is not None:
                monotone_soc = monotone_soc and plan.soc_at_onset_pct >= previous[0] - 1e-9
                monotone_grid = monotone_grid and (plan.grid_kwh or 0.0) >= previous[1] - 1e-9
            previous = (plan.soc_at_onset_pct, plan.grid_kwh or 0.0)
            if target % 20 == 0:
                rows.append({"target": target, "soc": round(plan.soc_at_onset_pct, 6),
                             "grid": round(plan.grid_kwh or 0.0, 6)})
        return {"actual": {"sampled": rows, "all_reachable": reachable_all},
                "checks": [
                    {"label": "all 101 targets are reachable in a four hour window",
                     "ok": reachable_all, "got": reachable_all},
                    {"label": "the state at onset never falls as the target rises",
                     "ok": monotone_soc, "got": monotone_soc},
                    {"label": "the grid energy never falls as the target rises",
                     "ok": monotone_grid, "got": monotone_grid},
                ]}

    rec.probe("math/precharge_monotone", claim="Across all 101 integer targets, a higher "
              "target never needs less energy and never ends lower.", request={
                  "spec": "7 kWh at 20%", "slots": "four hours before onset",
                  "targets": "0 to 100, every integer"},
              expected={"reachable": "all 101", "monotone": True},
              pass_condition=["every target is reachable in four hours",
                              "SOC and grid energy are non-decreasing in the target"],
              severity="critical", run=precharge_monotone)

    def precharge_grid_disabled():
        onset, _ = outage_window(at(hour=17))
        four = [slot(at(hour=hour), 0.0, 0.0) for hour in (13, 14, 15, 16)]
        plan = plan_precharge(spec(soc_pct=20.0, grid_charge_allowed=False),
                              four, onset, 60)
        return {"actual": {"reachable": plan.reachable, "reason": plan.reason,
                           "grid": plan.grid_kwh, "soc": plan.soc_at_onset_pct},
                "checks": [
                    {"label": "with grid charging disabled the target is unreachable",
                     "ok": plan.reachable is False, "got": plan.reachable},
                    {"label": "the reason names the disabled setting",
                     "ok": plan.reason == "GRID_CHARGE_DISABLED", "got": plan.reason},
                    {"label": "no grid energy is claimed", "ok": plan.grid_kwh is None,
                     "got": plan.grid_kwh},
                ]}

    rec.probe("math/precharge_grid_disabled", claim="A battery that may not charge "
              "from the grid never pretends it can reach a higher target.", request={
                  "spec": "7 kWh at 20%, grid_charge_allowed false",
                  "slots": "four hours, PV 0, load 0"},
              expected={"reachable": False, "reason": "GRID_CHARGE_DISABLED"},
              pass_condition=["unreachable", "the reason names the setting",
                              "no grid figure"],
              severity="high", run=precharge_grid_disabled)

    # -- the outage plan ---------------------------------------------------- #

    def outage_lowest_target():
        clock = at(hour=13)
        rows = forecast_rows(clock)
        plan = plan_outage(rows, spec(soc_pct=60.0), [0.3] * 24, clock=clock,
                           tariff_inr_kwh=8.0)
        # The battery already carries the block from 60%, so the lowest feasible
        # integer target is 0 and no pre-charge hour is needed.
        return {"actual": {"target": plan.target_pct, "reachable": plan.reachable,
                           "grid": plan.grid_kwh, "inr": plan.grid_inr,
                           "soc_onset": plan.soc_at_onset_pct,
                           "hours": plan.precharge_hours,
                           "from": plan.from_ts.strftime("%H:%M"),
                           "until": plan.until_ts.strftime("%H:%M")},
                "checks": [
                    {"label": "the lowest feasible target is 0",
                     "ok": plan.target_pct == 0, "got": plan.target_pct},
                    {"label": "the plan is reachable", "ok": plan.reachable is True,
                     "got": plan.reachable},
                    {"label": "no pre-charge hour is needed",
                     "ok": plan.precharge_hours == (), "got": plan.precharge_hours},
                    {"label": "no grid energy is billed",
                     "ok": close(plan.grid_kwh, 0.0), "got": plan.grid_kwh},
                    {"label": "zero grid energy costs zero rupees",
                     "ok": close(plan.grid_inr, 0.0), "got": plan.grid_inr},
                    {"label": "the window is tonight's block",
                     "ok": plan.from_ts.strftime("%H:%M") == "18:00"
                           and plan.until_ts.strftime("%H:%M") == "06:00",
                     "got": [plan.from_ts.strftime("%H:%M"),
                             plan.until_ts.strftime("%H:%M")]},
                ]}

    rec.probe("math/outage_lowest_target", claim="A battery that can already carry the "
              "block gets target 0 and no pre-charge, which is the honest minimum.",
              request={"spec": "7 kWh at 60%", "load": "0.3 kWh every hour",
                       "clock": "13:00", "rows": "72 synthetic hours"},
              expected={"target_pct": 0, "grid_kwh": 0.0, "grid_inr": 0.0},
              pass_condition=["target 0", "reachable", "no hours", "no cost"],
              severity="critical", run=outage_lowest_target)

    def outage_evening_regression():
        clock = at(hour=20)
        plan = plan_outage(forecast_rows(clock), spec(soc_pct=90.0), [0.2] * 24,
                           clock=clock, tariff_inr_kwh=8.0)
        return {"actual": {"target": plan.target_pct, "reachable": plan.reachable,
                           "soc_onset": plan.soc_at_onset_pct,
                           "from": plan.from_ts.strftime("%H:%M"),
                           "until": plan.until_ts.strftime("%H:%M")},
                "checks": [
                    {"label": "an evening run still reports a target",
                     "ok": plan.target_pct is not None, "got": plan.target_pct},
                    {"label": "the plan is reachable at 90%",
                     "ok": plan.reachable is True, "got": plan.reachable},
                    {"label": "the state at onset is the current state, 90%",
                     "ok": close(plan.soc_at_onset_pct, 90.0), "got": plan.soc_at_onset_pct},
                    {"label": "the window starts at the clock, 20:00",
                     "ok": plan.from_ts.strftime("%H:%M") == "20:00",
                     "got": plan.from_ts.strftime("%H:%M")},
                ]}

    rec.probe("math/outage_evening_regression", claim="At 20:00, with no whole hour "
              "left before the outage, the planner still reports a reachable target. "
              "Before the fix this answered 'unreachable' for every battery.", request={
                  "spec": "7 kWh at 90%", "load": "0.2 kWh every hour",
                  "clock": "20:00"},
              expected={"target_pct": "not null", "reachable": True,
                        "from": "20:00"},
              pass_condition=["a target is reported", "the plan is reachable",
                              "the window starts at the clock"],
              severity="critical", run=outage_evening_regression)

    def outage_unreachable():
        clock = at(hour=13)
        plan = plan_outage(forecast_rows(clock), spec(), [3.0] * 24, clock=clock,
                           tariff_inr_kwh=8.0)
        action = decide_action(outage=plan)
        return {"actual": {"target": plan.target_pct, "reachable": plan.reachable,
                           "unmet_low": plan.unmet_low_kwh, "notes": list(plan.notes),
                           "action": action.code, "severity": action.severity},
                "checks": [
                    {"label": "a load the block cannot carry has no target",
                     "ok": plan.target_pct is None, "got": plan.target_pct},
                    {"label": "the plan says unreachable", "ok": plan.reachable is False,
                     "got": plan.reachable},
                    {"label": "the shortfall is reported with a full battery",
                     "ok": plan.unmet_low_kwh > 0.0, "got": plan.unmet_low_kwh},
                    {"label": "the notes say what to do",
                     "ok": any("reduce load" in note for note in plan.notes),
                     "got": list(plan.notes)},
                    {"label": "the action is LOAD_REDUCE urgent",
                     "ok": action.code == "LOAD_REDUCE" and action.severity == "urgent",
                     "got": [action.code, action.severity]},
                ]}

    rec.probe("math/outage_unreachable", claim="A block that cannot be carried even on "
              "a full battery reports the shortfall and asks for a load reduction.",
              request={"spec": "7 kWh at 60%", "load": "3.0 kWh every hour",
                       "clock": "13:00"},
              expected={"target_pct": None, "reachable": False, "action": "LOAD_REDUCE"},
              pass_condition=["no target", "a positive shortfall", "LOAD_REDUCE urgent"],
              severity="critical", run=outage_unreachable)

    def outage_tariff():
        clock = at(hour=13)
        rows = forecast_rows(clock)
        heavy = spec(soc_pct=20.0)
        no_tariff = plan_outage(rows, heavy, [0.3] * 24, clock=clock,
                                tariff_inr_kwh=None)
        priced = plan_outage(rows, heavy, [0.3] * 24, clock=clock,
                             tariff_inr_kwh=8.0)
        return {"actual": {"no_tariff": {"grid": no_tariff.grid_kwh,
                                         "inr": no_tariff.grid_inr,
                                         "target": no_tariff.target_pct},
                           "priced": {"grid": priced.grid_kwh, "inr": priced.grid_inr,
                                      "target": priced.target_pct}},
                "checks": [
                    {"label": "no tariff means no rupee figure, never zero",
                     "ok": no_tariff.grid_inr is None, "got": no_tariff.grid_inr},
                    {"label": "the energy figure still exists",
                     "ok": no_tariff.grid_kwh is not None, "got": no_tariff.grid_kwh},
                    {"label": "a tariff multiplies the energy exactly",
                     "ok": close(priced.grid_inr, (priced.grid_kwh or 0.0) * 8.0, 1e-9),
                     "got": {"inr": priced.grid_inr, "kwh": priced.grid_kwh}},
                    {"label": "the tariff does not change the physical target",
                     "ok": no_tariff.target_pct == priced.target_pct,
                     "got": [no_tariff.target_pct, priced.target_pct]},
                ]}

    rec.probe("math/outage_tariff", claim="Rupees are energy times tariff, and an "
              "absent tariff is null rather than zero.", request={
                  "spec": "7 kWh at 20%", "tariffs": [None, 8.0], "clock": "13:00"},
              expected={"no tariff": None, "tariff 8": "grid_kwh * 8"},
              pass_condition=["null rupees without a tariff", "exact multiplication",
                              "the target is unchanged by pricing"],
              severity="high", run=outage_tariff)

    def outage_pair():
        clock = at(hour=13)
        rows = forecast_rows(clock)
        nominal = plan_outage(rows, spec(), [0.3] * 24, clock=clock,
                              tariff_inr_kwh=8.0, low_sun=False)
        low = plan_outage(rows, spec(), [0.3] * 24, clock=clock,
                          tariff_inr_kwh=8.0, low_sun=True)
        pair = plan_outage_pair(rows, spec(), [0.3] * 24, clock=clock,
                                tariff_inr_kwh=8.0)
        return {"actual": {"nominal": nominal.target_pct, "low": low.target_pct,
                           "pair": pair.target_pct,
                           "pair_low": pair.target_low_pct,
                           "notes": list(pair.notes)},
                "checks": [
                    {"label": "the pair target is not below the nominal target",
                     "ok": pair.target_pct >= (nominal.target_pct or 0),
                     "got": [pair.target_pct, nominal.target_pct]},
                    {"label": "the pair target is not below the low-sun target",
                     "ok": pair.target_pct >= (low.target_pct or 0),
                     "got": [pair.target_pct, low.target_pct]},
                    {"label": "the low-sun target is reported separately",
                     "ok": pair.target_low_pct == low.target_pct,
                     "got": [pair.target_low_pct, low.target_pct]},
                ]}

    rec.probe("math/outage_pair", claim="The reported target is the higher of the "
              "nominal and low-sun feasible targets, and the low-sun figure is kept "
              "beside it.", request={"spec": "7 kWh at 60%", "clock": "13:00",
                                     "load": "0.3 kWh every hour"},
              expected={"pair": "max(nominal, low)", "target_low_pct": "low target"},
              pass_condition=["the pair target is at least both",
                              "the low target is reported"],
              severity="high", run=outage_pair)

    def meta_evening_has_teeth():
        """The evening regression must fail against the pre-fix behaviour."""
        def broken_outage(rows, spec_, load, *, clock, tariff_inr_kwh=None):
            onset, until = outage_window(clock)
            return OutagePlan(from_ts=onset, until_ts=until, target_pct=None,
                              reachable=False, grid_kwh=None, grid_inr=None,
                              unmet_low_kwh=0.0, reserve_cross_at=None,
                              soc_at_onset_pct=None, precharge_hours=(),
                              target_low_pct=None,
                              notes=("no whole hour left before the outage",))

        def check(planner):
            plan = planner(forecast_rows(at(hour=20)), spec(soc_pct=90.0),
                           [0.2] * 24, clock=at(hour=20))
            return plan.target_pct is not None and plan.reachable

        caught = not check(broken_outage)
        honest = check(plan_outage)
        return {"actual": {"mutant_caught": caught, "real_passes": honest},
                "checks": [
                    {"label": "the real planner passes the evening check",
                     "ok": honest, "got": honest},
                    {"label": "the pre-fix behaviour fails the same check",
                     "ok": caught, "got": caught},
                ]}

    rec.probe("math/meta_evening_has_teeth", claim="The evening regression probe fails "
              "against the pre-fix answer, so it would have caught that bug.", request={
                  "mutation": "the planner returns unreachable with no target"},
              expected={"mutant_caught": True},
              pass_condition=["the mutant is caught", "the real planner passes"],
              severity="critical", run=meta_evening_has_teeth)
