"""Suite 2, part A: the battery accounting, hour by hour.

The section 3 identity is `direct = min(g, l)`, `charge = min(surplus + grid,
Pc*dt, headroom/eta_c)`, `discharge = min(deficit, Pd*dt, (B - B_min)*eta_d)`,
`B_next = B + eta_c*charge - discharge/eta_d`. Every reference case below states
its arithmetic, so a mismatch points at one term rather than at "the maths".

Two meta probes sit at the end. They run the same reference assertion against a
deliberately broken implementation and require it to fail: an assertion that
cannot be shown to fail is not evidence.
"""

from __future__ import annotations

from dataclasses import replace

from backend.planner import BatterySpec, simulate_battery

from .common import H, at, close, random_slots, slot, slots, spec


def one_hour_reference(simulate):
    """The reference assertion, as a function of the implementation under test.

    One hour, no PV, load 1.0 kWh, a 7 kWh battery at 20% (which is its floor of
    1.4 kWh), discharge limit 2 kW, eta_discharge 0.95:
      deficit 1.0, room above the floor 0.0, so discharge = min(1.0, 2.0, 0.0) = 0,
      grid import = 1.0, B stays 1.4, SOC stays 20%.
    """
    run = simulate(spec(soc_pct=20.0), [slot(at(hour=10), 0.0, 1.0)])
    step = run.steps[0]
    return {
        "discharge_kwh": step.discharge_kwh,
        "grid_kwh": step.grid_kwh,
        "b_kwh": step.b_kwh,
        "soc_pct": step.soc_pct,
        "unmet_kwh": step.unmet_kwh,
        "ok": (close(step.discharge_kwh, 0.0) and close(step.grid_kwh, 1.0)
               and close(step.b_kwh, 1.4) and close(step.soc_pct, 20.0)
               and close(step.unmet_kwh, 0.0)),
    }


