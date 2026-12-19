# Solar_Clerk/backend/planner.py
# python -m pytest tests/test_planner.py -q
"""Solar Clerk 72-hour planner: forecast, battery guard, pre-charge, load shift, wash.

Spec: ROADMAP.md section 3 ("72-hour forecast, charge target, load shifting and
cleaning") and the section 8 synthetic cases. Standard library only. Every kWh comes
from the same AC plant function as the ledger (solar_pv.py via attribution.py), so a
forecast is never a scaled residual and a stress case recomputes cell temperature.

What this module deliberately does not do: it sends no control signal, assumes no
automatic pre-charge, claims no export credit, and reports no fault probability.

Public surface:
    BatterySpec, HourFlow, BatteryRun, ForecastRow, OutagePlan, PrechargePlan,
    ReserveGuard, ShiftPlan, WashPlan, ActionDecision
    build_forecast, simulate_battery, reserve_guard, plan_precharge, plan_outage,
    plan_load_shift, plan_wash_roi, decide_action, next_hour_boundary,
    outage_window, ACTION_CODES, ACTION_SEVERITIES
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone

from backend.attribution import (
    MODE_UNKNOWN,
    hour_energy_kwh,
)
from backend.solar_pv import PlantConfig, SiteGeometry, sapm_cell_temperature

IST = timezone(timedelta(hours=5, minutes=30))
HOUR = timedelta(hours=1)

FORECAST_HOURS = 72
LOW_SUN_FACTOR = 0.75          # project stress knob, not a confidence interval
OUTAGE_START_HOUR = 18
OUTAGE_END_HOUR = 6
WASH_HOUR = 8
SHIFT_ALLOWED_HOURS = (8, 17)  # sandbox default appliance window
SHIFT_BASELINE_HOUR = 19
RAIN_PROBABILITY_MIN_PCT = 60.0
SOC_MATCH_TOLERANCE_PCT = 1.0
FLOAT_SLACK = 1e-9

ACTION_CODES = (
    "LOAD_REDUCE",
    "PRECHARGE_ADVISED",
    "UNEXPLAINED_REPEAT",
    "WASH_QUOTE",
    "RAIN_WAIT",
    "SHIFT_LOAD",
    "NO_URGENT_ACTION",
    "NEEDS_INPUT",
)
ACTION_SEVERITIES = ("urgent", "watch", "info")


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _local(when: datetime, tz=IST) -> datetime:
    if when.tzinfo is None:
        return when.replace(tzinfo=tz)
    return when.astimezone(tz)


def next_hour_boundary(clock: datetime, tz=IST) -> datetime:
    """Next whole local hour at or after ``clock``; the partial hour is excluded."""
    local = _local(clock, tz)
    floored = local.replace(minute=0, second=0, microsecond=0)
    return floored if local == floored else floored + HOUR


def _slot_hours(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 3600.0


def _in_window(window, when: datetime) -> bool:
    """True when ``when`` falls in a window, a predicate, or a set of hour starts."""
    if window is None:
        return False
    if callable(window):
        return bool(window(when))
    if isinstance(window, (set, frozenset)):
        return when in window
    start, end = window
    return start <= when < end


def _load_at(load_hourly, when: datetime, tz=IST) -> float:
    if not load_hourly:
        return 0.0
    return float(load_hourly[_local(when, tz).hour])


def _clamp_soc(value: float) -> float:
    return min(100.0, max(0.0, value))


# --------------------------------------------------------------------------- #
# Battery scenario
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class BatterySpec:
    """AC-coupled battery scenario values; never advice for a real chemistry."""

    capacity_kwh: float
    soc_pct: float
    floor_pct: float
    warn_pct: float
    charge_kw: float
    discharge_kw: float
    eta_charge: float = 0.95
    eta_discharge: float = 0.95
    grid_charge_allowed: bool = True

    def __post_init__(self) -> None:
        if self.capacity_kwh <= 0.0:
            raise ValueError("capacity_kwh must be positive")
        if self.floor_pct > self.warn_pct:
            raise ValueError("floor_pct must not exceed warn_pct")
        if not (0.0 < self.eta_charge <= 1.0 and 0.0 < self.eta_discharge <= 1.0):
            raise ValueError("efficiencies must be in (0, 1]")

    @classmethod
    def from_contract(cls, block):
        """Build from a validated contract battery block; ``None`` stays ``None``."""
        if not block:
            return None
        return cls(
            capacity_kwh=float(block["capacity_kwh"]),
            soc_pct=float(block["soc_pct"]),
            floor_pct=float(block["floor_pct"]),
            warn_pct=float(block["warn_pct"]),
            charge_kw=float(block["charge_kw"]),
            discharge_kw=float(block["discharge_kw"]),
            eta_charge=float(block["eta_charge"]),
            eta_discharge=float(block["eta_discharge"]),
            grid_charge_allowed=bool(block["grid_charge_allowed"]),
        )

    @property
    def b_kwh(self) -> float:
        return self.capacity_kwh * self.soc_pct / 100.0

    @property
    def b_min_kwh(self) -> float:
        return self.capacity_kwh * self.floor_pct / 100.0

    @property
    def b_warn_kwh(self) -> float:
        return self.capacity_kwh * self.warn_pct / 100.0

    @property
    def below_floor_at_start(self) -> bool:
        return self.b_kwh < self.b_min_kwh - FLOAT_SLACK


@dataclass(frozen=True)
class HourFlow:
    """One simulated hour: what the PV, the load, the battery and the grid did."""

    start: datetime
    end: datetime
    pv_kwh: float
    load_kwh: float
    charge_kwh: float
    discharge_kwh: float
    b_kwh: float
    soc_pct: float
    grid_kwh: float
    unmet_kwh: float
    spill_kwh: float
    below_floor: bool

    @property
    def duration_h(self) -> float:
        return _slot_hours(self.start, self.end)


@dataclass(frozen=True)
class BatteryRun:
    """A full chronological replay plus the reserve facts the guard needs."""

    steps: tuple
    grid_kwh: float
    unmet_kwh: float
    end_b_kwh: float
    end_soc_pct: float
    min_soc_pct: float
    reserve_cross_at: datetime | None
    below_floor_start: bool
    spill_kwh: float

    def steps_between(self, start: datetime, end: datetime) -> tuple:
        return tuple(step for step in self.steps if start <= step.start < end)


def simulate_battery(
    spec: BatterySpec,
    slots,
    *,
    grid_out=None,
    grid_first=None,
    grid_charge=None,
    tz=IST,
) -> BatteryRun:
    """Replay the section 3 energy accounting hour by hour.

    ``direct = min(g, l)``, ``x = g - direct``, ``d = l - direct``,
    ``chargeAC = min(x + grid, Pc*dt, (C_b - B)/eta_c)``,
    ``dischargeAC = min(d, Pd*dt, max(0, B - B_min)*eta_d)``,
    ``Bnext = B + eta_c*chargeAC - dischargeAC/eta_d``.

    An initial SOC already below the floor is held, never bumped up: the discharge
    term is zero there, so the state can only rise by charging. When ``grid_first``
    covers an hour the load deficit is imported instead of being served by the
    battery; when ``grid_out`` covers an hour the deficit is unmet.
    """
    if not isinstance(spec, BatterySpec):
        raise ValueError("spec must be a BatterySpec")
    capacity = spec.capacity_kwh
    b_min, b_warn = spec.b_min_kwh, spec.b_warn_kwh
    b = min(capacity, max(0.0, spec.b_kwh))
    started_below_floor = b < b_min - FLOAT_SLACK
    grid_charges = list(grid_charge) if grid_charge is not None else []
    steps = []
    total_grid = total_unmet = total_spill = 0.0
    reserve_cross_at = None
    min_soc = 100.0 * b / capacity
    for index, slot in enumerate(slots):
        start, end, pv_kwh, load_kwh = slot[0], slot[1], float(slot[2]), float(slot[3])
        dt = _slot_hours(start, end)
        if dt <= 0.0:
            raise ValueError("each slot needs a positive duration")
        grid_is_out = _in_window(grid_out, start)
        load_from_grid = grid_is_out is False and _in_window(grid_first, start)
        direct = min(pv_kwh, load_kwh)
        surplus = pv_kwh - direct
        deficit = load_kwh - direct
        requested_grid = float(grid_charges[index]) if index < len(grid_charges) else 0.0
        grid_available = not grid_is_out
        grid_charge_ac = max(0.0, requested_grid) if grid_available else 0.0
        headroom_dc = max(0.0, capacity - b)
        charge_ac = min(surplus + grid_charge_ac, spec.charge_kw * dt,
                        headroom_dc / spec.eta_charge)
        charge_ac = max(0.0, charge_ac)
        # PV charges first; the grid only pays for what the inverter has left, and
        # only that share is billed.
        pv_charge_ac = min(surplus, charge_ac)
        grid_charge_used = max(0.0, charge_ac - pv_charge_ac)
        if load_from_grid:
            discharge_ac = 0.0
        else:
            discharge_ac = min(deficit, spec.discharge_kw * dt,
                               max(0.0, b - b_min) * spec.eta_discharge)
            discharge_ac = max(0.0, discharge_ac)
        b_next = b + spec.eta_charge * charge_ac - discharge_ac / spec.eta_discharge
        # Clip rounding only: a state cannot exceed nameplate or go negative.
        if b_next > capacity and b_next - capacity < 1e-6:
            b_next = capacity
        if b_next < 0.0 and -b_next < 1e-6:
            b_next = 0.0
        if b_next > capacity + 1e-6 or b_next < -1e-6:
            b_next = min(capacity, max(0.0, b_next))
        served = discharge_ac
        if grid_is_out:
            unmet = max(0.0, deficit - served)
            grid_import = 0.0
        else:
            unmet = 0.0
            grid_import = max(0.0, deficit - served) + grid_charge_used
        spill = max(0.0, surplus - pv_charge_ac)
        soc_pct = _clamp_soc(100.0 * b_next / capacity)
        steps.append(
            HourFlow(
                start=start,
                end=end,
                pv_kwh=pv_kwh,
                load_kwh=load_kwh,
                charge_kwh=charge_ac,
                discharge_kwh=served,
                b_kwh=b_next,
                soc_pct=soc_pct,
                grid_kwh=grid_import,
                unmet_kwh=unmet,
                spill_kwh=spill,
                below_floor=b < b_min - FLOAT_SLACK,
            )
        )
        total_grid += grid_import
        total_unmet += unmet
        total_spill += spill
        min_soc = min(min_soc, soc_pct)
        if reserve_cross_at is None and b_next < b_warn - FLOAT_SLACK:
            reserve_cross_at = end
        b = b_next
    return BatteryRun(
        steps=tuple(steps),
        grid_kwh=total_grid,
        unmet_kwh=total_unmet,
        end_b_kwh=b,
        end_soc_pct=_clamp_soc(100.0 * b / capacity),
        min_soc_pct=min_soc,
        reserve_cross_at=reserve_cross_at,
        below_floor_start=started_below_floor,
        spill_kwh=total_spill,
    )


# --------------------------------------------------------------------------- #
# 72-hour forecast
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ForecastRow:
    """One whole forecast interval: nominal and low-sun energy plus SOC."""

    end: datetime
    nominal_kwh: float
    low_kwh: float
    soc_pct: float | None = None
    low_soc_pct: float | None = None
    visibility_m: float | None = None
    rain_mm: float | None = None
    rain_pct: float | None = None

    @property
    def start(self) -> datetime:
        return self.end - HOUR

    def to_wire(self) -> dict:
        from backend.weather import format_rfc3339

        return {
            "end": format_rfc3339(self.end),
            "nominal_kwh": self.nominal_kwh,
            "low_kwh": self.low_kwh,
            "soc_pct": None if self.soc_pct is None else round(self.soc_pct, 6),
            "low_soc_pct": None if self.low_soc_pct is None else round(self.low_soc_pct, 6),
            "visibility_m": self.visibility_m,
            "rain_mm": self.rain_mm,
            "rain_probability_pct": self.rain_pct,
        }


def build_forecast(
    hours,
    plant: PlantConfig,
    site: SiteGeometry,
    *,
    clock: datetime,
    count: int = FORECAST_HOURS,
    battery: BatterySpec | None = None,
    load_hourly=None,
    soiling_ratio: float = 1.0,
    low_sun_factor: float = LOW_SUN_FACTOR,
    tz=IST,
) -> tuple:
    """72 whole intervals from the next boundary, nominal plus a low-sun path.

    The low-sun path multiplies GTI by ``low_sun_factor`` and recomputes SAPM cell
    temperature from that reduced irradiance; it never scales the residual. Missing
    daytime hours are absent from the result, never filled with zero.
    """
    from backend.weather import select_whole_intervals

    if not 0.0 < low_sun_factor <= 1.0:
        raise ValueError("low_sun_factor must be in (0, 1]")
    selected = select_whole_intervals(hours, clock, count, tz)
    rows = []
    for hour in selected:
        gti = float(hour.gti_w_m2)
        tcell = sapm_cell_temperature(
            gti, float(hour.temp_c), float(hour.wind_m_s), plant.mount
        )
        nominal = hour_energy_kwh(gti, tcell, 1.0, plant, soiling_ratio)
        gti_low = gti * low_sun_factor
        tcell_low = sapm_cell_temperature(
            gti_low, float(hour.temp_c), float(hour.wind_m_s), plant.mount
        )
        low = hour_energy_kwh(gti_low, tcell_low, 1.0, plant, soiling_ratio)
        rows.append(
            ForecastRow(
                end=hour.end,
                nominal_kwh=nominal,
                low_kwh=low,
                visibility_m=hour.visible_m,
                rain_mm=hour.rain_mm,
                rain_pct=hour.rain_pct,
            )
        )
    if battery is None or not rows:
        return tuple(rows)
    nominal_run = simulate_battery(battery, _slots(rows, load_hourly, low=False))
    low_run = simulate_battery(battery, _slots(rows, load_hourly, low=True))
    nominal_soc = {step.end: step.soc_pct for step in nominal_run.steps}
    low_soc = {step.end: step.soc_pct for step in low_run.steps}
    return tuple(
        replace(
            row,
            soc_pct=nominal_soc.get(row.end),
            low_soc_pct=low_soc.get(row.end),
        )
        for row in rows
    )


def _slots(rows, load_hourly, *, low: bool = False):
    """Battery slots from forecast rows; the load profile is indexed by local hour."""
    return [
        (
            row.start,
            row.end,
            row.low_kwh if low else row.nominal_kwh,
            _load_at(load_hourly, row.start),
        )
        for row in rows
    ]


def reserve_guard(rows, spec: BatterySpec, load_hourly, *, low: bool = False,
                  tz=IST) -> "ReserveGuard":
    """72-hour reserve warning on continued backup-first operation.

    No automatic pre-charge is assumed: this is the first reserve crossing and the
    unmet demand if nothing changes, not a lifespan prediction.
    """
    if spec is None or not rows:
        return ReserveGuard(None, 0.0, None)
    run = simulate_battery(spec, _slots(rows, load_hourly, low=low))
    return ReserveGuard(run.reserve_cross_at, run.unmet_kwh, run.min_soc_pct)


@dataclass(frozen=True)
class ReserveGuard:
    reserve_cross_at: datetime | None
    unmet_kwh: float
    min_soc_pct: float | None


# --------------------------------------------------------------------------- #
# Tonight: outage window, pre-charge feasibility, target enumeration
# --------------------------------------------------------------------------- #


def outage_window(clock: datetime, tz=IST) -> tuple:
    """The upcoming 18:00-06:00 local block, or its remainder if already inside.

    An assumption to label, not a utility prediction. Inside the block the start is
    the next whole hour so only whole hours are simulated.
    """
    local = _local(clock, tz)
    midnight = datetime.combine(local.date(), time(0), tzinfo=tz)
    evening = midnight + timedelta(hours=OUTAGE_START_HOUR)
    morning = midnight + timedelta(hours=24 + OUTAGE_END_HOUR)
    if evening <= local < morning:
        start = next_hour_boundary(local, tz)
        return (start, morning if start < morning else local + HOUR)
    if local >= morning:
        return (evening + timedelta(days=1), morning + timedelta(days=1))
    return (evening, morning)


@dataclass(frozen=True)
class PrechargePlan:
    """Grid pre-charge feasibility for one integer target."""

    reachable: bool
    target_pct: int
    soc_at_onset_pct: float | None
    grid_kwh: float | None
    hours: tuple = ()
    charges: tuple = ()
    baseline_soc_pct: float | None = None
    reason: str = ""

    @property
    def needs_grid(self) -> bool:
        return bool(self.grid_kwh and self.grid_kwh > 0.0)


def plan_precharge(spec: BatterySpec, slots, onset: datetime, target_pct: int) -> PrechargePlan:
    """Can the grid reach ``target_pct`` at onset using whole hours before it?

    The starting estimate is ``max(0, C_b*target/100 - predicted B)/eta_c``; candidate
    hours are then filled last-hour-first, each capped by the inverter power left
    after PV charging and by state headroom, and the plan is replayed chronologically
    so the billed grid import is the actual one, not the estimate.

    With no whole hour left before ``onset`` there is nothing to charge in, so the
    state at onset is the state now: a target at or below it is already met, and a
    target above it is not reachable at all. Inside the outage block this is the
    only honest answer, and it is what lets the evening run still report a target.
    """
    if not isinstance(spec, BatterySpec):
        raise ValueError("spec must be a BatterySpec")
    if not isinstance(target_pct, int) or not 0 <= target_pct <= 100:
        raise ValueError("target_pct must be an integer in 0..100")
    window = [slot for slot in slots if slot[1] <= onset]
    if not window:
        held = spec.soc_pct
        if held >= target_pct - FLOAT_SLACK:
            return PrechargePlan(True, target_pct, held, 0.0, (), (), held)
        return PrechargePlan(False, target_pct, held, None, reason="NO_CHARGE_WINDOW")
    baseline = simulate_battery(spec, window)
    baseline_soc = baseline.end_soc_pct
    if not spec.grid_charge_allowed:
        reachable = baseline_soc >= target_pct - FLOAT_SLACK
        return PrechargePlan(
            reachable, target_pct, baseline_soc, None, (), (), baseline_soc,
            "" if reachable else "GRID_CHARGE_DISABLED",
        )
    wanted_dc = spec.capacity_kwh * target_pct / 100.0
    shortfall_dc = max(0.0, wanted_dc - baseline.end_b_kwh)
    if shortfall_dc <= FLOAT_SLACK:
        return PrechargePlan(True, target_pct, baseline_soc, 0.0, (), (), baseline_soc)

    # Fill last-hour-first, then replay with the grid carrying the load deficit in
    # the selected hours. Reserving the battery changes the trajectory, so the
    # allocation is corrected by replaying until the target is met, and trimmed
    # afterwards so the billed grid energy is not inflated by overshoot.
    charges = [0.0] * len(window)
    run = baseline
    for _ in range(8):
        gap_dc = wanted_dc - run.end_b_kwh
        if gap_dc <= 1e-6:
            break
        to_add = gap_dc / spec.eta_charge
        for index in range(len(window) - 1, -1, -1):
            if to_add <= 1e-9:
                break
            room = spec.charge_kw * _slot_hours(window[index][0], window[index][1])
            room -= charges[index]
            if room <= 0.0:
                continue
            take = min(to_add, room)
            charges[index] += take
            to_add -= take
        if to_add > 1e-9:
            break  # the window cannot hold the charge it needs
        selected = {window[index][0] for index, charge in enumerate(charges) if charge > 0}
        run = simulate_battery(spec, window, grid_first=selected, grid_charge=charges)
    excess_dc = run.end_b_kwh - wanted_dc
    if excess_dc > 1e-6:
        to_remove = excess_dc / spec.eta_charge
        for index in range(len(window)):
            if to_remove <= 1e-9:
                break
            take = min(to_remove, charges[index])
            charges[index] -= take
            to_remove -= take
        selected = {window[index][0] for index, charge in enumerate(charges) if charge > 0}
        run = simulate_battery(spec, window, grid_first=selected, grid_charge=charges)
    hours = tuple(_local(slot[0]).hour for slot, charge in zip(window, charges) if charge > 0)
    incremental = max(0.0, run.grid_kwh - baseline.grid_kwh)
    if run.end_soc_pct < target_pct - 0.05:
        return PrechargePlan(
            False, target_pct, run.end_soc_pct, None, hours, tuple(charges),
            baseline_soc, "TARGET_UNREACHABLE_IN_WINDOW",
        )
    return PrechargePlan(True, target_pct, run.end_soc_pct, incremental, hours,
                         tuple(charges), baseline_soc)


@dataclass(frozen=True)
class OutagePlan:
    """Tonight's charge target: lowest feasible integer, or the shortfall."""

    from_ts: datetime
    until_ts: datetime
    target_pct: int | None
    reachable: bool
    grid_kwh: float | None
    grid_inr: float | None
    unmet_low_kwh: float
    reserve_cross_at: datetime | None
    soc_at_onset_pct: float | None
    precharge_hours: tuple
    target_low_pct: int | None
    notes: tuple

    def to_wire(self) -> dict:
        from backend.weather import format_rfc3339

        return {
            "from": format_rfc3339(self.from_ts),
            "until": format_rfc3339(self.until_ts),
            "target_pct": self.target_pct,
            "reachable": self.reachable,
            "grid_kwh": self.grid_kwh,
            "grid_inr": self.grid_inr,
            "unmet_low_kwh": self.unmet_low_kwh,
            "reserve_cross_at": (
                format_rfc3339(self.reserve_cross_at) if self.reserve_cross_at else None
            ),
        }


