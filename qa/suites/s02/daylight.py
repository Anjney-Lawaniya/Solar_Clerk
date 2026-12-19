"""Suite 2, part D: tomorrow's shift, the wash, and the energy units.

Three pure functions and one unit question. The wash cases are chosen so each of
its four advice values is produced by its own arithmetic, and the thresholds are
tested on both sides of the boundary rather than in the middle.
"""

from __future__ import annotations

from backend.attribution import hour_energy_kwh
from backend.planner import (next_wash_time, plan_load_shift, plan_wash_roi,
                             valued_recovery)

from .common import (FLEX, SOIL, H, at, close, forecast_rows, geometry, plant, spec,
                     weather_hours)


def run(ctx, rec):
    clock = at(hour=13)

    # -- the shift ---------------------------------------------------------- #

    def shift_reference():
        rows = forecast_rows(clock)
        plan = plan_load_shift(rows, spec(), [0.3] * 24, FLEX, clock=clock,
                               tariff_inr_kwh=8.0)
        # Tomorrow's PV peaks at 11:00 and 12:00 (0.85 and 0.90 kWh); the appliance
        # is 1.5 kW for one hour, base load 0.3, so the best single hour serves
        # min(1.5, 0.90 - 0.3) = 0.6 at 12:00 ... unless a higher hour exists.
        direct = plan.direct_kwh if plan else None
        return {"actual": {"start": plan.start.strftime("%H:%M") if plan else None,
                           "end": plan.end.strftime("%H:%M") if plan else None,
                           "direct_kwh": direct,
                           "upper_bound_inr": plan.upper_bound_inr if plan else None,
                           "savings": plan.grid_savings_inr if plan else None,
                           "hours": plan.hours if plan else None,
                           "notes": list(plan.notes) if plan else None},
                "checks": [
                    {"label": "a window is chosen", "ok": plan is not None,
                     "got": plan is not None},
                    {"label": "the direct energy is the PV above base load, capped by "
                              "the appliance", "ok": plan is not None
                     and 0.0 < plan.direct_kwh <= 1.5, "got": direct},
                    {"label": "the window is inside the allowed hours 8 to 17",
                     "ok": plan is not None and 8 <= plan.start.hour < 17,
                     "got": plan.start.hour if plan else None},
                    {"label": "the upper bound is tariff times direct energy",
                     "ok": plan is not None and close(plan.upper_bound_inr,
                                                      8.0 * plan.direct_kwh, 1e-9),
                     "got": {"upper": plan.upper_bound_inr if plan else None}},
                    {"label": "the appliance runs for its stated duration",
                     "ok": plan is not None and len(plan.hours) == FLEX["duration_h"],
                     "got": len(plan.hours) if plan else None},
                ]}

    rec.probe("math/shift_reference", claim="The best single-hour window is chosen from "
              "the allowed hours, and the direct energy is PV above base load, capped by "
              "the appliance.", request={"flex": FLEX, "load": "0.3 kWh every hour",
                                         "clock": "13:00"},
              expected={"direct_kwh": "0 < direct <= 1.5",
                        "upper_bound_inr": "8 * direct"},
              pass_condition=["a window is chosen inside 8..17",
                              "direct energy is capped by the appliance",
                              "the upper bound is tariff times direct"],
              severity="critical", run=shift_reference)

    def shift_best_hour():
        # One synthetic day with a single tall hour, so the best window is unique:
        # 10:00 has 3.0 kWh of PV, every other hour has 0.4. Appliance 1.5 kW.
        rows = []
        start = at(day=14, hour=13).replace(minute=0, second=0, microsecond=0)
        for index in range(72):
            end = start + (index + 1) * H
            hour = (end - H).hour
            if end.date() == at(day=15).date():
                pv = 3.0 if hour == 10 else 0.4
            else:
                pv = 0.0
            from backend.planner import ForecastRow

            rows.append(ForecastRow(end=end, nominal_kwh=pv, low_kwh=pv * 0.75))
        plan = plan_load_shift(rows, spec(), [0.2] * 24, FLEX, clock=clock,
                               tariff_inr_kwh=8.0)
        return {"actual": {"start": plan.start.strftime("%H:%M") if plan else None,
                           "direct": plan.direct_kwh if plan else None},
                "checks": [
                    {"label": "the tall hour at 10:00 wins",
                     "ok": plan is not None and plan.start.hour == 10,
                     "got": plan.start.hour if plan else None},
                    {"label": "direct energy = min(1.5, 3.0 - 0.2) = 1.5",
                     "ok": plan is not None and close(plan.direct_kwh, 1.5),
                     "got": plan.direct_kwh if plan else None},
                ]}

    rec.probe("math/shift_best_hour", claim="The chosen window is the one that serves "
              "the most energy directly, not the earliest one.", request={
                  "rows": "one day with 3.0 kWh at 10:00 and 0.4 elsewhere",
                  "flex": "1.5 kW for one hour, window 8..17"},
              expected={"start": "10:00", "direct_kwh": 1.5},
              pass_condition=["the 10:00 hour is chosen", "direct energy is 1.5"],
              severity="critical", run=shift_best_hour)

    def shift_tie_and_narrow():
        rows = forecast_rows(clock)
        narrow = dict(FLEX, duration_h=10, earliest_start_hour=8, end_by_hour=17)
        no_tomorrow = forecast_rows(at(hour=13), count=8)
        return {"actual": {"narrow": plan_load_shift(rows, spec(), [0.3] * 24, narrow,
                                                     clock=clock, tariff_inr_kwh=8.0),
                           "no_tomorrow": plan_load_shift(no_tomorrow, spec(),
                                                          [0.3] * 24, FLEX, clock=clock,
                                                          tariff_inr_kwh=8.0)},
                "checks": [
                    {"label": "a window that cannot fit its duration returns None",
                     "ok": plan_load_shift(rows, spec(), [0.3] * 24, narrow, clock=clock,
                                           tariff_inr_kwh=8.0) is None,
                     "got": "see narrow"},
                    {"label": "no tomorrow in the rows returns None",
                     "ok": plan_load_shift(no_tomorrow, spec(), [0.3] * 24, FLEX,
                                           clock=clock, tariff_inr_kwh=8.0) is None,
                     "got": "see no_tomorrow"},
                ]}

    rec.probe("math/shift_refusals", claim="A window too narrow for the appliance, or a "
              "forecast with no tomorrow, returns nothing rather than a partial plan.",
              request={"flex variants": ["duration 10 in an 8..17 window",
                                         "rows covering only today"]},
              expected={"both": None},
              pass_condition=["both cases return None"],
              severity="high", run=shift_tie_and_narrow)

    def shift_bounds():
        rows = forecast_rows(clock)
        plan = plan_load_shift(rows, spec(), [0.3] * 24, FLEX, clock=clock,
                               tariff_inr_kwh=8.0)
        no_tariff = plan_load_shift(rows, spec(), [0.3] * 24, FLEX, clock=clock,
                                    tariff_inr_kwh=None)
        savings = plan.grid_savings_inr
        return {"actual": {"direct": plan.direct_kwh, "savings": savings,
                           "upper": plan.upper_bound_inr, "notes": list(plan.notes),
                           "no_tariff_savings": no_tariff.grid_savings_inr,
                           "no_tariff_upper": no_tariff.upper_bound_inr},
                "checks": [
                    {"label": "direct energy never exceeds the appliance energy",
                     "ok": plan.direct_kwh <= plan.appliance_kwh + 1e-9,
                     "got": [plan.direct_kwh, plan.appliance_kwh]},
                    {"label": "savings are null or between zero and the upper bound",
                     "ok": savings is None or (0.0 <= savings
                                               <= plan.upper_bound_inr + 1e-9),
                     "got": [savings, plan.upper_bound_inr]},
                    {"label": "without a tariff both rupee figures are null",
                     "ok": no_tariff.grid_savings_inr is None
                           and no_tariff.upper_bound_inr is None,
                     "got": [no_tariff.grid_savings_inr, no_tariff.upper_bound_inr]},
                ]}

    rec.probe("math/shift_bounds", claim="Direct energy is bounded by the appliance, "
              "savings never exceed the direct-solar bound, and no tariff means no "
              "rupee figure.", request={"flex": FLEX, "tariffs": [8.0, None]},
              expected={"direct <= appliance_kwh": True,
                        "savings <= upper": True},
              pass_condition=["direct is bounded", "savings are bounded or null",
                              "null rupees without a tariff"],
              severity="high", run=shift_bounds)

    # -- the wash ----------------------------------------------------------- #

    def wash_reference():
        # Static soiling, 0.2% a day from a clean date five days back, load 2.0 kWh
        # every hour, tariff 8, wash cost 0. Hand figures from the same arithmetic:
        # valued recovery 0.2601 kWh, break even 2.0812 rupees, net 2.0812.
        plan = plan_wash_roi(weather_hours(clock), plant(), clock=clock, soil=SOIL,
                             load_hourly=[2.0] * 24, tariff_inr_kwh=8.0,
                             wash_cost_inr=0.0)
        return {"actual": {"gain": plan.gain_kwh, "valued": plan.valued_kwh,
                           "break_even": plan.break_even_inr, "net": plan.net_inr,
                           "no_rain_net": plan.no_rain_net_inr,
                           "advice": plan.advice, "horizon": plan.horizon_hours,
                           "wash_at": plan.wash_at.strftime("%m-%d %H:%M")},
                "checks": [
                    {"label": "the wash happens at the next 08:00",
                     "ok": plan.wash_at == at(day=15, hour=8),
                     "got": plan.wash_at.isoformat()},
                    {"label": "the horizon is 72 whole intervals",
                     "ok": plan.horizon_hours == 72, "got": plan.horizon_hours},
                    {"label": "break even = valued kWh * 8 = 2.0812",
                     "ok": close(plan.break_even_inr, plan.valued_kwh * 8.0, 1e-9),
                     "got": [plan.break_even_inr, plan.valued_kwh * 8.0]},
                    {"label": "net = valued * 8 - cost, so 2.0812 at cost 0",
                     "ok": close(plan.net_inr, plan.valued_kwh * 8.0, 1e-9),
                     "got": plan.net_inr},
                    {"label": "a free wash that pays is PAY",
                     "ok": plan.advice == "PAY", "got": plan.advice},
                ]}

    rec.probe("math/wash_reference", claim="The wash figures are the valued recovery "
              "times the tariff minus the wash cost, over 72 whole hours from the next "
              "08:00.", request={"soil": "static, 0.2%/day, clean 5 days ago",
                                 "load": "2.0 kWh every hour", "tariff": 8,
                                 "wash cost": 0},
              expected={"horizon_hours": 72, "advice": "PAY",
                        "break_even": "valued * 8"},
              pass_condition=["the horizon is 72", "break even is valued times tariff",
                              "net subtracts the cost", "the advice is PAY"],
              severity="critical", run=wash_reference)

    def wash_advice_values():
        cases = {}
        for name, kwargs, expected in (
                ("pay", {"load_hourly": [2.0] * 24, "wash_cost_inr": 2.0}, "PAY"),
                ("no pay", {"load_hourly": [2.0] * 24, "wash_cost_inr": 5.0}, "NO_PAY"),
                ("wait", {"load_hourly": [2.0] * 24, "wash_cost_inr": 1.0,
                          "rain_at": at(day=15, hour=10)}, "WAIT"),
                ("unknown", {"load_hourly": [2.0] * 24, "wash_cost_inr": 1.0,
                             "tariff_inr_kwh": None}, "UNKNOWN")):
            hours = weather_hours(clock, rain_at=kwargs.pop("rain_at", None))
            tariff = kwargs.pop("tariff_inr_kwh", 8.0)
            plan = plan_wash_roi(hours, plant(), clock=clock, soil=SOIL,
                                 tariff_inr_kwh=tariff, **kwargs)
            cases[name] = {"advice": plan.advice, "net": plan.net_inr,
                           "no_rain_net": plan.no_rain_net_inr,
                           "rain_at": (plan.effective_rain_at.strftime("%m-%d %H:%M")
                                       if plan.effective_rain_at else None),
                           "expected": expected}
        return {"actual": cases,
                "checks": [{"label": name + " is " + row["expected"],
                            "ok": row["advice"] == row["expected"],
                            "got": row["advice"]} for name, row in cases.items()]}

    rec.probe("math/wash_advice_values", claim="All four advice values are produced by "
              "their own condition: PAY, NO_PAY, WAIT and UNKNOWN.", request={
                  "cases": ["cost 2", "cost 5", "cost 1 with 5 mm rain",
                            "no tariff"]},
              expected={"advice": ["PAY", "NO_PAY", "WAIT", "UNKNOWN"]},
              pass_condition=["each case produces its documented advice value"],
              severity="critical", run=wash_advice_values)

    def wash_thresholds():
        cases = {}
        for name, rain_mm, rain_pct in (("2.99 mm", 2.99, 80.0), ("3.00 mm", 3.0, 80.0),
                                        ("59.9 percent", 5.0, 59.9),
                                        ("60.0 percent", 5.0, 60.0)):
            hours = weather_hours(clock, rain_at=at(day=15, hour=10), rain_mm=rain_mm,
                                  rain_pct=rain_pct)
            plan = plan_wash_roi(hours, plant(), clock=clock, soil=SOIL,
                                 load_hourly=[2.0] * 24, tariff_inr_kwh=8.0,
                                 wash_cost_inr=1.0)
            cases[name] = {"rain_seen": plan.effective_rain_at is not None,
                           "advice": plan.advice}
        return {"actual": cases,
                "checks": [
                    {"label": "2.99 mm is below the 3 mm threshold",
                     "ok": cases["2.99 mm"]["rain_seen"] is False,
                     "got": cases["2.99 mm"]},
                    {"label": "3.00 mm meets the threshold",
                     "ok": cases["3.00 mm"]["rain_seen"] is True,
                     "got": cases["3.00 mm"]},
                    {"label": "59.9% is below the 60% probability threshold",
                     "ok": cases["59.9 percent"]["rain_seen"] is False,
                     "got": cases["59.9 percent"]},
                    {"label": "60.0% meets it", "ok": cases["60.0 percent"]["rain_seen"]
                     is True, "got": cases["60.0 percent"]},
                ]}

    rec.probe("math/wash_thresholds", claim="The rain threshold and the probability "
              "threshold are inclusive at 3 mm and 60% and exclusive just below.",
              request={"cases": ["2.99 mm", "3.00 mm", "59.9%", "60.0%"],
                       "soil": "rain_mm 3.0, rain_probability_pct 60"},
              expected={"2.99": False, "3.00": True, "59.9": False, "60.0": True},
              pass_condition=["each case falls on its documented side"],
              severity="high", run=wash_thresholds)

    def wash_refusals():
        unknown = plan_wash_roi(weather_hours(clock), plant(), clock=clock,
                                soil={"mode": "unknown"}, load_hourly=[2.0] * 24,
                                tariff_inr_kwh=8.0, wash_cost_inr=1.0)
        no_tariff = plan_wash_roi(weather_hours(clock), plant(), clock=clock, soil=SOIL,
                                  load_hourly=[2.0] * 24, tariff_inr_kwh=None,
                                  wash_cost_inr=1.0)
        no_load = plan_wash_roi(weather_hours(clock), plant(), clock=clock, soil=SOIL,
                                load_hourly=None, tariff_inr_kwh=8.0, wash_cost_inr=1.0)
        return {"actual": {"unknown_mode": unknown,
                           "no_tariff": {"net": no_tariff.net_inr,
                                         "break_even": no_tariff.break_even_inr,
                                         "advice": no_tariff.advice,
                                         "notes": list(no_tariff.notes)},
                           "no_load": {"valued": no_load.valued_kwh,
                                       "net": no_load.net_inr,
                                       "advice": no_load.advice,
                                       "notes": list(no_load.notes)}},
                "checks": [
                    {"label": "unknown soiling produces no wash plan at all",
                     "ok": unknown is None, "got": unknown},
                    {"label": "no tariff means no rupee figures, not zero",
                     "ok": no_tariff.net_inr is None
                           and no_tariff.break_even_inr is None
                           and no_tariff.advice == "UNKNOWN",
                     "got": [no_tariff.net_inr, no_tariff.break_even_inr]},
                    {"label": "no load profile leaves the valued energy null and says so",
                     "ok": no_load.valued_kwh is None
                           and any("no load" in note for note in no_load.notes),
                     "got": [no_load.valued_kwh, list(no_load.notes)]},
                ],
                "flaws": [
                    {"label": "with no load profile the valued energy is null but net_inr "
                              "is still a number (" + str(no_load.net_inr) + "), computed "
                              "from an assumed zero load; a reader cannot tell that figure "
                              "rests on an assumption the wire just declared unknown",
                     "found": no_load.net_inr is not None
                              and no_load.valued_kwh is None},
                ]}

    rec.probe("math/wash_refusals", claim="Unknown soiling has no wash plan, an absent "
              "tariff has no rupees, and an absent load profile is labelled.",
              request={"cases": ["mode unknown", "no tariff", "no load profile"]},
              expected={"unknown mode": None, "no tariff": None,
                        "no load": "valued null, notes say so"},
              pass_condition=["unknown soiling returns None",
                              "no tariff returns null rupees",
                              "the missing load is named in the notes"],
              severity="high", run=wash_refusals)

    def wash_cost_monotone():
        rows, previous = [], None
        for cost in (0.0, 1.0, 2.0, 3.0, 5.0, 10.0, 100.0):
            plan = plan_wash_roi(weather_hours(clock), plant(), clock=clock, soil=SOIL,
                                 load_hourly=[2.0] * 24, tariff_inr_kwh=8.0,
                                 wash_cost_inr=cost)
            rows.append({"cost": cost, "net": round(plan.net_inr, 6),
                         "advice": plan.advice})
        order = {"PAY": 0, "WAIT": 1, "UNKNOWN": 2, "NO_PAY": 3}
        worsening = [rows[i + 1]["cost"] for i in range(len(rows) - 1)
                     if order[rows[i + 1]["advice"]] < order[rows[i]["advice"]]]
        return {"actual": rows,
                "checks": [
                    {"label": "a higher wash cost never improves the advice",
                     "ok": not worsening, "got": worsening},
                    {"label": "the advice is monotone in cost from PAY to NO_PAY",
                     "ok": [row["advice"] for row in rows][0] == "PAY"
                           and [row["advice"] for row in rows][-1] == "NO_PAY",
                     "got": [row["advice"] for row in rows]},
                ]}

    rec.probe("math/wash_cost_monotone", claim="Raising the wash cost can only turn PAY "
              "into NO_PAY, never the other way.", request={
                  "costs": [0, 1, 2, 3, 5, 10, 100], "load": "2.0 kWh every hour"},
              expected={"advice": "monotone in cost"},
              pass_condition=["no cost step improves the advice",
                              "the sweep runs from PAY to NO_PAY"],
              severity="high", run=wash_cost_monotone)

    def wash_valued_bound():
        rows = []
        for load in (1.0, 1.5, 2.0, 2.5, 3.0):
            plan = plan_wash_roi(weather_hours(clock), plant(), clock=clock, soil=SOIL,
                                 load_hourly=[load] * 24, tariff_inr_kwh=8.0,
                                 wash_cost_inr=1.0)
            rows.append({"load": load, "gain": round(plan.gain_kwh, 6),
                         "valued": round(plan.valued_kwh, 6),
                         "within_gain": plan.valued_kwh <= plan.gain_kwh + 1e-9})
        return {"actual": rows,
                "checks": [
                    {"label": "valued recovery never exceeds the energy gain",
                     "ok": all(row["within_gain"] for row in rows), "got": rows},
                    {"label": "valued recovery rises with the load it displaces",
                     "ok": rows[-1]["valued"] > rows[0]["valued"], "got": rows},
                    {"label": "the gain itself does not depend on the load",
                     "ok": len({round(row["gain"], 6) for row in rows}) == 1,
                     "got": [row["gain"] for row in rows]},
                ]}

    rec.probe("math/wash_valued_bound", claim="Valued recovery is energy that would "
              "otherwise be imported: never more than the gain, and more when the load "
              "is larger.", request={"loads": [1.0, 1.5, 2.0, 2.5, 3.0]},
              expected={"valued <= gain": True, "valued rises with load": True},
              pass_condition=["valued never exceeds gain", "valued rises with load"],
              severity="high", run=wash_valued_bound)

    def wash_time():
        cases = {}
        for hour, minute in ((7, 59), (8, 0), (8, 1), (0, 0), (23, 59)):
            when = next_wash_time(at(hour=hour, minute=minute))
            cases["%02d:%02d" % (hour, minute)] = when.strftime("%m-%d %H:%M")
        return {"actual": cases,
                "checks": [
                    {"label": "07:59 gives 08:00 the same day",
                     "ok": cases["07:59"] == "01-14 08:00", "got": cases["07:59"]},
                    {"label": "08:00 gives 08:00 the same day, not tomorrow",
                     "ok": cases["08:00"] == "01-14 08:00", "got": cases["08:00"]},
                    {"label": "08:01 gives 08:00 tomorrow",
                     "ok": cases["08:01"] == "01-15 08:00", "got": cases["08:01"]},
                    {"label": "00:00 gives 08:00 the same day",
                     "ok": cases["00:00"] == "01-14 08:00", "got": cases["00:00"]},
                    {"label": "23:59 gives 08:00 tomorrow",
                     "ok": cases["23:59"] == "01-15 08:00", "got": cases["23:59"]},
                ]}

    rec.probe("math/wash_time", claim="The wash time is the next local 08:00, and 08:00 "
              "exactly is not pushed to tomorrow.", request={
                  "clocks": ["07:59", "08:00", "08:01", "00:00", "23:59"]},
              expected={"08:00": "today", "08:01": "tomorrow"},
              pass_condition=["each clock gives its documented 08:00"],
              severity="medium", run=wash_time)

    # -- units -------------------------------------------------------------- #

    def energy_units():
        plant_ = plant()
        one = hour_energy_kwh(1000.0, 25.0, 1.0, plant_, 1.0)
        dirty = hour_energy_kwh(1000.0, 25.0, 1.0, plant_, 0.9)
        dark = hour_energy_kwh(0.0, 25.0, 1.0, plant_, 1.0)
        double = hour_energy_kwh(1000.0, 25.0, 1.0,
                                 type(plant_)(dc_kwp=6.0, ac_kw=6.0,
                                              mount=plant_.mount,
                                              gamma_c=plant_.gamma_c,
                                              inverter_eff=plant_.inverter_eff,
                                              soiling_ratio=1.0), 1.0)
        half_hour = hour_energy_kwh(1000.0, 25.0, 0.5, plant_, 1.0)
        return {"actual": {"one_kwh": one, "soiled_90": dirty, "dark": dark,
                           "double_dc": double, "half_hour": half_hour,
                           "nameplate_ac": plant_.ac_kw * plant_.inverter_eff},
                "checks": [
                    {"label": "a 3 kWp array at 1000 W/m2 stays below nameplate times "
                              "efficiency", "ok": 0.0 < one <= 3.0 * 0.96 + 1e-9,
                     "got": one},
                    {"label": "soiling scales the energy linearly: 0.9 gives 0.9x",
                     "ok": close(dirty, 0.9 * one, 1e-12), "got": [dirty, 0.9 * one]},
                    {"label": "no irradiance gives no energy", "ok": close(dark, 0.0),
                     "got": dark},
                    {"label": "doubling dc_kwp doubles the energy",
                     "ok": close(double, 2.0 * one, 1e-9), "got": [double, 2.0 * one]},
                    {"label": "half an hour gives half the energy",
                     "ok": close(half_hour, 0.5 * one, 1e-12),
                     "got": [half_hour, 0.5 * one]},
                ]}

    rec.probe("math/energy_units", claim="Energy is per interval, linear in soiling, "
              "linear in array size and zero without irradiance, so kWh and kW are never "
              "mixed.", request={"cases": ["1000 W/m2 at 25 C", "SR 0.9", "GTI 0",
                                           "double dc_kwp", "half an hour"]},
              expected={"soiled": "0.9x", "dark": 0.0, "double": "2x", "half": "0.5x"},
              pass_condition=["all five relations hold to 1e-9"],
              severity="critical", run=energy_units)

    def valued_recovery_reference():
        # Washed 1.0, 1.0, 1.0 against waited 0.5, 1.0, 1.0 and load 0.8, 0.8, 0.2:
        #   hour 1: min(1.0,0.8) - min(0.5,0.8) = 0.8 - 0.5 = 0.3
        #   hour 2: min(1.0,0.8) - min(1.0,0.8) = 0.8 - 0.8 = 0.0
        #   hour 3: min(1.0,0.2) - min(1.0,0.2) = 0.2 - 0.2 = 0.0
        total = valued_recovery([1.0, 1.0, 1.0], [0.5, 1.0, 1.0], [0.8, 0.8, 0.2])
        return {"actual": {"valued": total},
                "checks": [
                    {"label": "valued recovery is 0.3 for the three hand hours",
                     "ok": close(total, 0.3), "got": total},
                ]}

    rec.probe("math/valued_recovery_reference", claim="Valued recovery counts only the "
              "load the wash would otherwise import, hour by hour.", request={
                  "washed": [1.0, 1.0, 1.0], "waited": [0.5, 1.0, 1.0],
                  "load": [0.8, 0.8, 0.2]},
              expected={"valued_kwh": 0.3},
              pass_condition=["the total is 0.3 kWh"],
              severity="high", run=valued_recovery_reference)
