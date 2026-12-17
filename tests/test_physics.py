"""Physics contract tests for Solar Clerk (ROADMAP.md sections 3 and 8).

Run from the repository root:
    python -m pytest tests/test_physics.py -q
Also runs with no pytest installed:
    python tests/test_physics.py
"""

from __future__ import annotations

import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.solar_pv import (
    MOUNT_CLOSE_MOUNT_GLASS_GLASS,
    MOUNT_OPEN_RACK_GLASS_POLYMER,
    PlantConfig,
    SiteGeometry,
    ac_power_kw,
    clear_sky_day,
    clear_sky_hour,
    erbs_decomposition,
    erbs_diffuse_fraction,
    extraterrestrial_normal_irradiance,
    haurwitz_ghi,
    interval_energy_kwh,
    noaa_sun_position,
    plane_of_array_irradiance,
    plant_step,
    pvwatts_dc_kw,
    sapm_cell_temperature,
    temperature_multiplier,
)

DELHI = SiteGeometry(lat_deg=28.61, lon_deg=77.21, tilt_deg=25.0, az_north_deg=180.0)
IST = timezone(timedelta(hours=5, minutes=30))


def _ist(hour, minute=0, day=21, month=12, year=2026):
    return datetime(year, month, day, hour, minute, tzinfo=IST)


def test_night_is_exactly_zero():
    """No positive night energy, and the horizon is a hard cutoff."""
    assert haurwitz_ghi(0.0) == 0.0
    assert haurwitz_ghi(-0.2) == 0.0
    sun = noaa_sun_position(_ist(1, 30).astimezone(timezone.utc), 28.61, 77.21)
    assert sun.cos_zenith < 0.0
    night = clear_sky_hour(DELHI, _ist(1, 0).astimezone(timezone.utc))
    assert night.mean_ghi_w_m2 == 0.0
    assert night.mean_poa_w_m2 == 0.0
    step = plant_step(0.0, 12.0, 1.0, 1.0, PlantConfig(3.0, 3.0))
    assert step is not None and step.energy_kwh == 0.0


def test_known_declination_and_noon_zenith():
    """Solstice declination and Delhi solar-noon zenith match the geometry."""
    sun = noaa_sun_position(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc), 28.61, 77.21)
    assert abs(sun.declination_deg - (-23.44)) < 0.05
    eq_minutes = sun.equation_of_time_min
    noon_utc = datetime(2026, 12, 21, tzinfo=timezone.utc) + timedelta(
        minutes=720.0 - eq_minutes - 4.0 * 77.21)
    noon = noaa_sun_position(noon_utc, 28.61, 77.21)
    assert abs(noon.hour_angle_deg) < 0.05
    assert abs(noon.zenith_deg - (28.61 + 23.44)) < 0.1
    assert abs(noon.azimuth_deg - 180.0) < 0.5


def test_azimuth_quadrant_east_then_west():
    """Morning sun is east of the meridian, evening sun is west of it."""
    morning = noaa_sun_position(_ist(9, 0).astimezone(timezone.utc), 28.61, 77.21)
    evening = noaa_sun_position(_ist(16, 0).astimezone(timezone.utc), 28.61, 77.21)
    assert 0.0 < morning.azimuth_deg < 180.0
    assert 180.0 < evening.azimuth_deg < 360.0


def test_plane_of_array_known_cases():
    """Horizontal transposition, and a 60 degree sun on a 30 degree tilted panel."""
    horizontal = plane_of_array_irradiance(800.0, 100.0, 700.0, 0.5, 180.0, 0.0, 180.0)
    assert abs(horizontal - (800.0 * 0.5 + 100.0)) < 1e-9
    tilted = plane_of_array_irradiance(800.0, 0.0, 0.0, 0.5, 180.0, 30.0, 180.0)
    assert abs(tilted - 800.0 * math.cos(math.radians(30.0))) < 1e-9
    back_facing = plane_of_array_irradiance(800.0, 0.0, 0.0, 0.5, 180.0, 30.0, 0.0)
    assert back_facing < 1e-12


def test_erbs_branch_boundaries():
    """The three Erbs branches meet the roadmap's coefficients at 0.22 and 0.80."""
    assert abs(erbs_diffuse_fraction(0.10) - (1.0 - 0.09 * 0.10)) < 1e-12
    assert abs(erbs_diffuse_fraction(0.22) - 0.9802) < 1e-12
    polynomial = 0.9511 - 0.1604 * 0.80 + 4.388 * 0.64 - 16.638 * 0.512 + 12.336 * 0.4096
    assert abs(erbs_diffuse_fraction(0.80) - polynomial) < 1e-9
    assert abs(erbs_diffuse_fraction(0.80) - 0.16527) < 1e-4
    assert erbs_diffuse_fraction(0.81) == 0.165
    assert erbs_diffuse_fraction(1.7) == 0.165
    result = erbs_decomposition(500.0, 0.75, 355)
    assert 0.0 <= result.clearness_index <= 1.0
    assert abs(result.dni_w_m2 * 0.75 + result.dhi_w_m2 - 500.0) < 1e-9
    assert abs(extraterrestrial_normal_irradiance(1) - 1414.0) < 5.0