def _outage_feasible(run: BatteryRun, onset: datetime, until: datetime,
                     spec: BatterySpec) -> tuple:
    """Zero unmet load and SOC at or above the warning reserve at every step."""
    steps = run.steps_between(onset, until)
    if not steps:
        return (False, "NO_OUTAGE_HOURS")
    unmet = sum(step.unmet_kwh for step in steps)
    if unmet > FLOAT_SLACK:
        return (False, "UNMET_LOAD")
    if any(step.soc_pct < spec.warn_pct - 1e-6 for step in steps):
        return (False, "BELOW_WARNING_RESERVE")
    return (True, "")


def plan_outage(
    rows,
    spec: BatterySpec,
    load_hourly,
    *,
    clock: datetime,
    tariff_inr_kwh: float | None = None,
    low_sun: bool = False,
    tz=IST,
) -> OutagePlan | None:
    """Enumerate integer targets 0..100 and pick the lowest feasible one.

    Feasibility means a reachable pre-charge and then zero unmet load with the state
    at or above the warning reserve for every outage hour. Nominal is evaluated
    first; the low-sun path is reported separately as ``target_low_pct``.
    """
    if spec is None or not rows:
        return None
    onset, until = outage_window(clock, tz)
    slots = _slots(rows, load_hourly, low=low_sun)
    before = [slot for slot in slots if slot[1] <= onset]
    during = [slot for slot in slots if onset <= slot[0] < until]
    if not during:
        return None

    def _lowest_target() -> tuple:
        for target in range(0, 101):
            pre = plan_precharge(spec, before, onset, target)
            if not pre.reachable:
                continue
            charges = list(pre.charges) if pre.charges else [0.0] * len(before)
            selected = {
                before[index][0]
                for index, charge in enumerate(charges)
                if charge > 0 and index < len(before)
            }
            run = simulate_battery(
                spec, before + during,
                grid_out=(onset, until),
                grid_first=selected or None,
                grid_charge=charges + [0.0] * len(during),
            )
            ok, _ = _outage_feasible(run, onset, until, spec)
            if ok:
                return (target, pre)
        return (None, None)

    target, pre = _lowest_target()
    if target is None:
        # Even a full battery cannot carry the block: report the shortfall honestly.
        full = replace(spec, soc_pct=100.0)
        worst = simulate_battery(full, during, grid_out=(onset, until))
        reason = (
            "unmet demand remains even with a full battery"
            if worst.unmet_kwh > FLOAT_SLACK
            else "no target keeps the warning reserve for the whole block"
        )
        return OutagePlan(
            from_ts=onset,
            until_ts=until,
            target_pct=None,
            reachable=False,
            grid_kwh=None,
            grid_inr=None,
            unmet_low_kwh=worst.unmet_kwh,
            reserve_cross_at=worst.reserve_cross_at,
            soc_at_onset_pct=100.0,
            precharge_hours=(),
            target_low_pct=None,
            notes=("reduce load or arrange backup", reason),
        )
    grid_kwh = pre.grid_kwh if pre.grid_kwh is not None else 0.0
    return OutagePlan(
        from_ts=onset,
        until_ts=until,
        target_pct=target,
        reachable=True,
        grid_kwh=grid_kwh,
        grid_inr=None if tariff_inr_kwh is None else grid_kwh * float(tariff_inr_kwh),
        unmet_low_kwh=0.0,
        reserve_cross_at=None,
        soc_at_onset_pct=pre.soc_at_onset_pct,
        precharge_hours=pre.hours,
        target_low_pct=None,
        notes=(),
    )


