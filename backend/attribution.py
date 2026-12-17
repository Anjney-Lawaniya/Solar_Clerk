# Solar_Clerk/backend/attribution.py
# python -m pytest tests/test_planner.py -q
"""Solar Clerk soiling state, telescoping AC waterfall and healthy-reference score.

Spec: ROADMAP.md section 3 ("Soiling, attribution and reference score") and the
section 8 synthetic cases. Standard library only. Every kWh comes from solar_pv.py;
contract.py supplies the DayEnergy row shape. Pure functions: no network, no clock
reads, no module-level mutable state.

Two soiling models, both declared scenarios rather than fitted coefficients:
  static  SR = 1 - min(cap, rate * dry_days), and SR = 1 tagged unknown whenever
          there is no clean date or the clean date is after the interval.
  hsu     published HSU deposition with math.erf, micrograms converted to grams,
          max(PM10 - PM2.5, 0) so coarse mass can never go negative, and a reset on
          qualifying rain or a logged wash.

The waterfall is four clipping-aware AC estimates from the same plant function:
    C = E(clear POA, 25 C, SR=1)     W = E(weather POA, 25 C, SR=1)
    T = E(weather POA, Tcell, SR=1)  S = E(weather POA, Tcell, SR)
Weather C-W, temperature W-T, dust scenario T-S, unexplained S-Eobs; the four terms
telescope to C-Eobs. Nothing else is subtracted and no dial is fitted to a bad day.

Public surface:
    SoilingState, DayWaterfall, Escalation, ReferenceScore
    static_soiling_ratio, soiling_ratio_at, hsu_deposition_g_m2, hsu_ratio,
    hsu_series, hour_energy_kwh, geometry_from_site, plant_from_site,
    waterfall_terms, daily_waterfall, attribute_history, healthy_tail,
    reference_score, escalation_check
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone

from backend.contract import DayEnergy
from backend.solar_pv import (
    PlantConfig,
    SiteGeometry,
    ac_power_kw,
    clear_sky_hour,
    interval_energy_kwh,
    pvwatts_dc_kw,
    sapm_cell_temperature,
)

MODE_STATIC, MODE_HSU, MODE_UNKNOWN = "static", "hsu", "unknown"
SOIL_MODES = (MODE_STATIC, MODE_HSU, MODE_UNKNOWN)

HSU_RAIN_THRESHOLD_MM = 3.0  # editable scenario threshold, not a guaranteed wash
HSU_MASS_SCALE, HSU_MASS_EXPONENT, HSU_RATIO_SCALE = 0.17, 0.8473, 0.3437
MICROGRAM_TO_GRAM = 1e-6

ELIGIBILITY_KWH_PER_KWP = 0.5   # project choice, not a physical limit
ESCALATION_RESIDUAL = 0.25      # project escalation threshold
ESCALATION_TAIL = 0.10          # one-sided tail bound paired with it
MIN_REFERENCE_DAYS = 14         # fewer matching reference days means no score
MAX_HEALTHY_RESIDUAL = 1.0

IST = timezone(timedelta(hours=5, minutes=30))
HOUR = timedelta(hours=1)


# --------------------------------------------------------------------------- #
# Input adaptation
# --------------------------------------------------------------------------- #


def geometry_from_site(site) -> SiteGeometry:
    """Build the frozen SiteGeometry from a validated contract site dict."""
    if not isinstance(site, dict):
        raise ValueError("site must be a validated contract dict")
    return SiteGeometry(
        lat_deg=float(site["lat"]),
        lon_deg=float(site["lon"]),
        tilt_deg=float(site["tilt_deg"]),
        az_north_deg=float(site["az_north_deg"]),
    )


def plant_from_site(site, soiling_ratio: float = 1.0) -> PlantConfig:
    """Build the frozen PlantConfig from a validated contract site dict."""
    if not isinstance(site, dict):
        raise ValueError("site must be a validated contract dict")
    return PlantConfig(
        dc_kwp=float(site["dc_kwp"]),
        ac_kw=float(site["ac_kw"]),
        mount=str(site["mount"]),
        gamma_c=float(site["gamma_c"]),
        inverter_eff=float(site["inverter_eff"]),
        soiling_ratio=float(soiling_ratio),
    )


def _as_datetime(value, field="time") -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{field} must be a timezone-aware datetime")
    return value


def _coerce_observations(rows) -> dict:
    """Normalize observed daily energy into ``{date: kWh}``; duplicates are refused."""
    observed: dict = {}
    if rows is None:
        return observed
    if isinstance(rows, dict):
        items = list(rows.items())
    else:
        items = []
        for row in rows:
            if isinstance(row, DayEnergy):
                items.append((row.date, row.energy_kwh))
            elif isinstance(row, dict):
                items.append((row["date"], row["energy_kwh"]))
            else:
                key, value = row
                items.append((key, value))
    for key, value in items:
        day = date.fromisoformat(key) if isinstance(key, str) else key
        if not isinstance(day, date):
            raise ValueError("observed dates must be date or YYYY-MM-DD")
        if day in observed:
            raise ValueError(f"duplicate observed day: {day.isoformat()}")
        energy = float(value)
        if not math.isfinite(energy) or energy < 0.0:
            raise ValueError("observed energy must be finite and non-negative")
        observed[day] = energy
    return observed


# --------------------------------------------------------------------------- #
# Static declared soiling
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SoilingState:
    """One soiling evaluation: ratio plus how it was obtained."""

    mode: str
    ratio: float
    mass_g_m2: float | None = None
    reset_reason: str | None = None
    held: bool = False
    deposited_g_m2: float = 0.0

    @property
    def known(self) -> bool:
        return self.mode != MODE_UNKNOWN

    @property
    def loss_fraction(self) -> float | None:
        return None if not self.known else max(0.0, 1.0 - self.ratio)


def static_soiling_ratio(
    soil,
    at: datetime,
    *,
    last_reset_at: datetime | None = None,
    mode: str | None = None,
) -> SoilingState:
    """Declared static scenario: ``SR = 1 - min(cap, rate * dry_days)``.

    ``dry_days`` is elapsed days since the last known clean or effective-rain reset.
    With no clean date, an unknown mode, or a clean date after the interval, the
    ratio is 1 and tagged unknown: the loss is unavailable, not zero.
    """
    at = _as_datetime(at, "at")
    block = soil or {}
    if mode is None:
        mode = block.get("mode") or MODE_STATIC
    if mode not in SOIL_MODES:
        raise ValueError(f"unknown soil mode: {mode!r}")
    if mode == MODE_UNKNOWN:
        return SoilingState(MODE_UNKNOWN, 1.0)
    known_clean_at = block.get("known_clean_at")
    reset_at = last_reset_at if last_reset_at is not None else known_clean_at
    if reset_at is None:
        return SoilingState(MODE_UNKNOWN, 1.0)
    reset_at = _as_datetime(reset_at, "known_clean_at")
    if reset_at > at:
        # A clean date in the future proves nothing about this interval; never
        # back-project a state from a wash that has not happened.
        return SoilingState(MODE_UNKNOWN, 1.0)
    rate = float(block.get("rate_per_day") or 0.0)
    cap = float(block.get("cap") or 0.0)
    if not (math.isfinite(rate) and rate >= 0.0 and math.isfinite(cap)):
        raise ValueError("rate_per_day must be finite and non-negative")
    dry_days = (at - reset_at).total_seconds() / 86400.0
    ratio = 1.0 - min(max(cap, 0.0), rate * max(0.0, dry_days))
    return SoilingState(mode, min(1.0, max(0.0, ratio)))


def soiling_ratio_at(soil, at: datetime, *, last_reset_at=None) -> SoilingState:
    """Dispatch on the declared mode; HSU state is supplied by :func:`hsu_series`."""
    block = soil or {}
    mode = block.get("mode") or MODE_UNKNOWN
    if mode == MODE_HSU:
        # A single point cannot carry HSU mass: without the hourly series the state
        # is unknown rather than silently downgraded to the static scenario.
        return SoilingState(MODE_UNKNOWN, 1.0)
    return static_soiling_ratio(block, at, last_reset_at=last_reset_at, mode=mode)


# --------------------------------------------------------------------------- #
# HSU soiling (published equations, pure Python)
# --------------------------------------------------------------------------- #


def hsu_deposition_g_m2(
    pm10_ug_m3: float | None,
    pm25_ug_m3: float | None,
    dt_seconds: float,
    tilt_deg: float,
) -> float | None:
    """Mass deposited in one dry interval, g/m2.

    ``(0.0009*PM2.5 + 0.004*max(PM10-PM2.5, 0)) * 1e-6 * dt_sec * cos(tilt)``.
    Missing PM is a gap: ``None``, never a zero increment.
    """
    if pm10_ug_m3 is None or pm25_ug_m3 is None:
        return None
    if not math.isfinite(pm10_ug_m3) or not math.isfinite(pm25_ug_m3):
        return None
    if dt_seconds < 0.0:
        raise ValueError("dt_seconds must be non-negative")
    fine = max(0.0, float(pm25_ug_m3))
    coarse = max(float(pm10_ug_m3) - float(pm25_ug_m3), 0.0)
    return (
        (0.0009 * fine + 0.004 * coarse)
        * MICROGRAM_TO_GRAM
        * dt_seconds
        * math.cos(math.radians(tilt_deg))
    )


def hsu_ratio(mass_g_m2: float) -> float:
    """``SR = 1 - 0.3437 * erf(0.17 * m**0.8473)``; clean mass 0 gives SR 1."""
    if mass_g_m2 <= 0.0:
        return 1.0
    loss = HSU_RATIO_SCALE * math.erf(HSU_MASS_SCALE * mass_g_m2 ** HSU_MASS_EXPONENT)
    return min(1.0, max(0.0, 1.0 - loss))


def hsu_series(
    hours,
    tilt_deg: float,
    *,
    known_clean_at: datetime | None = None,
    rain_threshold_mm: float = HSU_RAIN_THRESHOLD_MM,
    wash_at: datetime | None = None,
    initial_mass_g_m2: float = 0.0,
) -> tuple:
    """Accumulate HSU mass hour by hour, resetting on qualifying rain or a wash.

    ``hours`` must be ordered by right edge and each carry ``pm10_ug_m3``,
    ``pm25_ug_m3`` and ``rain_mm``. A missing PM hour holds the previous state and
    is flagged; it never contributes a zero increment. A known clean date after the
    first hour leaves the earlier state unknown.
    """
    if not math.isfinite(tilt_deg) or not 0.0 <= tilt_deg <= 90.0:
        raise ValueError("tilt_deg must be in [0, 90]")
    states = []
    mass = max(0.0, float(initial_mass_g_m2))
    anchor = known_clean_at
    for hour in hours:
        end = _as_datetime(hour.end, "hour.end")
        rain = getattr(hour, "rain_mm", None)
        qualifying = rain is not None and float(rain) >= rain_threshold_mm
        washed = wash_at is not None and end == wash_at
        if anchor is not None and end <= anchor:
            # Before the verified clean point nothing is known about the state.
            states.append(SoilingState(MODE_UNKNOWN, 1.0, None, None, False, 0.0))
            continue
        if washed or qualifying:
            states.append(
                SoilingState(
                    MODE_HSU, 1.0, 0.0, "wash" if washed else "rain", False, 0.0
                )
            )
            mass = 0.0
            continue
        increment = hsu_deposition_g_m2(
            getattr(hour, "pm10_ug_m3", None),
            getattr(hour, "pm25_ug_m3", None),
            (end - (end - HOUR)).total_seconds(),
            tilt_deg,
        )
        if increment is None:
            states.append(
                SoilingState(MODE_HSU, hsu_ratio(mass), mass, None, True, 0.0)
            )
            continue
        mass += increment
        states.append(SoilingState(MODE_HSU, hsu_ratio(mass), mass, None, False, increment))
    return tuple(states)


# --------------------------------------------------------------------------- #
# Telescoping waterfall
# --------------------------------------------------------------------------- #


def hour_energy_kwh(
    poa_w_m2: float,
    tcell_c: float,
    duration_h: float,
    plant: PlantConfig,
    soiling_ratio: float = 1.0,
) -> float:
    """One interval of AC energy from the same plant function everywhere.

    Identical arithmetic to solar_pv.plant_step, but with the cell temperature or the
    soiling ratio pinned by the waterfall term being evaluated.
    """
    pdc_kw = pvwatts_dc_kw(
        poa_w_m2, tcell_c, plant.dc_kwp, plant.gamma_c, soiling_ratio
    )
    pac_kw = ac_power_kw(pdc_kw, plant.ac_kw, plant.inverter_eff)
    return interval_energy_kwh(pac_kw, duration_h)


@dataclass(frozen=True)
class DayWaterfall:
    """One local day of the section 5 history row, with signed terms."""

    date: str
    obs_kwh: float | None
    clear_kwh: float
    wx25_kwh: float
    wx_temp_kwh: float
    expected_kwh: float
    residual_kwh: float | None
    residual_fraction: float | None
    healthy_tail: float | None
    reference_n: int
    eligible: bool
    soiling_mode: str
    soiling_ratio: float
    hours_used: int
    ineligible_reason: str | None = None

    @property
    def weather_kwh(self) -> float:
        """Modelled atmospheric loss C-W (negative means weather helped)."""
        return self.clear_kwh - self.wx25_kwh

    @property
    def temperature_kwh(self) -> float:
        """Thermal term W-T; a cold hour keeps its gain with a negative sign."""
        return self.wx25_kwh - self.wx_temp_kwh

    @property
    def soiling_kwh(self) -> float:
        """Declared dust term T-S."""
        return self.wx_temp_kwh - self.expected_kwh

    @property
    def unexplained_kwh(self) -> float | None:
        """S-Eobs, the only term that is not explained by the model."""
        return self.residual_kwh

    @property
    def telescoped_kwh(self) -> float | None:
        """C-Eobs, which the four terms must sum to exactly."""
        if self.obs_kwh is None:
            return None
        return self.clear_kwh - self.obs_kwh

    def to_wire(self) -> dict:
        return {
            "date": self.date,
            "obs_kwh": self.obs_kwh,
            "clear_kwh": self.clear_kwh,
            "wx25_kwh": self.wx25_kwh,
            "wx_temp_kwh": self.wx_temp_kwh,
            "expected_kwh": self.expected_kwh,
            "residual_kwh": self.residual_kwh,
            "residual_fraction": self.residual_fraction,
            "healthy_tail": self.healthy_tail,
            "reference_n": self.reference_n,
        }


def waterfall_terms(
    clear_kwh: float,
    wx25_kwh: float,
    wx_temp_kwh: float,
    expected_kwh: float,
    obs_kwh: float | None,
    *,
    day: str = "",
    dc_kwp: float | None = None,
    soiling_mode: str = MODE_STATIC,
    soiling_ratio: float = 1.0,
    hours_used: int = 24,
    geometry_known: bool = True,
    reference=(),
) -> DayWaterfall:
    """Assemble the four terms and decide eligibility for the residual.

    The section 8 case ``[15, 10, 9.5, 9.2, 8]`` yields losses ``[5, 0.5, 0.3, 1.2]``.
    A fractional residual exists only on an eligible day: complete aligned weather,
    an observed day, known geometry and ``S / DC_kWp >= 0.5``.
    """
    for name, value in (
        ("clear_kwh", clear_kwh),
        ("wx25_kwh", wx25_kwh),
        ("wx_temp_kwh", wx_temp_kwh),
        ("expected_kwh", expected_kwh),
    ):
        if not math.isfinite(float(value)) or float(value) < 0.0:
            raise ValueError(f"{name} must be finite and non-negative")
    residual = None if obs_kwh is None else float(expected_kwh) - float(obs_kwh)
    eligible, reason = True, None
    if obs_kwh is None:
        eligible, reason = False, "NO_OBSERVATION"
    elif not geometry_known:
        eligible, reason = False, "UNKNOWN_GEOMETRY"
    elif dc_kwp is None or dc_kwp <= 0.0:
        eligible, reason = False, "UNKNOWN_GEOMETRY"
    elif float(expected_kwh) / float(dc_kwp) < ELIGIBILITY_KWH_PER_KWP:
        eligible, reason = False, "BELOW_ELIGIBILITY_FLOOR"
    elif float(expected_kwh) <= 0.0:
        eligible, reason = False, "NO_EXPECTED_ENERGY"
    fraction = None
    if eligible and float(expected_kwh) > 0.0:
        fraction = float(residual) / float(expected_kwh)
    return DayWaterfall(
        date=day,
        obs_kwh=None if obs_kwh is None else float(obs_kwh),
        clear_kwh=float(clear_kwh),
        wx25_kwh=float(wx25_kwh),
        wx_temp_kwh=float(wx_temp_kwh),
        expected_kwh=float(expected_kwh),
        residual_kwh=residual,
        residual_fraction=fraction,
        healthy_tail=healthy_tail(fraction, reference) if eligible else None,
        reference_n=len(tuple(reference)) if eligible else 0,
        eligible=eligible,
        soiling_mode=soiling_mode,
        soiling_ratio=float(soiling_ratio),
        hours_used=hours_used,
        ineligible_reason=reason,
    )


def daily_waterfall(
    hours,
    plant: PlantConfig,
    site: SiteGeometry,
    obs_kwh: float | None,
    *,
    day: date,
    soiling_ratio: float = 1.0,
    soiling_mode: str = MODE_STATIC,
    complete: bool = True,
    reference=(),
    duration_h: float = 1.0,
) -> DayWaterfall:
    """Compute C, W, T, S for one local day from its aligned hourly weather."""
    clear_total = wx25_total = wx_temp_total = expected_total = 0.0
    for hour in hours:
        start_utc = hour.start.astimezone(timezone.utc)
        clear_poa = clear_sky_hour(site, start_utc).mean_poa_w_m2
        gti = float(hour.gti_w_m2)
        tcell = sapm_cell_temperature(
            gti, float(hour.temp_c), float(hour.wind_m_s), plant.mount
        )
        clear_total += hour_energy_kwh(clear_poa, 25.0, duration_h, plant, 1.0)
        wx25_total += hour_energy_kwh(gti, 25.0, duration_h, plant, 1.0)
        wx_temp_total += hour_energy_kwh(gti, tcell, duration_h, plant, 1.0)
        expected_total += hour_energy_kwh(gti, tcell, duration_h, plant, soiling_ratio)
    result = waterfall_terms(
        clear_total,
        wx25_total,
        wx_temp_total,
        expected_total,
        obs_kwh,
        day=day.isoformat(),
        dc_kwp=plant.dc_kwp,
        soiling_mode=soiling_mode,
        soiling_ratio=soiling_ratio,
        hours_used=len(hours),
        reference=reference,
    )
    if not complete:
        return replace(
            result,
            eligible=False,
            residual_fraction=None,
            healthy_tail=None,
            reference_n=0,
            ineligible_reason="INCOMPLETE_DAY",
        )
    return result


def attribute_history(
    hours,
    site_block,
    observed,
    soil=None,
    *,
    reference=(),
    tz=IST,
) -> tuple:
    """Build the ordered ``history_days`` ledger from aligned hours and readings.

    One row per observed local day. A day whose weather is incomplete is reported
    ineligible rather than integrated from a partial set, and a day with no aligned
    hours at all is omitted here: the API raises ``MISSING_WEATHER`` for it instead
    of presenting a zero-filled row.
    """
    from backend.weather import hours_for_local_day, is_complete_day

    geometry = geometry_from_site(site_block)
    plant = plant_from_site(site_block)
    readings = _coerce_observations(observed)
    reference = tuple(float(value) for value in reference)
    if reference and len(reference) < MIN_REFERENCE_DAYS:
        reference = ()
    results = []
    for day in sorted(readings):
        day_hours = hours_for_local_day(hours, day, tz)
        if not day_hours:
            continue
        state = soiling_ratio_at(soil, datetime(day.year, day.month, day.day, tzinfo=tz))
        results.append(
            daily_waterfall(
                day_hours,
                plant,
                geometry,
                readings.get(day),
                day=day,
                soiling_ratio=state.ratio,
                soiling_mode=state.mode,
                complete=is_complete_day(hours, day, tz),
                reference=reference,
            )
        )
    return tuple(results)


# --------------------------------------------------------------------------- #
# Healthy-reference exceedance
# --------------------------------------------------------------------------- #


def healthy_tail(residual_fraction: float | None, reference) -> float | None:
    """One-sided rank ``p_tail = (1 + count(r_ref >= r)) / (n + 1)``.

    Requires at least 14 matching complete healthy-reference days, ties inclusive.
    This is a healthy-reference exceedance, never ``1 - p_tail`` as a fault
    probability. With no usable reference the score is null, not a default.
    """
    if residual_fraction is None:
        return None
    if not math.isfinite(residual_fraction):
        return None
    values = [float(value) for value in (reference or ())]
    values = [value for value in values if math.isfinite(value)]
    if len(values) < MIN_REFERENCE_DAYS:
        return None
    at_or_above = sum(1 for value in values if value >= residual_fraction)
    return (1.0 + at_or_above) / (len(values) + 1.0)


@dataclass(frozen=True)
class ReferenceScore:
    """A ranked comparison against a declared healthy sample."""

    p_tail: float | None
    n: int
    label: str

    @property
    def available(self) -> bool:
        return self.p_tail is not None


def reference_score(residual_fraction, reference, *, synthetic: bool = False) -> ReferenceScore:
    """Label the exceedance honestly, including its sample size and origin."""
    values = tuple(float(value) for value in (reference or ()))
    tail = healthy_tail(residual_fraction, values)
    if tail is None:
        return ReferenceScore(None, len(values), "healthy-reference unavailable")
    origin = "simulated" if synthetic else "presumed non-fault"
    return ReferenceScore(
        tail, len(values), f"healthy-reference exceedance, n={len(values)} ({origin})"
    )


@dataclass(frozen=True)
class Escalation:
    """The project escalation rule outcome; a check suggestion, not a diagnosis."""

    triggered: bool
    days: tuple = ()
    residuals: tuple = ()
    p_tail: float | None = None
    reason: str = ""

    @property
    def wording(self) -> str:
        if self.triggered:
            return "unexplained gap persists; installer check suggested"
        return "no escalation"


def escalation_check(days, *, threshold: float = ESCALATION_RESIDUAL,
                     tail_limit: float = ESCALATION_TAIL) -> Escalation:
    """``r >= 0.25`` on two consecutive eligible local days.

    When a compatible reference exists the same two days must also satisfy
    ``p_tail <= 0.10``. Without a reference the rule fires on the residual alone and
    the wording stays "installer check suggested".
    """
    if not math.isfinite(threshold) or not 0.0 < threshold <= 1.0:
        raise ValueError("threshold must be in (0, 1]")
    eligible = [day for day in days if day.eligible and day.residual_fraction is not None]
    for index in range(len(eligible) - 1):
        first, second = eligible[index], eligible[index + 1]
        if date.fromisoformat(second.date) - date.fromisoformat(first.date) != timedelta(days=1):
            continue
        if first.residual_fraction < threshold or second.residual_fraction < threshold:
            continue
        tails = [day.healthy_tail for day in (first, second)]
        if all(tail is not None for tail in tails):
            if max(tails) > tail_limit:
                continue
            return Escalation(
                True,
                (first.date, second.date),
                (first.residual_fraction, second.residual_fraction),
                max(tails),
                "two consecutive days above the residual threshold with a matching reference",
            )
        return Escalation(
            True,
            (first.date, second.date),
            (first.residual_fraction, second.residual_fraction),
            None,
            "two consecutive days above the residual threshold; no matching reference",
        )
    return Escalation(False)