def test_erbs_high_zenith_rule():
    """Above 87 degrees all GHI is treated as diffuse with zero beam."""
    cos_zenith = math.cos(math.radians(88.0))
    result = erbs_decomposition(120.0, cos_zenith, 355)
    assert result.dni_w_m2 == 0.0
    assert result.dhi_w_m2 == 120.0


def test_sapm_cell_temperature_both_constructions():
    """Both SAPM coefficient sets follow the formula; neither is the default for the other."""
    open_rack = sapm_cell_temperature(1000.0, 25.0, 1.0, MOUNT_OPEN_RACK_GLASS_POLYMER)
    close_mount = sapm_cell_temperature(1000.0, 25.0, 1.0, MOUNT_CLOSE_MOUNT_GLASS_GLASS)
    assert abs(open_rack - (25.0 + 1000.0 * math.exp(-3.635) + 3.0)) < 1e-9
    assert abs(close_mount - (25.0 + 1000.0 * math.exp(-3.0271) + 1.0)) < 1e-9
    # At 1 m/s the glass/glass laminate runs hotter than the open-rack module.
    assert close_mount > open_rack > 25.0


def test_cold_temperature_gain_is_not_clamped():
    """A colder cell keeps its gain above 1.0; it is never clipped to 1."""
    assert temperature_multiplier(25.0) == 1.0
    assert temperature_multiplier(5.0) == 1.0 + (-0.0047) * (5.0 - 25.0)
    assert temperature_multiplier(5.0) > 1.0
    assert temperature_multiplier(80.0) < 1.0
    assert pvwatts_dc_kw(1000.0, 5.0, 3.0) > 3.0


def test_pvwatts_and_ac_reference_values():
    """ROADMAP section 8: 3 kWp at 1000 W/m2 gives 2.88 kWh, 2.74464 kWh at 35 C."""
    assert pvwatts_dc_kw(1000.0, 25.0, 3.0) == 3.0
    assert abs(ac_power_kw(3.0, 3.0, 0.96) - 2.88) < 1e-12
    at_35 = ac_power_kw(pvwatts_dc_kw(1000.0, 35.0, 3.0), 3.0, 0.96)
    assert abs(at_35 - 2.74464) < 1e-9
    assert abs(interval_energy_kwh(2.88, 1.0) - 2.88) < 1e-12


def test_ac_clip_caps_energy():
    """A 2 kW inverter clips a 3 kW array, and energy follows the duration."""
    assert ac_power_kw(3.0, 2.0, 0.96) == 2.0
    assert interval_energy_kwh(ac_power_kw(3.0, 2.0, 0.96), 1.0) == 2.0
    assert abs(interval_energy_kwh(2.0, 0.5) - 1.0) < 1e-12
    step = plant_step(1000.0, 25.0, 1.0, 1.0, PlantConfig(3.0, 2.0))
    assert step is not None and step.energy_kwh <= 2.0


def test_missing_weather_is_a_gap_not_a_zero():
    """A missing energy-critical input returns None rather than 0 kWh."""
    plant = PlantConfig(3.0, 3.0)
    assert plant_step(None, 20.0, 2.0, 1.0, plant) is None
    assert plant_step(700.0, None, 2.0, 1.0, plant) is None
    assert plant_step(700.0, 20.0, None, 1.0, plant) is None


def test_clear_sky_day_peaks_near_solar_noon():
    """A winter clear day peaks around local noon and stays zero at night."""
    start = _ist(0, 0).astimezone(timezone.utc) - timedelta(minutes=30)
    hours = clear_sky_day(DELHI, start, 24)
    assert len(hours) == 24
    poa = [hour.mean_poa_w_m2 for hour in hours]
    assert max(poa) > 500.0
    assert poa.index(max(poa)) in (11, 12, 13)  # local solar noon
    assert all(value == 0.0 for value in poa[:3])
    assert sum(poa) / 1000.0 > 3.0


def test_soiling_ratio_scales_dc():
    """Soiling reduces DC output linearly and never below zero."""
    clean = plant_step(800.0, 25.0, 1.0, 1.0, PlantConfig(3.0, 3.0, soiling_ratio=1.0))
    dusty = plant_step(800.0, 25.0, 1.0, 1.0, PlantConfig(3.0, 3.0, soiling_ratio=0.9))
    assert clean is not None and dusty is not None
    assert abs(dusty.energy_kwh / clean.energy_kwh - 0.9) < 1e-9


if __name__ == "__main__":
    failures = 0
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            try:
                function()
                print(f"PASS {name}")
            except AssertionError as error:
                failures += 1
                print(f"FAIL {name}: {error}")
    raise SystemExit(1 if failures else 0)