def plan_outage_pair(rows, spec, load_hourly, *, clock,
                     tariff_inr_kwh=None, tz=IST):
    """Recommend the higher of the nominal and low-sun feasible targets."""
    nominal = plan_outage(rows, spec, load_hourly, clock=clock,
                          tariff_inr_kwh=tariff_inr_kwh, low_sun=False, tz=tz)
    low = plan_outage(rows, spec, load_hourly, clock=clock,
                      tariff_inr_kwh=tariff_inr_kwh, low_sun=True, tz=tz)
    if nominal is None:
        return low
    if low is None:
        return nominal
    low_target = low.target_pct
    if low_target is None:
        return replace(nominal, target_low_pct=None,
                       notes=nominal.notes + ("low-sun path unreachable",))
    if nominal.target_pct is None or low_target > nominal.target_pct:
        return replace(low, target_low_pct=low_target,
                       notes=low.notes + ("low-sun sensitivity sets the target",))
    return replace(nominal, target_low_pct=low_target)


# --------------------------------------------------------------------------- #
# Tomorrow: flexible appliance load shift
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ShiftPlan:
    start: datetime
    end: datetime
    direct_kwh: float
    baseline_start: datetime
    baseline_end: datetime
    baseline_direct_kwh: float
    grid_savings_inr: float | None
    upper_bound_inr: float | None
    appliance_kwh: float
    hours: tuple
    notes: tuple

    def to_wire(self) -> dict:
        from backend.weather import format_rfc3339

        return {
            "start": format_rfc3339(self.start),
            "end": format_rfc3339(self.end),
            "direct_kwh": self.direct_kwh,
            "grid_savings_inr": self.grid_savings_inr,
            "upper_bound_inr": self.upper_bound_inr,
        }