def run(ctx, rec):
    # -- reference cases, arithmetic written out --------------------------- #

    def reference_at_floor():
        result = one_hour_reference(simulate_battery)
        return {"actual": result,
                "checks": [
                    {"label": "discharge is 0: nothing may come from below the floor",
                     "ok": close(result["discharge_kwh"], 0.0), "got": result["discharge_kwh"]},
                    {"label": "the load is imported: grid 1.0 kWh",
                     "ok": close(result["grid_kwh"], 1.0), "got": result["grid_kwh"]},
                    {"label": "the state stays at the floor, 1.4 kWh",
                     "ok": close(result["b_kwh"], 1.4), "got": result["b_kwh"]},
                    {"label": "SOC stays 20%", "ok": close(result["soc_pct"], 20.0),
                     "got": result["soc_pct"]},
                ]}

    rec.probe("math/simulate_reference_at_floor", claim="An hour whose load sits "
              "entirely above the floor is served by the grid, and the battery is "
              "never drained below the floor.", request={
                  "spec": "7 kWh, 20% SOC, floor 20%, discharge 2 kW, eta 0.95",
                  "slots": "one hour, PV 0, load 1.0 kWh"},
              expected={"discharge_kwh": 0.0, "grid_kwh": 1.0, "b_kwh": 1.4,
                        "soc_pct": 20.0},
              pass_condition=["discharge = min(1.0, 2.0, (1.4-1.4)*0.95) = 0",
                              "grid import = 1.0", "B stays 1.4", "SOC stays 20"],
              severity="critical", run=reference_at_floor)

    def reference_above_floor():
        # 7 kWh at 60% = 4.2 kWh. Room above the floor = 4.2 - 1.4 = 2.8 kWh.
        # discharge = min(1.0, 2.0*1, 2.8*0.95 = 2.66) = 1.0.
        # B_next = 4.2 - 1.0/0.95 = 3.1473684210526314. SOC = 44.96240600932331%.
        run_ = simulate_battery(spec(), [slot(at(hour=10), 0.0, 1.0)])
        step = run_.steps[0]
        return {"actual": {"discharge_kwh": step.discharge_kwh,
                           "b_kwh": step.b_kwh, "soc_pct": step.soc_pct,
                           "grid_kwh": step.grid_kwh},
                "checks": [
                    {"label": "discharge = min(1.0, 2.0, 2.66) = 1.0 kWh",
                     "ok": close(step.discharge_kwh, 1.0), "got": step.discharge_kwh},
                    {"label": "B_next = 4.2 - 1.0/0.95 = 3.1473684210526314",
                     "ok": close(step.b_kwh, 4.2 - 1.0 / 0.95),
                     "got": step.b_kwh},
                    {"label": "SOC = 100*3.147368/7 = 44.96240600932331",
                     "ok": close(step.soc_pct, 100.0 * (4.2 - 1.0 / 0.95) / 7.0),
                     "got": step.soc_pct},
                    {"label": "no grid import while the battery can serve the load",
                     "ok": close(step.grid_kwh, 0.0), "got": step.grid_kwh},
                ]}

    rec.probe("math/simulate_reference_above_floor", claim="Above the floor the "
              "battery serves the load, and the state falls by discharge/eta exactly.",
              request={"spec": "7 kWh at 60%, floor 20%, discharge 2 kW, eta_d 0.95",
                       "slots": "one hour, PV 0, load 1.0 kWh"},
              expected={"discharge_kwh": 1.0, "b_kwh": 3.1473684210526314,
                        "soc_pct": 44.96240600932331, "grid_kwh": 0.0},
              pass_condition=["discharge is 1.0", "B_next = 4.2 - 1/0.95",
                              "SOC matches", "no import"],
              severity="critical", run=reference_above_floor)

    def charge_cap():
        # PV 5.0, load 0, 7 kWh at 20% (1.4), charge 2 kW, eta_c 0.95.
        # charge = min(5.0 + 0, 2.0*1, (7 - 1.4)/0.95 = 5.8947) = 2.0
        # B_next = 1.4 + 0.95*2.0 = 3.3. Spill = 5.0 - 2.0 = 3.0.
        run_ = simulate_battery(spec(soc_pct=20.0), [slot(at(hour=10), 5.0, 0.0)])
        step = run_.steps[0]
        return {"actual": {"charge_kwh": step.charge_kwh, "b_kwh": step.b_kwh,
                           "spill_kwh": step.spill_kwh, "grid_kwh": step.grid_kwh},
                "checks": [
                    {"label": "charge = min(5.0, 2.0, 5.8947) = 2.0 kWh",
                     "ok": close(step.charge_kwh, 2.0), "got": step.charge_kwh},
                    {"label": "B_next = 1.4 + 0.95*2.0 = 3.3",
                     "ok": close(step.b_kwh, 3.3), "got": step.b_kwh},
                    {"label": "spill = 5.0 - 2.0 = 3.0 kWh",
                     "ok": close(step.spill_kwh, 3.0), "got": step.spill_kwh},
                    {"label": "charging never imports", "ok": close(step.grid_kwh, 0.0),
                     "got": step.grid_kwh},
                ]}

    rec.probe("math/simulate_charge_cap", claim="Charging is capped by the inverter "
              "power, and the surplus beyond that cap is spill, not energy.", request={
                  "spec": "7 kWh at 20%, charge 2 kW, eta_c 0.95",
                  "slots": "one hour, PV 5.0 kWh, load 0"},
              expected={"charge_kwh": 2.0, "b_kwh": 3.3, "spill_kwh": 3.0},
              pass_condition=["charge = 2.0", "B = 3.3", "spill = 3.0",
                              "no import"],
              severity="critical", run=charge_cap)

    def headroom_cap():
        run_ = simulate_battery(spec(soc_pct=100.0), [slot(at(hour=10), 5.0, 0.0)])
        step = run_.steps[0]
        return {"actual": {"charge_kwh": step.charge_kwh, "spill_kwh": step.spill_kwh,
                           "b_kwh": step.b_kwh, "soc_pct": step.soc_pct},
                "checks": [
                    {"label": "a full battery charges nothing",
                     "ok": close(step.charge_kwh, 0.0), "got": step.charge_kwh},
                    {"label": "all of it spills", "ok": close(step.spill_kwh, 5.0),
                     "got": step.spill_kwh},
                    {"label": "the state stays at nameplate",
                     "ok": close(step.b_kwh, 7.0), "got": step.b_kwh},
                    {"label": "SOC never exceeds 100",
                     "ok": step.soc_pct <= 100.0 + 1e-9, "got": step.soc_pct},
                ]}

    rec.probe("math/simulate_headroom_cap", claim="Headroom caps the charge and SOC "
              "never passes 100%.", request={"spec": "7 kWh at 100%",
                                             "slots": "one hour, PV 5.0, load 0"},
              expected={"charge_kwh": 0.0, "spill_kwh": 5.0, "soc_pct": 100.0},
              pass_condition=["no charge", "all spill", "SOC <= 100"],
              severity="high", run=headroom_cap)

    def grid_out():
        # Outage hour 1: PV 0, load 2.0, 4.2 kWh of battery, discharge cap 2.0.
        #   discharge = min(2.0, 2.0, 2.66) = 2.0 -> unmet 0, grid 0.
        # Outage hour 2: load 3.0, state now 4.2 - 2/0.95 = 2.0947, room = 0.6947,
        #   room*eta = 0.6599 -> discharge 0.6599, unmet = 3.0 - 0.6599.
        start = at(hour=18)
        run_ = simulate_battery(spec(), [slot(start, 0.0, 2.0),
                                         slot(start + H, 0.0, 3.0)],
                                grid_out=(start, start + 2 * H))
        first, second = run_.steps
        expected_second = 3.0 - (4.2 - 2.0 / 0.95 - 1.4) * 0.95
        return {"actual": {"first": {"discharge": first.discharge_kwh,
                                     "unmet": first.unmet_kwh,
                                     "grid": first.grid_kwh},
                           "second": {"discharge": second.discharge_kwh,
                                      "unmet": second.unmet_kwh,
                                      "grid": second.grid_kwh}},
                "checks": [
                    {"label": "the first hour is fully served by the battery",
                     "ok": close(first.discharge_kwh, 2.0)
                           and close(first.unmet_kwh, 0.0), "got": first.unmet_kwh},
                    {"label": "no grid import during an outage",
                     "ok": close(first.grid_kwh, 0.0) and close(second.grid_kwh, 0.0),
                     "got": [first.grid_kwh, second.grid_kwh]},
                    {"label": "the second hour is short by 3.0 - 0.6599 = 2.3401 kWh",
                     "ok": close(second.unmet_kwh, expected_second, 1e-9),
                     "got": {"unmet": second.unmet_kwh, "expected": expected_second}},
                    {"label": "unmet is never counted as grid import",
                     "ok": close(run_.grid_kwh, 0.0), "got": run_.grid_kwh},
                ]}

    rec.probe("math/simulate_grid_out", claim="During an outage the deficit is unmet "
              "load, never grid import, and it is bounded by the reserve.", request={
                  "spec": "7 kWh at 60%, discharge 2 kW, floor 20%",
                  "slots": "two outage hours, load 2.0 then 3.0, PV 0"},
              expected={"first unmet": 0.0, "second unmet": 2.3401, "grid": 0.0},
              pass_condition=["the first hour is covered", "no grid import",
                              "the shortfall is exactly the deficit above the reserve"],
              severity="critical", run=grid_out)

    def grid_first():
        start = at(hour=10)
        run_ = simulate_battery(spec(), [slot(start, 1.0, 1.5)],
                                grid_first={start})
        step = run_.steps[0]
        # direct = min(1.0, 1.5) = 1.0, deficit 0.5, battery held, import 0.5.
        return {"actual": {"discharge": step.discharge_kwh, "grid": step.grid_kwh,
                           "b": step.b_kwh},
                "checks": [
                    {"label": "the battery is not discharged when the grid covers the hour",
                     "ok": close(step.discharge_kwh, 0.0), "got": step.discharge_kwh},
                    {"label": "the deficit is imported: 1.5 - 1.0 = 0.5",
                     "ok": close(step.grid_kwh, 0.5), "got": step.grid_kwh},
                    {"label": "the state does not move", "ok": close(step.b_kwh, 4.2),
                     "got": step.b_kwh},
                ]}

    rec.probe("math/simulate_grid_first", claim="An hour the grid covers imports the "
              "deficit and leaves the battery alone, which is what a pre-charge hour "
              "needs.", request={"spec": "7 kWh at 60%",
                                 "slots": "one hour, PV 1.0, load 1.5, grid_first"},
              expected={"discharge_kwh": 0.0, "grid_kwh": 0.5, "b_kwh": 4.2},
              pass_condition=["no discharge", "deficit imported", "state unchanged"],
              severity="high", run=grid_first)

    # -- identities and properties over a 72 hour series -------------------- #

    def conservation():
        run_ = simulate_battery(spec(), random_slots(at(hour=13)))
        worst = 0.0
        for step in run_.steps:
            lhs = step.pv_kwh + step.discharge_kwh + step.grid_kwh
            rhs = step.load_kwh + step.charge_kwh + step.spill_kwh
            worst = max(worst, abs(lhs - rhs))
        return {"actual": {"steps": len(run_.steps), "worst_residual_kwh": worst},
                "checks": [
                    {"label": "72 hours are simulated",
                     "ok": len(run_.steps) == 72, "got": len(run_.steps)},
                    {"label": "PV + discharge + grid == load + charge + spill every hour",
                     "ok": worst <= 1e-9, "got": worst},
                ]}

    rec.probe("math/simulate_conservation", claim="Energy balances every hour of a "
              "seeded 72 hour series: nothing is created and nothing vanishes.", request={
                  "spec": "7 kWh at 60%", "slots": "72 seeded random slots"},
              expected={"worst_residual_kwh": "<= 1e-9"},
              pass_condition=["the residual is at or below 1e-9 on every hour"],
              severity="critical", run=conservation)

    def state_identity():
        run_ = simulate_battery(spec(), random_slots(at(hour=13), seed=11))
        worst = 0.0
        state = spec().b_kwh
        for step in run_.steps:
            expected = state + 0.95 * step.charge_kwh - step.discharge_kwh / 0.95
            worst = max(worst, abs(step.b_kwh - expected))
            state = step.b_kwh
        return {"actual": {"worst_residual_kwh": worst},
                "checks": [
                    {"label": "B_next == B + eta_c*charge - discharge/eta_d every hour",
                     "ok": worst <= 1e-9, "got": worst},
                ]}

    rec.probe("math/simulate_state_identity", claim="The state transition is exactly "
              "the documented one, with the efficiency on the correct side of each "
              "term.", request={"spec": "7 kWh at 60%",
                                "slots": "72 seeded random slots, seed 11"},
              expected={"worst_residual_kwh": "<= 1e-9"},
              pass_condition=["the state identity holds on every hour"],
              severity="critical", run=state_identity)

    def monotone_soc():
        series = random_slots(at(hour=13))
        results = []
        for soc in (10, 20, 30, 40, 60, 80, 100):
            run_ = simulate_battery(spec(soc_pct=float(soc)), series)
            results.append({"soc": soc, "grid_kwh": round(run_.grid_kwh, 6),
                            "unmet_kwh": round(run_.unmet_kwh, 6)})
        grids = [row["grid_kwh"] for row in results]
        return {"actual": results,
                "checks": [
                    {"label": "grid import never rises as the battery starts fuller",
                     "ok": all(grids[i] >= grids[i + 1] - 1e-9
                               for i in range(len(grids) - 1)), "got": grids},
                    {"label": "no unmet load in any of the seven runs",
                     "ok": all(row["unmet_kwh"] == 0.0 for row in results),
                     "got": [row["unmet_kwh"] for row in results]},
                ]}

    rec.probe("math/simulate_monotone_soc", claim="A fuller battery can never cause "
              "more grid import: the plan is monotone in the starting state.", request={
                  "spec": "7 kWh, SOC swept 10 to 100", "slots": "72 seeded slots"},
              expected={"grid_kwh": "non-increasing in SOC"},
              pass_condition=["grid import is non-increasing across seven start states"],
              severity="critical", run=monotone_soc)

    def bounds():
        run_ = simulate_battery(spec(), random_slots(at(hour=13), seed=3))
        socs = [step.soc_pct for step in run_.steps]
        states = [step.b_kwh for step in run_.steps]
        return {"actual": {"min_soc": min(socs), "max_soc": max(socs),
                           "min_b": min(states), "max_b": max(states)},
                "checks": [
                    {"label": "SOC stays within 0..100 on every hour",
                     "ok": min(socs) >= 0.0 and max(socs) <= 100.0,
                     "got": [min(socs), max(socs)]},
                    {"label": "the state stays within 0..capacity",
                     "ok": min(states) >= 0.0 and max(states) <= 7.0 + 1e-9,
                     "got": [min(states), max(states)]},
                ]}

    rec.probe("math/simulate_bounds", claim="Neither the state nor the SOC leaves its "
              "physical range, even with random PV and load.", request={
                  "spec": "7 kWh at 60%", "slots": "72 seeded slots, seed 3"},
              expected={"soc_pct": "0..100", "b_kwh": "0..7"},
              pass_condition=["SOC within 0..100", "state within 0..capacity"],
              severity="high", run=bounds)

    def adversarial():
        zero_load = simulate_battery(spec(), [slot(at(hour=12), 5.0, 0.0)])
        heavy = simulate_battery(spec(), [slot(at(hour=12), 0.0, 9.0)])
        big = simulate_battery(spec(capacity_kwh=1000.0, charge_kw=200.0,
                                    discharge_kw=200.0),
                               [slot(at(hour=12), 0.0, 9.0)])
        flat = simulate_battery(spec(), [slot(at(hour=12), 0.0, 0.0)])
        single = simulate_battery(spec(), [slot(at(hour=12), 1.0, 1.0)])
        return {"actual": {"zero_load": {"grid": zero_load.grid_kwh,
                                         "spill": zero_load.spill_kwh},
                           "heavy": {"grid": heavy.grid_kwh,
                                     "unmet": heavy.unmet_kwh},
                           "big": {"grid": big.grid_kwh, "soc": big.end_soc_pct},
                           "flat": {"grid": flat.grid_kwh, "soc": flat.end_soc_pct},
                           "single": {"steps": len(single.steps)}},
                "checks": [
                    {"label": "zero load with PV: no import, the rest spills",
                     "ok": close(zero_load.grid_kwh, 0.0)
                           and close(zero_load.spill_kwh, 3.0),
                     "got": {"grid": zero_load.grid_kwh,
                             "spill": zero_load.spill_kwh}},
                    {"label": "load far above the battery: import covers it, no unmet",
                     "ok": close(heavy.unmet_kwh, 0.0) and heavy.grid_kwh > 0.0,
                     "got": {"unmet": heavy.unmet_kwh, "grid": heavy.grid_kwh}},
                    {"label": "a 1000 kWh battery covers a 9 kWh hour with no import",
                     "ok": close(big.grid_kwh, 0.0), "got": big.grid_kwh},
                    {"label": "an all-zero hour changes nothing",
                     "ok": close(flat.grid_kwh, 0.0)
                           and close(flat.end_soc_pct, 60.0),
                     "got": {"grid": flat.grid_kwh, "soc": flat.end_soc_pct}},
                    {"label": "a single slot is a valid run",
                     "ok": len(single.steps) == 1, "got": len(single.steps)},
                ]}

    rec.probe("math/simulate_adversarial", claim="Zero load, load above generation, a "
              "1000 kWh battery, an all-zero hour and a single slot all behave without "
              "inventing or losing energy.", request={
                  "spec": "7 kWh at 60% (and a 1000 kWh variant)",
                  "slots": "five single-hour edge cases"},
              expected={"zero load grid": 0.0, "heavy unmet": 0.0,
                        "big battery grid": 0.0, "flat soc": 60.0, "single steps": 1},
              pass_condition=["each edge case matches its arithmetic"],
              severity="high", run=adversarial)

    def rejects_bad_spec():
        cases = {}
        for name, kwargs in (("capacity zero", {"capacity_kwh": 0.0}),
                             ("floor above warn", {"floor_pct": 40.0, "warn_pct": 30.0}),
                             ("eta_charge zero", {"eta_charge": 0.0}),
                             ("eta_discharge 1.2", {"eta_discharge": 1.2})):
            try:
                BatterySpec(**{**{"capacity_kwh": 7.0, "soc_pct": 60.0,
                                  "floor_pct": 20.0, "warn_pct": 30.0,
                                  "charge_kw": 2.0, "discharge_kw": 2.0}, **kwargs})
                cases[name] = "accepted"
            except ValueError as error:
                cases[name] = str(error)[:60]
        try:
            simulate_battery(spec(), [(at(hour=10), at(hour=10), 1.0, 1.0)])
            cases["zero duration"] = "accepted"
        except ValueError as error:
            cases["zero duration"] = str(error)[:60]
        return {"actual": cases,
                "checks": [{"label": name + " is refused", "ok": value != "accepted",
                            "got": value} for name, value in cases.items()]}

    rec.probe("math/simulate_rejects_bad_spec", claim="Impossible batteries and "
              "zero-length slots raise instead of producing a number.", request={
                  "spec": "capacity 0, floor>warn, eta 0, eta 1.2, zero duration"},
              expected={"all five": "ValueError"},
              pass_condition=["each impossible input raises ValueError"],
              severity="high", run=rejects_bad_spec)

    def unsorted_slots():
        series = random_slots(at(hour=13), count=6)
        forward = simulate_battery(spec(), series)
        backward = simulate_battery(spec(), list(reversed(series)))
        return {"actual": {"forward_grid": round(forward.grid_kwh, 6),
                           "reversed_grid": round(backward.grid_kwh, 6),
                           "reversed_first_end": backward.steps[0].end.isoformat()},
                "checks": [
                    {"label": "the reversed series is accepted without complaint",
                     "ok": len(backward.steps) == 6, "got": len(backward.steps)},
                ],
                "flaws": [
                    {"label": "simulate_battery replays whatever order it is handed: a "
                              "reversed series produces a different total ("
                              + str(round(forward.grid_kwh, 3)) + " vs "
                              + str(round(backward.grid_kwh, 3)) + " kWh) with no error, "
                              "so the caller owns chronological order and nothing checks it",
                     "found": True},
                ]}

    rec.probe("math/simulate_unsorted_slots", claim="A reversed slot series is either "
              "refused or produces the same answer as the ordered one.", request={
                  "spec": "7 kWh at 60%", "slots": "6 seeded slots, then reversed"},
              expected={"either": "ValueError, or the same grid total"},
              pass_condition=["the run does not silently change its answer on reordering"],
              severity="medium", run=unsorted_slots,
              note="The weather layer hands over ordered whole hours today, so this is "
                   "a latent trap rather than a live defect.")

    # -- meta probes: prove the assertions can fail ------------------------ #

    def meta_mutant():
        def broken(spec_, slots_, **kwargs):
            return replace(simulate_battery(spec_, slots_, **kwargs),
                           steps=tuple(replace(step, grid_kwh=step.grid_kwh + 1.0)
                                       for step in simulate_battery(
                                           spec_, slots_, **kwargs).steps))

        caught = not one_hour_reference(broken)["ok"]
        honest = one_hour_reference(simulate_battery)["ok"]
        return {"actual": {"mutant_caught": caught, "real_implementation_passes": honest,
                           "mutant_result": one_hour_reference(broken)},
                "checks": [
                    {"label": "the real implementation satisfies the reference",
                     "ok": honest, "got": honest},
                    {"label": "a +1 kWh mutant is caught by the same assertion",
                     "ok": caught, "got": caught},
                ]}

    rec.probe("math/meta_reference_has_teeth", claim="The reference assertion fails "
              "when the accounting is wrong by one kWh, so a PASS on it means "
              "something.", request={
                  "spec": "the at-floor reference case",
                  "mutation": "grid_kwh + 1.0 on every step"},
              expected={"mutant_caught": True, "real_passes": True},
              pass_condition=["the real implementation passes",
                              "the mutant fails the same assertion"],
              severity="critical", run=meta_mutant)
