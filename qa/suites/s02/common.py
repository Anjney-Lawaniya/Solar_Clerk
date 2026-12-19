"""Fixtures for Suite 2: synthetic hours, slots, forecasts and one plant.

Everything here is built from numbers written in this file, so a probe's expected
value can be worked out by hand from the same page. No fixture reads data/ or the
network, and the random series is seeded, so two runs compute the same numbers.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from backend.attribution import geometry_from_site, plant_from_site
from backend.planner import BatterySpec, ForecastRow
from backend.weather import WeatherHour

IST = timezone(timedelta(hours=5, minutes=30))
H = timedelta(hours=1)

SITE = {
    "lat": 28.61, "lon": 77.21, "alt_m": 217.0, "tilt_deg": 25.0,
    "az_north_deg": 180.0, "dc_kwp": 3.0, "ac_kw": 3.0,
    "mount": "open_rack_glass_polymer", "gamma_c": -0.0047, "inverter_eff": 0.96,
}

# Clear-sky-ish hourly GTI for a 3 kWp array, by local hour of the day.
GTI_BY_HOUR = {5: 20, 6: 50, 7: 150, 8: 300, 9: 500, 10: 700, 11: 850, 12: 900,
               13: 850, 14: 700, 15: 500, 16: 300, 17: 120, 18: 30}


def at(year=2024, month=1, day=14, hour=13, minute=0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=IST)


def spec(**over) -> BatterySpec:
    values = {"capacity_kwh": 7.0, "soc_pct": 60.0, "floor_pct": 20.0,
              "warn_pct": 30.0, "charge_kw": 2.0, "discharge_kw": 2.0,
              "eta_charge": 0.95, "eta_discharge": 0.95,
              "grid_charge_allowed": True}
    values.update(over)
    return BatterySpec(**values)


def slot(when: datetime, pv_kwh: float, load_kwh: float) -> tuple:
    return (when, when + H, float(pv_kwh), float(load_kwh))


def slots(clock: datetime, count: int, pv=None, load=0.3) -> list:
    """Whole-hour slots from the clock, PV from the table unless a number is given."""
    start = clock.replace(minute=0, second=0, microsecond=0)
    out = []
    for index in range(count):
        when = start + index * H
        energy = GTI_BY_HOUR.get(when.hour, 0) / 1000.0 * 3.0 if pv is None else pv
        out.append(slot(when, energy, load))
    return out


def random_slots(clock: datetime, count: int = 72, seed: int = 7) -> list:
    rng = random.Random(seed)
    start = clock.replace(minute=0, second=0, microsecond=0)
    return [slot(start + index * H, rng.uniform(0.0, 2.5), rng.uniform(0.1, 2.0))
            for index in range(count)]


def forecast_rows(clock: datetime, count: int = 72, scale: float = 1.0,
                  low_factor: float = 0.75) -> list:
    """ForecastRow series for the outage and shift planners, from the GTI table."""
    start = clock.replace(minute=0, second=0, microsecond=0)
    rows = []
    for index in range(count):
        end = start + (index + 1) * H
        nominal = GTI_BY_HOUR.get((end - H).hour, 0) / 1000.0 * 3.0 * scale
        rows.append(ForecastRow(end=end, nominal_kwh=nominal,
                                low_kwh=nominal * low_factor))
    return rows


def weather_hours(clock: datetime, count: int = 96, rain_at=None, rain_mm=5.0,
                  rain_pct=80.0, temp_c=30.0, wind_m_s=1.5) -> tuple:
    """WeatherHour series, one rain event at a chosen interval end."""
    start = clock.replace(minute=0, second=0, microsecond=0) + H
    out = []
    for index in range(count):
        end = start + index * H
        rain = rain_mm if (rain_at is not None and end == rain_at) else 0.0
        pct = rain_pct if (rain_at is not None and end == rain_at) else 0.0
        out.append(WeatherHour(end=end, gti_w_m2=float(GTI_BY_HOUR.get((end - H).hour, 0)),
                               temp_c=temp_c, wind_m_s=wind_m_s, rain_mm=rain,
                               rain_pct=pct, visible_m=10000.0))
    return tuple(out)


def plant():
    return plant_from_site(SITE)


def geometry():
    return geometry_from_site(SITE)


SOIL = {"mode": "static", "known_clean_at": at(2024, 1, 9, 8), "rate_per_day": 0.002,
        "cap": 0.1, "rain_mm": 3.0, "rain_probability_pct": 60.0}

FLEX = {"kw": 1.5, "duration_h": 1, "earliest_start_hour": 8, "end_by_hour": 17,
        "baseline_start_hour": 19}


def preset_body(preset_id="delhi-fog", **extra) -> dict:
    body = {"v": 1, "source": {"kind": "preset", "preset_id": preset_id},
            "save_evidence": False, "tariff_inr_kwh": None}
    body.update(extra)
    return body


def close(a, b, tolerance=1e-9) -> bool:
    try:
        return abs(float(a) - float(b)) <= tolerance
    except (TypeError, ValueError):
        return False