def _day_hours(rows, day: date, tz=IST) -> dict:
    """Local hour -> nominal kWh for one day, from forecast rows."""
    values = {}
    for row in rows:
        local = _local(row.start, tz)
        if local.date() == day:
            values[local.hour] = row.nominal_kwh
    return values


def plan_load_shift(
    rows,
    spec: BatterySpec | None,
    load_hourly,
    flex,
    *,
    clock: datetime,
    tariff_inr_kwh: float | None = None,
    outage: tuple | None = None,
    tz=IST,
) -> ShiftPlan | None:
    """Best contiguous appliance window tomorrow, earliest on a tie.

    Each candidate hour serves ``min(appliance kWh, max(0, PV - base load))`` directly.
    Rupees use the same SOC simulation for both windows and equal start conditions; if
    an outage covers a window or the end states disagree, only direct solar kWh and a
    labelled upper bound are reported, never a savings figure.
    """
    if not flex or not rows:
        return None
    appliance_kw = float(flex["kw"])
    duration_h = int(flex["duration_h"])
    earliest = int(flex["earliest_start_hour"])
    end_by = int(flex["end_by_hour"])
    baseline_start = int(flex["baseline_start_hour"])
    if earliest + duration_h > end_by:
        return None
    tomorrow = _local(clock, tz).date() + timedelta(days=1)
    pv_by_hour = _day_hours(rows, tomorrow, tz)
    if not pv_by_hour:
        return None

    def _direct(start_hour: int) -> tuple:
        total, hours = 0.0, []
        for offset in range(duration_h):
            hour = start_hour + offset
            pv = pv_by_hour.get(hour)
            if pv is None:
                return (None, ())
            base = float(load_hourly[hour]) if load_hourly else 0.0
            total += min(appliance_kw, max(0.0, pv - base))
            hours.append(hour)
        return (total, tuple(hours))

    best = None
    for start_hour in range(earliest, end_by - duration_h + 1):
        direct, hours = _direct(start_hour)
        if direct is None:
            continue
        if best is None or direct > best[0] + FLOAT_SLACK:
            best = (direct, hours, start_hour)
    if best is None:
        return None
    direct_kwh, hours, start_hour = best
    baseline_direct, baseline_hours = _direct(baseline_start)
    if baseline_direct is None:
        baseline_direct, baseline_hours = 0.0, ()

    midnight = datetime.combine(tomorrow, time(0), tzinfo=tz)
    start = midnight + timedelta(hours=start_hour)
    end = start + timedelta(hours=duration_h)
    notes = []
    grid_savings = None
    if tariff_inr_kwh is not None and spec is not None and load_hourly:
        candidate_slots, baseline_slots = [], []
        for hour in range(24):
            slot_start = midnight + timedelta(hours=hour)
            pv = pv_by_hour.get(hour, 0.0)
            base = float(load_hourly[hour])
            extra = appliance_kw if hour in hours else 0.0
            candidate_slots.append((slot_start, slot_start + HOUR, pv, base + extra))
            base_extra = appliance_kw if hour in baseline_hours else 0.0
            baseline_slots.append((slot_start, slot_start + HOUR, pv, base + base_extra))
        candidate_run = simulate_battery(spec, candidate_slots)
        baseline_run = simulate_battery(spec, baseline_slots)
        covered = outage is not None and (
            _in_window(outage, start) or _in_window(outage, end - HOUR)
            or _in_window(outage, midnight + timedelta(hours=baseline_start))
        )
        soc_gap = abs(candidate_run.end_soc_pct - baseline_run.end_soc_pct)
        if covered:
            notes.append("outage covers a window: savings not comparable")
        if soc_gap > SOC_MATCH_TOLERANCE_PCT:
            notes.append("end SOC differs between windows: savings not comparable")
        if not covered and soc_gap <= SOC_MATCH_TOLERANCE_PCT:
            savings = (baseline_run.grid_kwh - candidate_run.grid_kwh) * float(tariff_inr_kwh)
            upper = float(tariff_inr_kwh) * direct_kwh
            if savings > upper + FLOAT_SLACK:
                notes.append("savings above the direct-solar upper bound: reported as bound only")
            else:
                grid_savings = max(0.0, savings)
    upper_bound = None if tariff_inr_kwh is None else float(tariff_inr_kwh) * direct_kwh
    return ShiftPlan(
        start=start,
        end=end,
        direct_kwh=direct_kwh,
        baseline_start=midnight + timedelta(hours=baseline_start),
        baseline_end=midnight + timedelta(hours=baseline_start + duration_h),
        baseline_direct_kwh=baseline_direct,
        grid_savings_inr=grid_savings,
        upper_bound_inr=upper_bound,
        appliance_kwh=appliance_kw * duration_h,
        hours=hours,
        notes=tuple(notes),
    )


# --------------------------------------------------------------------------- #
# Wash ROI
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class WashPlan:
    wash_at: datetime
    effective_rain_at: datetime | None
    gain_kwh: float
    valued_kwh: float | None
    net_inr: float | None
    no_rain_net_inr: float | None
    break_even_inr: float | None
    no_rain_gain_kwh: float = 0.0
    no_rain_valued_kwh: float | None = None
    horizon_hours: int = 0
    advice: str = "UNKNOWN"
    notes: tuple = ()

    def to_wire(self) -> dict:
        from backend.weather import format_rfc3339

        return {
            "wash_at": format_rfc3339(self.wash_at),
            "effective_rain_at": (
                format_rfc3339(self.effective_rain_at) if self.effective_rain_at else None
            ),
            "gain_kwh": self.gain_kwh,
            "valued_kwh": self.valued_kwh,
            "net_inr": self.net_inr,
            "no_rain_net_inr": self.no_rain_net_inr,
            "break_even_inr": self.break_even_inr,
        }


def next_wash_time(clock: datetime, tz=IST) -> datetime:
    """Next local 08:00; a missed one advances to the following day."""
    local = _local(clock, tz)
    today_wash = datetime.combine(local.date(), time(WASH_HOUR), tzinfo=tz)
    return today_wash if local <= today_wash else today_wash + timedelta(days=1)


def valued_recovery(wash_kwh, wait_kwh, load_kwh) -> float:
    """Flat-tariff valued recovery: only energy that would otherwise be imported.

    ``sum(max(0, min(PV_wash, load) - min(PV_wait, load)))``. No credit for export,
    and none for energy stored unless it is verified to be used.
    """
    total = 0.0
    for washed, waited, load in zip(wash_kwh, wait_kwh, load_kwh):
        total += max(0.0, min(float(washed), float(load)) - min(float(waited), float(load)))
    return total


def rupee_terms(valued_kwh: float, no_rain_valued_kwh: float,
                tariff_inr_kwh: float | None, wash_cost_inr: float | None) -> tuple:
    """``(net, no_rain_net, break_even)`` at a flat tariff; None is unavailable."""
    if tariff_inr_kwh is None:
        return (None, None, None)
    rate = float(tariff_inr_kwh)
    break_even = float(valued_kwh) * rate
    if wash_cost_inr is None:
        return (None, None, break_even)
    cost = float(wash_cost_inr)
    return (float(valued_kwh) * rate - cost,
            float(no_rain_valued_kwh) * rate - cost,
            break_even)


def _ratio_after(reset_at: datetime | None, anchor: datetime | None, when: datetime,
                 rate: float, cap: float) -> float:
    """Declared static ratio at ``when`` for a reset that may or may not have happened."""
    effective = anchor
    if reset_at is not None and when >= reset_at:
        effective = reset_at
    if effective is None or effective > when:
        return 1.0
    dry_days = (when - effective).total_seconds() / 86400.0
    return min(1.0, max(0.0, 1.0 - min(cap, rate * max(0.0, dry_days))))


def plan_wash_roi(
    hours,
    plant: PlantConfig,
    *,
    clock: datetime,
    soil=None,
    load_hourly=None,
    tariff_inr_kwh: float | None = None,
    wash_cost_inr: float | None = None,
    rain_threshold_mm: float = 3.0,
    rain_probability_min_pct: float = RAIN_PROBABILITY_MIN_PCT,
    horizon_hours: int = FORECAST_HOURS,
    tz=IST,
) -> WashPlan | None:
    """Wash-now versus wait-for-rain, plus the conservative rain-does-not-clean case.

    All three scenarios recompute SR, clipping and hourly AC with everything else
    fixed. ``gain_kwh`` is wash minus wait-for-rain; ``no_rain_*`` is the conservative
    case where the forecast rain never cleans the array. Values are 72-hour figures
    and are never annualised.
    """
    from backend.weather import select_whole_intervals

    block = soil or {}
    mode = block.get("mode") or MODE_UNKNOWN
    if mode == MODE_UNKNOWN:
        return None
    anchor = block.get("known_clean_at")
    rate = float(block.get("rate_per_day") or 0.0)
    cap = float(block.get("cap") or 0.0)
    # The configured soil block owns the scenario thresholds when it carries them.
    if block.get("rain_mm") is not None:
        rain_threshold_mm = float(block["rain_mm"])
    if block.get("rain_probability_pct") is not None:
        rain_probability_min_pct = float(block["rain_probability_pct"])
    wash_at = next_wash_time(clock, tz)
    selected = select_whole_intervals(hours, clock, horizon_hours, tz)
    if not selected:
        return None
    effective_rain_at = None
    for hour in selected:
        rain = hour.rain_mm
        if rain is None or float(rain) < rain_threshold_mm:
            continue
        if hour.rain_pct is not None and float(hour.rain_pct) < rain_probability_min_pct:
            continue
        effective_rain_at = hour.end
        break

    def _energy(reset_at, when, gti, tcell) -> float:
        ratio = _ratio_after(reset_at, anchor, when, rate, cap)
        return hour_energy_kwh(gti, tcell, 1.0, plant, ratio)

    wash_total = wait_total = no_rain_total = 0.0
    wash_series, wait_series, dry_series, load_series = [], [], [], []
    for hour in selected:
        gti = float(hour.gti_w_m2)
        tcell = sapm_cell_temperature(gti, float(hour.temp_c), float(hour.wind_m_s),
                                      plant.mount)
        washed = _energy(wash_at, hour.end, gti, tcell)
        waited = _energy(effective_rain_at, hour.end, gti, tcell)
        dry = _energy(None, hour.end, gti, tcell)
        wash_total += washed
        wait_total += waited
        no_rain_total += dry
        wash_series.append(washed)
        wait_series.append(waited)
        dry_series.append(dry)
        load_series.append(_load_at(load_hourly, hour.start, tz))
    gain_kwh = wash_total - wait_total
    no_rain_gain = wash_total - no_rain_total
    valued_kwh = valued_recovery(wash_series, wait_series, load_series)
    no_rain_valued = valued_recovery(wash_series, dry_series, load_series)
    notes = []
    if load_hourly is None:
        notes.append("no load profile: recoverable energy only")
    if tariff_inr_kwh is None:
        notes.append("no tariff: rupee figures unavailable, not zero")
    net, no_rain_net, break_even = rupee_terms(
        valued_kwh, no_rain_valued, tariff_inr_kwh, wash_cost_inr
    )
    advice = "UNKNOWN"
    if no_rain_net is not None:
        if no_rain_net <= 0.0:
            advice = "NO_PAY"
        elif net is not None and net > 0.0:
            advice = "PAY"
        else:
            advice = "WAIT"
    return WashPlan(
        wash_at=wash_at,
        effective_rain_at=effective_rain_at,
        gain_kwh=gain_kwh,
        valued_kwh=valued_kwh if (load_hourly is not None) else None,
        net_inr=net,
        no_rain_net_inr=no_rain_net,
        break_even_inr=break_even,
        no_rain_gain_kwh=no_rain_gain,
        no_rain_valued_kwh=no_rain_valued if (load_hourly is not None) else None,
        horizon_hours=len(selected),
        advice=advice,
        notes=tuple(notes),
    )


# --------------------------------------------------------------------------- #
# Deterministic action code
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ActionDecision:
    code: str
    severity: str
    reasons: tuple = ()

    def __post_init__(self) -> None:
        if self.code not in ACTION_CODES:
            raise ValueError(f"unknown action code: {self.code!r}")
        if self.severity not in ACTION_SEVERITIES:
            raise ValueError(f"unknown severity: {self.severity!r}")

    def to_wire(self) -> dict:
        return {"code": self.code, "severity": self.severity}


def decide_action(*, outage: OutagePlan | None = None, wash: WashPlan | None = None,
                  shift: ShiftPlan | None = None, escalation=None,
                  current_soc_pct: float | None = None) -> ActionDecision:
    """First applicable code in roadmap order; NEEDS_INPUT only when nothing applies.

    The API decides this independently of any language model.
    """
    evaluable = False
    if outage is not None:
        evaluable = True
        if not outage.reachable:
            return ActionDecision("LOAD_REDUCE", "urgent",
                                  ("outage demand cannot be met even with a full battery",))
    if escalation is not None and getattr(escalation, "triggered", False):
        evaluable = True
        return ActionDecision("UNEXPLAINED_REPEAT", "watch", (escalation.reason,))
    if outage is not None and outage.target_pct is not None:
        soc = current_soc_pct if current_soc_pct is not None else outage.soc_at_onset_pct
        if soc is not None and outage.target_pct > soc:
            return ActionDecision(
                "PRECHARGE_ADVISED", "watch",
                (f"target {outage.target_pct}% is above the current state",),
            )
    if wash is not None:
        evaluable = True
        if wash.advice == "PAY":
            return ActionDecision("WASH_QUOTE", "info",
                                  ("both rain scenarios pay for a wash",))
        if wash.advice == "WAIT":
            return ActionDecision("RAIN_WAIT", "info",
                                  ("only the no-rain case pays and rain is forecast",))
    if shift is not None:
        evaluable = True
        if shift.direct_kwh > 0.0:
            return ActionDecision("SHIFT_LOAD", "info",
                                  ("a solar window serves the appliance directly",))
    if not evaluable:
        return ActionDecision("NEEDS_INPUT", "watch",
                              ("no component could be evaluated",))
    return ActionDecision("NO_URGENT_ACTION", "info", ())
