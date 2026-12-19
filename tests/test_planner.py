# Solar_Clerk/tests/test_planner.py
# python -m pytest tests/test_planner.py -q
"""Planner and attribution contract tests for Solar Clerk (ROADMAP.md sections 3, 5, 8).

Run from the repository root:
    python -m pytest tests/test_planner.py -q
Also runs with no pytest installed:
    python tests/test_planner.py

Every case below is a section 8 synthetic case. Inputs are invented test values, not
sourced measurements.
"""

from __future__ import annotations

import json
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import attribution, planner, weather
from backend.contract import ContractError, check_rows_not_future, parse_csv

IST = timezone(timedelta(hours=5, minutes=30))

SITE = {
    "lat": 28.61,
    "lon": 77.21,
    "alt_m": 217.0,
    "tilt_deg": 25.0,
    "az_north_deg": 180.0,
    "dc_kwp": 3.0,
    "ac_kw": 3.0,
    "mount": "open_rack_glass_polymer",
    "gamma_c": -0.0047,
    "inverter_eff": 0.96,
}
LOAD = (
    0.2, 0.2, 0.2, 0.2, 0.2, 0.2, 0.3, 0.5, 0.4, 0.3, 0.3, 0.4,
    0.5, 0.5, 0.4, 0.4, 0.5, 0.6, 0.7, 0.8, 0.7, 0.5, 0.4, 0.3,
)
FLAT_LOAD = (0.4,) * 24
NIGHT_LOAD = (
    0.15, 0.15, 0.15, 0.15, 0.15, 0.15, 0.3, 0.5, 0.4, 0.3, 0.3, 0.4,
    0.5, 0.5, 0.4, 0.4, 0.5, 0.3, 0.3, 0.25, 0.25, 0.2, 0.2, 0.2,
)
SOIL = {
    "mode": "static",
    "known_clean_at": datetime(2026, 12, 6, 8, 0, tzinfo=IST),
    "rate_per_day": 0.002,
    "cap": 0.10,
    "rain_mm": 3.0,
    "rain_probability_pct": 60.0,
}
HEALTHY = tuple(-0.065 + 0.005 * index for index in range(14))


def ist(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=IST)


class _Caught:
    value = None


@contextmanager
def raises(error_type):
    """Minimal ``pytest.raises`` stand-in so this file runs without pytest."""
    caught = _Caught()
    try:
        yield caught
    except error_type as error:
        caught.value = error
        return
    raise AssertionError(f"expected {error_type.__name__}")


def hourly_payload(start, count, **columns):
    """Naive local hourly payload, exactly as the provider returns it."""
    times = [
        (start + timedelta(hours=index)).strftime("%Y-%m-%dT%H:%M")
        for index in range(count)
    ]
    hourly = {"time": times}
    for name, value in columns.items():
        if isinstance(value, (list, tuple)):
            hourly[name] = list(value)
        else:
            hourly[name] = [value] * count
    return {"hourly": hourly}


def diurnal_gti(count, peak=500.0, start_hour=0):
    """A simple daytime bell so the physics sees real irradiance and real night."""
    values = []
    for index in range(count):
        hour = (start_hour + index) % 24
        if 6 <= hour <= 18:
            values.append(peak * (1.0 - abs(hour - 12) / 6.0))
        else:
            values.append(0.0)
    return values


def normal_day(start=ist(2024, 1, 14, 0, 0), count=25, peak=500.0, temp=18.0):
    return weather.normalize_open_meteo(
        hourly_payload(
            start,
            count,
            global_tilted_irradiance=diurnal_gti(count, peak, start.hour),
            temperature_2m=temp,
            wind_speed_10m=2.2,
            rain=0.0,
            weather_code=3,
            visibility=4000.0,
        )
    )


# --------------------------------------------------------------------------- #
# Weather: right-edge alignment, midnight bucketing, gaps
# --------------------------------------------------------------------------- #


def test_right_edge_alignment_and_midnight_bucketing():
    """A reading tagged t closes [t-1h, t); the midnight reading belongs to yesterday."""
    payload = hourly_payload(
        ist(2024, 1, 14, 0, 0),
        26,
        global_tilted_irradiance=500.0,
        temperature_2m=10.0,
        wind_speed_10m=2.0,
        rain=0.0,
        weather_code=3,
        visibility=4000.0,
    )
    normalized = weather.normalize_open_meteo(payload)
    assert normalized.hours[0].end == ist(2024, 1, 14, 1, 0)
    assert normalized.hours[-1].end == ist(2024, 1, 15, 1, 0)
    midnight = [hour for hour in normalized.hours if hour.end == ist(2024, 1, 15, 0, 0)]
    assert len(midnight) == 1
    assert weather.local_day_of(midnight[0].end) == date(2024, 1, 14)
    assert weather.hours_for_local_day(normalized.hours, date(2024, 1, 14))[-1] is midnight[0]
    assert len(weather.hours_for_local_day(normalized.hours, date(2024, 1, 14))) == 24
    assert weather.is_complete_day(normalized.hours, date(2024, 1, 14)) is True
    assert weather.is_complete_day(normalized.hours, date(2024, 1, 15)) is False

    wire = normalized.to_wire()
    assert wire["v"] == 1
    assert wire["forecast_from"] == "2024-01-14T00:00:00+05:30"  # first START
    assert wire["hours"][0]["end"] == "2024-01-14T01:00:00+05:30"
    assert all(item["end"].endswith("+05:30") for item in wire["hours"])
    assert set(wire["hours"][0]) == {
        "end", "gti_w_m2", "temp_c", "wind_m_s", "rain_mm", "rain_pct",
        "visible_m", "wmo_code", "pm10_ug_m3", "pm25_ug_m3",
    }


def test_temperature_and_wind_average_adjacent_samples():
    """Adjacent instantaneous samples are averaged; a single endpoint is flagged."""
    payload = {
        "hourly": {
            "time": ["2024-01-14T10:00", "2024-01-14T11:00", "2024-01-14T12:00"],
            "global_tilted_irradiance": [500.0, 500.0, 500.0],
            "temperature_2m": [10.0, 20.0, 20.0],
            "wind_speed_10m": [1.0, 3.0, 3.0],
        }
    }
    normalized = weather.normalize_open_meteo(payload)
    first = normalized.hours[0]
    assert first.end == ist(2024, 1, 14, 11, 0)
    assert first.temp_c == 15.0
    assert first.wind_m_s == 2.0
    assert first.temp_approx is False and first.wind_approx is False
    assert first.visible_m is None  # absent column stays null, never zero
    assert normalized.endpoint_fallbacks == 0

    payload["hourly"]["temperature_2m"] = [10.0, None, 20.0]
    normalized = weather.normalize_open_meteo(payload)
    assert normalized.hours[0].temp_c == 10.0
    assert normalized.hours[0].temp_approx is True
    assert normalized.hours[1].temp_c == 20.0
    assert normalized.hours[1].temp_approx is True
    assert normalized.endpoint_fallbacks == 2

    payload["hourly"]["temperature_2m"] = [None, None, None]
    empty = weather.normalize_open_meteo(payload, keep_gaps=True)
    assert empty.hours == ()


def test_missing_midday_gti_is_omitted_not_zero_filled():
    """A null midday value is a gap: the hour is dropped and the day is incomplete."""
    count = 26
    gti = [600.0] * count
    gti[12] = None  # the 12:00 reading closes [11:00, 12:00)
    normalized = weather.normalize_open_meteo(
        hourly_payload(
            ist(2024, 1, 14, 0, 0),
            count,
            global_tilted_irradiance=gti,
            temperature_2m=20.0,
            wind_speed_10m=2.0,
        )
    )
    ends = {hour.end for hour in normalized.hours}
    assert ist(2024, 1, 14, 12, 0) not in ends
    assert "2024-01-14T12:00:00+05:30" in normalized.dropped_hours
    assert len(weather.hours_for_local_day(normalized.hours, date(2024, 1, 14))) == 23
    assert weather.is_complete_day(normalized.hours, date(2024, 1, 14)) is False
    assert all(hour.gti_w_m2 > 0.0 for hour in normalized.hours)


def test_azimuth_conversion_and_request_geometry():
    """Open-Meteo counts azimuth from south, so az_om = az_north - 180."""
    assert weather.to_open_meteo_azimuth(180.0) == 0.0
    assert weather.to_open_meteo_azimuth(90.0) == -90.0
    assert weather.to_open_meteo_azimuth(270.0) == 90.0
    assert weather.to_open_meteo_azimuth(0.0) == -180.0
    for value in (0.0, 45.0, 179.9, 180.0, 359.9):
        assert abs(
            weather.azimuth_from_open_meteo(weather.to_open_meteo_azimuth(value)) - value
        ) < 1e-9
    with raises(ValueError):
        weather.to_open_meteo_azimuth(360.0)

    url = weather.build_request_url(
        weather.FORECAST_URL,
        attribution.geometry_from_site(SITE),
        weather.FORECAST_HOURLY,
        days=5,
    )
    assert "azimuth=0" in url
    assert "tilt=25" in url
    assert "wind_speed_unit=ms" in url
    assert "timezone=Asia%2FKolkata" in url
    assert "rain" in url and "global_tilted_irradiance" in url


def test_replay_loader_reads_pinned_fixture_and_manifest():
    """Replay normalizes through the same adapter and carries the pinned clock."""
    payload = hourly_payload(
        ist(2024, 1, 14, 0, 0),
        6,
        global_tilted_irradiance=400.0,
        temperature_2m=12.0,
        wind_speed_10m=1.5,
        rain=0.0,
        weather_code=45,
    )
    with tempfile.TemporaryDirectory() as directory:
        Path(directory, "fog-weather.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        Path(directory, "manifest.json").write_text(
            json.dumps(
                {
                    "fog-weather": {
                        "clock": "2024-01-14T13:00:00+05:30",
                        "provenance": "modeled_weather",
                        "sha256": "abc123",
                    }
                }
            ),
            encoding="utf-8",
        )
        snapshot = weather.load_replay("fog-weather", data_dir=directory)
        assert snapshot.label == "replay"
        assert snapshot.clock == ist(2024, 1, 14, 13, 0)
        assert snapshot.source_hashes == ("abc123",)
        assert len(snapshot.weather.hours) == 5
        assert snapshot.weather.hours[0].wmo_code == 45

        with raises(weather.WeatherError) as info:
            weather.load_replay("missing-fixture", data_dir=directory)
        assert info.value.code == "NOT_FOUND"


# --------------------------------------------------------------------------- #
# CSV edges
# --------------------------------------------------------------------------- #


def test_csv_accepts_bom_and_crlf():
    raw = b"\xef\xbb\xbfdate,energy_kwh\r\n2026-12-10,12.4\r\n2026-12-11,11.9\r\n"
    rows = parse_csv(raw, ac_kw=3.0, dc_kwp=3.0)
    assert rows.mode == "interval"
    assert [row.date for row in rows.rows] == ["2026-12-10", "2026-12-11"]
    assert abs(rows.rows[1].energy_kwh - 11.9) < 1e-12
    assert rows.gaps == () and rows.sanity_flagged == ()


def test_csv_rejects_decimal_commas_and_bad_rows():
    with raises(ContractError) as info:
        parse_csv("date,energy_kwh\n2026-12-10,12,4\n", ac_kw=3.0, dc_kwp=3.0)
    assert info.value.reason == "INVALID_SCHEMA"
    assert "decimal commas" in info.value.message.lower()

    # A genuine third column keeps the column-count message, not the decimal one.
    with raises(ContractError) as info:
        parse_csv("date,energy_kwh\n2026-12-10,12.4,7\n", ac_kw=3.0, dc_kwp=3.0)
    assert info.value.message == "Expected exactly two columns."

    with raises(ContractError) as info:
        parse_csv("date,energy_kwh\n2026-12-11,12.0\n2026-12-10,11.0\n", ac_kw=3.0, dc_kwp=3.0)
    assert info.value.reason == "DATE_OR_ORDER"


def test_csv_counter_reset_bounds_and_sanity_band():
    cumulative = "date,cumulative_kwh\n2026-12-09,100.0\n2026-12-10,112.4\n2026-12-11,105.0\n"
    with raises(ContractError) as info:
        parse_csv(cumulative, ac_kw=3.0, dc_kwp=3.0)
    assert info.value.reason == "COUNTER_RESET"

    ok = parse_csv(cumulative.rsplit("\n", 2)[0] + "\n", ac_kw=3.0, dc_kwp=3.0)
    assert len(ok.rows) == 1  # the first cumulative row is a baseline only
    assert abs(ok.rows[0].energy_kwh - 12.4) < 1e-12

    with raises(ContractError) as info:
        parse_csv("date,energy_kwh\n2026-12-10,80.0\n", ac_kw=3.0, dc_kwp=3.0)
    assert info.value.reason == "PHYSICAL_BOUND"

    flagged = parse_csv("date,energy_kwh\n2026-12-10,40.0\n", ac_kw=6.0, dc_kwp=3.0)
    assert flagged.sanity_flagged == ("source.rows[0].value",)
    assert flagged.rows[0].energy_kwh == 40.0


def test_csv_gaps_are_flagged_not_interpolated():
    rows = parse_csv(
        "date,energy_kwh\n2026-12-09,10.0\n2026-12-12,10.0\n", ac_kw=3.0, dc_kwp=3.0
    )
    assert len(rows.rows) == 2
    assert rows.gaps == ("2026-12-10..2026-12-11",)


def test_clock_check_refuses_today_and_future_days():
    rows = parse_csv(
        "date,energy_kwh\n2026-12-17,10.0\n2026-12-18,10.0\n", ac_kw=3.0, dc_kwp=3.0
    )
    with raises(ContractError) as info:
        check_rows_not_future(rows.rows, date(2026, 12, 18))
    assert info.value.reason == "DATE_OR_ORDER"

    complete = parse_csv(
        "date,energy_kwh\n2026-12-16,10.0\n2026-12-17,10.0\n", ac_kw=3.0, dc_kwp=3.0
    )
    assert check_rows_not_future(complete.rows, date(2026, 12, 18)) is complete.rows


# --------------------------------------------------------------------------- #
# Soiling
# --------------------------------------------------------------------------- #


def test_static_soiling_decay_cap_and_reset():
    clean = ist(2026, 12, 6, 8, 0)
    ten_days = attribution.static_soiling_ratio(SOIL, clean + timedelta(days=10))
    assert ten_days.mode == "static"
    assert abs(ten_days.ratio - 0.98) < 1e-12

    capped = attribution.static_soiling_ratio(
        dict(SOIL, rate_per_day=0.5), clean + timedelta(days=30)
    )
    assert abs(capped.ratio - 0.90) < 1e-12

    washed = attribution.static_soiling_ratio(
        SOIL, clean + timedelta(days=30), last_reset_at=clean + timedelta(days=29)
    )
    assert abs(washed.ratio - 0.998) < 1e-12

    unknown = attribution.static_soiling_ratio(
        dict(SOIL, known_clean_at=None), clean + timedelta(days=10)
    )
    assert unknown.mode == "unknown" and unknown.ratio == 1.0
    assert unknown.loss_fraction is None

    future = attribution.static_soiling_ratio(SOIL, clean - timedelta(days=1))
    assert future.mode == "unknown" and future.ratio == 1.0

    forced = attribution.static_soiling_ratio(
        dict(SOIL, mode="unknown"), clean + timedelta(days=10)
    )
    assert forced.mode == "unknown"


def test_hsu_mass_resets_on_rain_wash_and_holds_without_pm():
    hours = tuple(
        weather.WeatherHour(
            end=ist(2026, 6, 3, 10 + index),
            gti_w_m2=800.0,
            temp_c=30.0,
            wind_m_s=2.0,
            rain_mm=0.0,
            pm10_ug_m3=180.0,
            pm25_ug_m3=60.0,
        )
        for index in range(4)
    )
    states = attribution.hsu_series(hours, 25.0)
    assert states[0].mass_g_m2 > 0.0
    assert states[3].mass_g_m2 > states[0].mass_g_m2
    assert states[3].ratio < 1.0
    assert abs(states[0].deposited_g_m2 - attribution.hsu_deposition_g_m2(180.0, 60.0, 3600.0, 25.0)) < 1e-18

    rain = (replace(hours[2], rain_mm=3.0), hours[3])
    states = attribution.hsu_series(rain, 25.0)
    assert states[0].reset_reason == "rain"
    assert states[0].mass_g_m2 == 0.0
    assert states[0].deposited_g_m2 == 0.0  # mass does not rise in a reset interval
    assert states[0].ratio == 1.0
    assert states[1].deposited_g_m2 > 0.0

    washed = attribution.hsu_series(hours, 25.0, wash_at=hours[1].end)
    assert washed[1].reset_reason == "wash"
    assert washed[1].mass_g_m2 == 0.0

    held = (hours[0], replace(hours[1], pm10_ug_m3=None), hours[2])
    states = attribution.hsu_series(held, 25.0)
    assert states[1].held is True
    assert states[1].mass_g_m2 == states[0].mass_g_m2
    assert states[2].mass_g_m2 > states[1].mass_g_m2

    assert attribution.hsu_deposition_g_m2(10.0, 40.0, 3600.0, 0.0) == (
        0.0009 * 40.0 * 1e-6 * 3600.0
    )
    assert attribution.hsu_deposition_g_m2(None, 40.0, 3600.0, 0.0) is None
    assert attribution.hsu_ratio(0.0) == 1.0
    assert attribution.hsu_ratio(0.5) < attribution.hsu_ratio(0.1)


# --------------------------------------------------------------------------- #
# Waterfall and exceedance
# --------------------------------------------------------------------------- #


def test_waterfall_terms_match_the_section_8_case():
    """[15, 10, 9.5, 9.2, 8] gives losses [5, 0.5, 0.3, 1.2] summing to 7."""
    day = attribution.waterfall_terms(
        15.0, 10.0, 9.5, 9.2, 8.0, day="2024-01-14", dc_kwp=3.0
    )
    assert abs(day.weather_kwh - 5.0) < 1e-12
    assert abs(day.temperature_kwh - 0.5) < 1e-12
    assert abs(day.soiling_kwh - 0.3) < 1e-12
    assert abs(day.unexplained_kwh - 1.2) < 1e-12
    total = (day.weather_kwh + day.temperature_kwh + day.soiling_kwh
             + day.unexplained_kwh)
    assert abs(total - 7.0) < 1e-12
    assert abs(total - day.telescoped_kwh) < 1e-12
    assert abs(day.residual_fraction - 1.2 / 9.2) < 1e-12
    assert day.eligible is True

    gain = attribution.waterfall_terms(15.0, 10.0, 10.4, 9.2, 8.0, dc_kwp=3.0)
    assert gain.temperature_kwh < 0.0  # a cold hour keeps its gain with its sign

    low = attribution.waterfall_terms(2.0, 1.0, 0.9, 0.8, 0.5, dc_kwp=3.0)
    assert low.eligible is False
    assert low.ineligible_reason == "BELOW_ELIGIBILITY_FLOOR"
    assert low.residual_fraction is None and low.healthy_tail is None


def test_daily_waterfall_telescopes_on_a_computed_day():
    normalized = normal_day()
    geometry = attribution.geometry_from_site(SITE)
    plant = attribution.plant_from_site(SITE)
    hours = weather.hours_for_local_day(normalized.hours, date(2024, 1, 14))
    day = attribution.daily_waterfall(
        hours, plant, geometry, 3.0, day=date(2024, 1, 14), soiling_ratio=0.98
    )
    assert len(hours) == 24
    assert day.expected_kwh < day.wx_temp_kwh < day.wx25_kwh
    assert day.clear_kwh > day.wx25_kwh
    terms = (day.weather_kwh + day.temperature_kwh + day.soiling_kwh
             + day.unexplained_kwh)
    assert abs(terms - (day.clear_kwh - 3.0)) < 1e-9
    assert abs(day.residual_kwh - (day.expected_kwh - 3.0)) < 1e-9


def test_healthy_tail_rank_and_fourteen_day_floor():
    """With 14 reference days below the observation, p = 1/15 and never a fault %."""
    assert abs(attribution.healthy_tail(0.2, HEALTHY) - 1.0 / 15.0) < 1e-12
    assert attribution.healthy_tail(0.2, HEALTHY[:13]) is None
    assert attribution.healthy_tail(None, HEALTHY) is None
    assert abs(attribution.healthy_tail(0.0, HEALTHY) - 2.0 / 15.0) < 1e-12  # tie counts

    score = attribution.reference_score(0.2, HEALTHY)
    assert score.p_tail == 1.0 / 15.0
    assert score.label.startswith("healthy-reference exceedance, n=14")
    assert attribution.reference_score(0.2, HEALTHY[:10]).available is False


def test_escalation_needs_two_consecutive_days_and_the_tail_gate():
    first = attribution.waterfall_terms(
        15.0, 10.0, 9.5, 9.2, 6.5, day="2024-01-13", dc_kwp=3.0, reference=HEALTHY
    )
    second = attribution.waterfall_terms(
        15.0, 10.0, 9.5, 9.2, 6.6, day="2024-01-14", dc_kwp=3.0, reference=HEALTHY
    )
    escalation = attribution.escalation_check([first, second])
    assert escalation.triggered is True
    assert escalation.days == ("2024-01-13", "2024-01-14")
    assert escalation.p_tail is not None and escalation.p_tail <= 0.10
    assert "installer check" in escalation.wording

    gap = replace(second, date="2024-01-15")
    assert attribution.escalation_check([first, gap]).triggered is False

    weak = attribution.waterfall_terms(
        15.0, 10.0, 9.5, 9.2, 6.5, day="2024-01-14", dc_kwp=3.0,
        reference=(0.30,) * 14,
    )
    assert weak.healthy_tail is not None and weak.healthy_tail > 0.10
    assert attribution.escalation_check([first, weak]).triggered is False


# --------------------------------------------------------------------------- #
# Forecast window and battery
# --------------------------------------------------------------------------- #


def test_five_day_payload_keeps_72_whole_intervals_and_low_sun_path():
    """23:45 keeps 72 whole intervals, excludes the partial hour, recomputes Tcell."""
    normalized = normal_day(start=ist(2024, 1, 14, 0, 0), count=120, peak=600.0)
    rows = planner.build_forecast(
        normalized.hours,
        attribution.plant_from_site(SITE),
        attribution.geometry_from_site(SITE),
        clock=ist(2024, 1, 14, 23, 45),
        count=72,
    )
    assert len(rows) == 72
    assert rows[0].start == ist(2024, 1, 15, 0, 0)  # the 23:00-24:00 partial hour is gone
    assert rows[0].end == ist(2024, 1, 15, 1, 0)
    assert rows[-1].end == rows[0].end + timedelta(hours=71)
    assert all(row.end - row.start == timedelta(hours=1) for row in rows)
    assert all(row.nominal_kwh >= 0.0 for row in rows)

    daylit = [row for row in rows if row.nominal_kwh > 0.05]
    assert daylit
    for row in daylit:
        assert row.low_kwh < row.nominal_kwh
        # The low-sun path recomputes cell temperature, so it is not a flat 0.75.
        assert abs(row.low_kwh / row.nominal_kwh - planner.LOW_SUN_FACTOR) > 1e-6

    wire = rows[12].to_wire()
    assert wire["end"].endswith("+05:30")
    assert set(wire) == {
        "end", "nominal_kwh", "low_kwh", "soc_pct", "low_soc_pct",
        "visibility_m", "rain_mm", "rain_probability_pct",
    }


def test_battery_soc_matches_the_section_8_case():
    """B=2, C_b=5, PV=3, load=1, eta_c=0.95 -> 3.9; then a 1.9 deficit -> 1.9."""
    spec = planner.BatterySpec(5.0, 40.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True)
    start = ist(2026, 12, 18, 10)
    slots = [
        (start, start + timedelta(hours=1), 3.0, 1.0),
        (start + timedelta(hours=1), start + timedelta(hours=2), 0.0, 1.9),
    ]
    run = planner.simulate_battery(spec, slots)
    assert abs(run.steps[0].b_kwh - 3.9) < 1e-12
    assert abs(run.steps[1].b_kwh - 1.9) < 1e-12
    assert abs(run.steps[0].charge_kwh - 2.0) < 1e-12
    assert abs(run.steps[1].discharge_kwh - 1.9) < 1e-12
    assert run.unmet_kwh == 0.0 and run.grid_kwh == 0.0
    assert abs(run.steps[0].soc_pct - 78.0) < 1e-9


def test_below_floor_start_is_held_not_clipped_upward():
    spec = planner.BatterySpec(5.0, 10.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True)
    start = ist(2026, 12, 18, 10)
    run = planner.simulate_battery(spec, [(start, start + timedelta(hours=1), 0.0, 1.0)])
    assert abs(run.steps[0].b_kwh - 0.5) < 1e-12  # still 0.5 kWh, not the 1.0 floor
    assert run.steps[0].discharge_kwh == 0.0
    assert abs(run.steps[0].grid_kwh - 1.0) < 1e-12
    assert run.below_floor_start is True


def test_no_grid_and_exhausted_battery_reports_unmet_kwh():
    spec = planner.BatterySpec(5.0, 20.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True)
    start = ist(2026, 12, 18, 19)
    run = planner.simulate_battery(
        spec,
        [(start, start + timedelta(hours=1), 0.0, 1.5)],
        grid_out=(start, start + timedelta(hours=2)),
    )
    assert abs(run.unmet_kwh - 1.5) < 1e-12
    assert run.grid_kwh == 0.0


def test_reserve_crossing_is_flagged():
    spec = planner.BatterySpec(5.0, 60.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True)
    start = ist(2026, 12, 18, 19)
    slots = [
        (start + timedelta(hours=index), start + timedelta(hours=index + 1), 0.0, 0.4)
        for index in range(4)
    ]
    run = planner.simulate_battery(spec, slots, grid_out=(start, start + timedelta(hours=4)))
    assert run.reserve_cross_at is not None
    assert run.reserve_cross_at == start + timedelta(hours=4)
    assert run.unmet_kwh == 0.0
    assert run.min_soc_pct < spec.warn_pct


# --------------------------------------------------------------------------- #
# Pre-charge, outage target
# --------------------------------------------------------------------------- #


def test_precharge_reachability_and_last_hour_first_dispatch():
    spec = planner.BatterySpec(5.0, 40.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True)
    start = ist(2026, 12, 18, 15)
    slots = [
        (start + timedelta(hours=index), start + timedelta(hours=index + 1), 0.0, 0.3)
        for index in range(3)
    ]
    onset = start + timedelta(hours=3)
    plan = planner.plan_precharge(spec, slots, onset, 80)
    assert plan.reachable is True
    assert plan.hours == (16, 17)  # the last hours carry the charge
    assert abs(plan.soc_at_onset_pct - 80.0) < 0.05
    assert plan.grid_kwh is not None and plan.grid_kwh > 0.0
    assert plan.needs_grid is True

    already = planner.plan_precharge(spec, slots, onset, 20)  # below the no-charge state
    assert already.reachable is True and already.grid_kwh == 0.0

    one_hour = planner.plan_precharge(spec, slots[:1], start + timedelta(hours=1), 100)
    assert one_hour.reachable is False
    assert one_hour.reason == "TARGET_UNREACHABLE_IN_WINDOW"

    no_grid = planner.BatterySpec(5.0, 40.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, False)
    assert planner.plan_precharge(no_grid, slots, onset, 80).reason == "GRID_CHARGE_DISABLED"


def test_outage_window_and_target_enumeration():
    normalized = normal_day(start=ist(2026, 12, 18, 0, 0), count=48, peak=520.0)
    rows = planner.build_forecast(
        normalized.hours,
        attribution.plant_from_site(SITE),
        attribution.geometry_from_site(SITE),
        clock=ist(2026, 12, 18, 12, 0),
        count=36,
    )
    spec = planner.BatterySpec(5.0, 60.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True)
    assert planner.outage_window(ist(2026, 12, 18, 12, 0)) == (
        ist(2026, 12, 18, 18, 0), ist(2026, 12, 19, 6, 0)
    )
    assert planner.outage_window(ist(2026, 12, 18, 21, 30)) == (
        ist(2026, 12, 18, 22, 0), ist(2026, 12, 19, 6, 0)
    )

    plan = planner.plan_outage(
        rows, spec, NIGHT_LOAD, clock=ist(2026, 12, 18, 12, 0), tariff_inr_kwh=8.0
    )
    assert plan is not None
    assert plan.from_ts == ist(2026, 12, 18, 18, 0)
    assert plan.until_ts == ist(2026, 12, 19, 6, 0)
    assert plan.reachable is True
    assert plan.target_pct is not None and 0 <= plan.target_pct <= 100
    assert plan.grid_kwh is not None and plan.grid_kwh >= 0.0
    assert abs(plan.grid_inr - plan.grid_kwh * 8.0) < 1e-12
    wire = plan.to_wire()
    assert set(wire) == {
        "from", "until", "target_pct", "reachable", "grid_kwh", "grid_inr",
        "unmet_low_kwh", "reserve_cross_at",
    }

    impossible = planner.plan_outage(
        rows,
        planner.BatterySpec(0.5, 20.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True),
        NIGHT_LOAD,
        clock=ist(2026, 12, 18, 12, 0),
    )
    assert impossible.reachable is False
    assert impossible.target_pct is None
    assert impossible.unmet_low_kwh > 0.0
    assert "reduce load or arrange backup" in impossible.notes


def test_outage_inside_the_block_uses_the_state_now():
    """Inside the block no whole hour is left to charge in.

    The state at onset is then the state now, so a battery that already carries the
    rest of the block must still report a target. Before this, every evening run
    reported an unreachable target whatever the battery held, because the target
    enumeration asked for a pre-charge window that no longer existed.
    """
    normalized = normal_day(start=ist(2026, 12, 18, 0, 0), count=72, peak=520.0)
    rows = planner.build_forecast(
        normalized.hours,
        attribution.plant_from_site(SITE),
        attribution.geometry_from_site(SITE),
        clock=ist(2026, 12, 18, 21, 30),
        count=36,
    )
    clock = ist(2026, 12, 18, 21, 30)
    assert planner.outage_window(clock) == (ist(2026, 12, 18, 22, 0), ist(2026, 12, 19, 6, 0))

    held = planner.BatterySpec(5.0, 90.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True)
    plan = planner.plan_outage(rows, held, NIGHT_LOAD, clock=clock, tariff_inr_kwh=8.0)
    assert plan is not None
    assert plan.reachable is True
    assert plan.target_pct is not None
    assert plan.grid_kwh == 0.0
    assert plan.soc_at_onset_pct == 90.0

    # Nothing is invented for a battery that cannot carry the block.
    thin = planner.BatterySpec(0.5, 90.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True)
    short = planner.plan_outage(rows, thin, NIGHT_LOAD, clock=clock)
    assert short is not None and short.reachable is False and short.target_pct is None

    # And with no window at all, the target question is only about the state held.
    no_window = planner.plan_precharge(held, (), clock + timedelta(hours=1), 80)
    assert no_window.reachable is True and no_window.grid_kwh == 0.0
    assert planner.plan_precharge(held, (), clock + timedelta(hours=1), 95).reachable is False


# --------------------------------------------------------------------------- #
# Load shift
# --------------------------------------------------------------------------- #


def test_load_shift_picks_earliest_window_on_a_tie():
    normalized = normal_day(start=ist(2026, 12, 18, 0, 0), count=72, peak=600.0)
    rows = planner.build_forecast(
        normalized.hours,
        attribution.plant_from_site(SITE),
        attribution.geometry_from_site(SITE),
        clock=ist(2026, 12, 18, 9, 0),
        count=72,
    )
    spec = planner.BatterySpec(5.0, 60.0, 20.0, 30.0, 2.0, 2.0, 0.95, 0.95, True)
    flex = {
        "kw": 1.5,
        "duration_h": 1,
        "earliest_start_hour": 8,
        "end_by_hour": 17,
        "baseline_start_hour": 19,
    }
    flat_rows = planner.build_forecast(
        weather.normalize_open_meteo(
            hourly_payload(
                ist(2026, 12, 18, 0, 0), 72,
                global_tilted_irradiance=600.0, temperature_2m=20.0,
                wind_speed_10m=2.0, rain=0.0,
            )
        ).hours,
        attribution.plant_from_site(SITE),
        attribution.geometry_from_site(SITE),
        clock=ist(2026, 12, 18, 9, 0),
        count=72,
    )
    flat = planner.plan_load_shift(
        flat_rows, spec, FLAT_LOAD, flex, clock=ist(2026, 12, 18, 9, 0), tariff_inr_kwh=8.0
    )
    assert flat is not None
    assert flat.start.hour == 8  # every window ties: the earliest one wins
    assert flat.end - flat.start == timedelta(hours=1)
    assert flat.direct_kwh > 0.0
    assert abs(flat.upper_bound_inr - 8.0 * flat.direct_kwh) < 1e-12
    assert flat.baseline_start.hour == 19

    shaped = planner.plan_load_shift(
        rows, spec, LOAD, flex, clock=ist(2026, 12, 18, 9, 0), tariff_inr_kwh=8.0
    )
    assert shaped is not None
    assert 11 <= shaped.start.hour <= 15  # the solar peak wins once load varies
    assert shaped.direct_kwh > flat.direct_kwh

    two_hour = planner.plan_load_shift(
        rows, spec, LOAD, dict(flex, duration_h=2), clock=ist(2026, 12, 18, 9, 0)
    )
    assert two_hour is not None and two_hour.end - two_hour.start == timedelta(hours=2)
    assert two_hour.upper_bound_inr is None  # no tariff: rupees unavailable, not zero


# --------------------------------------------------------------------------- #
# Wash ROI
# --------------------------------------------------------------------------- #


def test_wash_roi_rupees_match_the_section_8_case():
    """2 valued kWh at Rs 8 minus a Rs 150 wash is net -Rs 134."""
    assert abs(planner.valued_recovery([3.0, 3.0], [2.0, 2.0], [5.0, 5.0]) - 2.0) < 1e-12
    net, no_rain_net, break_even = planner.rupee_terms(2.0, 2.0, 8.0, 150.0)
    assert abs(net + 134.0) < 1e-12
    assert abs(no_rain_net + 134.0) < 1e-12
    assert abs(break_even - 16.0) < 1e-12
    assert planner.rupee_terms(2.0, 2.0, None, 150.0) == (None, None, None)
    assert planner.rupee_terms(2.0, 2.0, 8.0, None) == (None, None, 16.0)


def test_wash_roi_three_scenarios_and_next_wash_time():
    start = ist(2026, 12, 12, 0, 0)
    count = 168
    rain = [0.0] * count
    rain[86] = 4.0  # 2026-12-15 14:00, inside the 72-hour horizon
    probability = [10.0] * count
    probability[86] = 85.0
    normalized = weather.normalize_open_meteo(
        hourly_payload(
            start,
            count,
            global_tilted_irradiance=diurnal_gti(count, 520.0, start.hour),
            temperature_2m=24.0,
            wind_speed_10m=2.0,
            rain=rain,
            precipitation_probability=probability,
            weather_code=3,
        )
    )
    plan = planner.plan_wash_roi(
        normalized.hours,
        attribution.plant_from_site(SITE),
        clock=ist(2026, 12, 15, 9, 30),
        soil=SOIL,
        load_hourly=LOAD,
        tariff_inr_kwh=8.0,
        wash_cost_inr=150.0,
    )
    assert plan is not None
    assert plan.wash_at == ist(2026, 12, 16, 8, 0)  # 09:30 has missed today's 08:00
    assert plan.horizon_hours == 72
    # Rain arriving before the wash window makes waiting strictly better than washing.
    assert plan.no_rain_gain_kwh > plan.gain_kwh
    assert plan.valued_kwh is not None and plan.valued_kwh >= 0.0
    assert abs(plan.net_inr - (plan.valued_kwh * 8.0 - 150.0)) < 1e-9
    assert abs(plan.break_even_inr - plan.valued_kwh * 8.0) < 1e-9
    assert plan.advice in ("PAY", "WAIT", "NO_PAY")
    assert plan.effective_rain_at is not None  # 4 mm at 85% qualifies

    no_rain = planner.plan_wash_roi(
        normalized.hours,
        attribution.plant_from_site(SITE),
        clock=ist(2026, 12, 15, 7, 0),
        soil=dict(SOIL, rain_mm=99.0),
        load_hourly=LOAD,
        tariff_inr_kwh=8.0,
        wash_cost_inr=150.0,
    )
    assert no_rain is not None
    assert no_rain.wash_at == ist(2026, 12, 15, 8, 0)  # before 08:00 stays today
    assert no_rain.effective_rain_at is None
    assert abs(no_rain.net_inr - no_rain.no_rain_net_inr) < 1e-9  # no rain: same case

    energy_only = planner.plan_wash_roi(
        normalized.hours,
        attribution.plant_from_site(SITE),
        clock=ist(2026, 12, 15, 9, 30),
        soil=SOIL,
        load_hourly=LOAD,
    )
    assert energy_only is not None
    assert energy_only.net_inr is None and energy_only.break_even_inr is None
    assert "no tariff" in " ".join(energy_only.notes)

    assert planner.plan_wash_roi(
        normalized.hours,
        attribution.plant_from_site(SITE),
        clock=ist(2026, 12, 15, 9, 30),
        soil=dict(SOIL, mode="unknown"),
        load_hourly=LOAD,
        tariff_inr_kwh=8.0,
        wash_cost_inr=150.0,
    ) is None


# --------------------------------------------------------------------------- #
# Action priority
# --------------------------------------------------------------------------- #


def test_action_priority_and_needs_input():
    assert planner.decide_action().code == "NEEDS_INPUT"

    shift = planner.ShiftPlan(
        start=ist(2026, 12, 19, 12),
        end=ist(2026, 12, 19, 13),
        direct_kwh=1.1,
        baseline_start=ist(2026, 12, 19, 19),
        baseline_end=ist(2026, 12, 19, 20),
        baseline_direct_kwh=0.0,
        grid_savings_inr=None,
        upper_bound_inr=8.8,
        appliance_kwh=1.5,
        hours=(12,),
        notes=(),
    )
    assert planner.decide_action(shift=shift).code == "SHIFT_LOAD"

    wash = planner.WashPlan(
        wash_at=ist(2026, 12, 19, 8),
        effective_rain_at=None,
        gain_kwh=1.0,
        valued_kwh=2.0,
        net_inr=-134.0,
        no_rain_net_inr=-134.0,
        break_even_inr=16.0,
        advice="NO_PAY",
    )
    assert planner.decide_action(wash=wash).code == "NO_URGENT_ACTION"
    assert planner.decide_action(wash=wash, shift=shift).code == "SHIFT_LOAD"

    paying = replace(wash, net_inr=20.0, no_rain_net_inr=20.0, advice="PAY")
    assert planner.decide_action(wash=paying).code == "WASH_QUOTE"
    waiting = replace(wash, net_inr=-5.0, no_rain_net_inr=20.0, advice="WAIT")
    assert planner.decide_action(wash=waiting).code == "RAIN_WAIT"

    escalation = attribution.Escalation(True, ("2024-01-13", "2024-01-14"), (0.3, 0.3), 0.05,
                                        "two consecutive days above the residual threshold")
    assert planner.decide_action(escalation=escalation, wash=paying).code == "UNEXPLAINED_REPEAT"

    urgent = planner.OutagePlan(
        from_ts=ist(2026, 12, 18, 18),
        until_ts=ist(2026, 12, 19, 6),
        target_pct=None,
        reachable=False,
        grid_kwh=None,
        grid_inr=None,
        unmet_low_kwh=2.4,
        reserve_cross_at=None,
        soc_at_onset_pct=100.0,
        precharge_hours=(),
        target_low_pct=None,
        notes=("reduce load or arrange backup",),
    )
    decision = planner.decide_action(outage=urgent, escalation=escalation, wash=paying)
    assert decision.code == "LOAD_REDUCE" and decision.severity == "urgent"
    assert decision.to_wire() == {"code": "LOAD_REDUCE", "severity": "urgent"}

    reachable = replace(urgent, target_pct=82, reachable=True, grid_kwh=1.2, grid_inr=9.6,
                        unmet_low_kwh=0.0, soc_at_onset_pct=60.0)
    assert planner.decide_action(outage=reachable).code == "PRECHARGE_ADVISED"
    assert planner.decide_action(outage=replace(reachable, target_pct=55)).code == (
        "NO_URGENT_ACTION"
    )


def test_attribute_history_builds_eligible_days_with_reference_tail():
    """The history ledger skips partial days and only ranks against a matching sample."""
    normalized = normal_day(start=ist(2026, 12, 1, 0, 0), count=17 * 24 + 1, peak=520.0)
    observed = {
        date(2026, 12, day).isoformat(): 4.0 for day in range(2, 18)
    }
    history = attribution.attribute_history(
        normalized.hours, SITE, observed, SOIL, reference=HEALTHY
    )
    assert len(history) == 16
    assert history[0].date == "2026-12-02"  # 12-01 has weather but no reading
    assert history[-1].date == "2026-12-17"
    assert all(day.eligible for day in history)
    assert all(day.hours_used == 24 for day in history)
    assert all(day.reference_n == 14 for day in history)
    assert all(day.healthy_tail is not None for day in history)
    assert all(0.0 < day.healthy_tail <= 1.0 for day in history)

    wire = history[0].to_wire()
    assert set(wire) == {
        "date", "obs_kwh", "clear_kwh", "wx25_kwh", "wx_temp_kwh",
        "expected_kwh", "residual_kwh", "residual_fraction", "healthy_tail",
        "reference_n",
    }

    no_reference = attribution.attribute_history(normalized.hours, SITE, observed, SOIL)
    assert all(day.healthy_tail is None and day.reference_n == 0 for day in no_reference)

    future_clean = attribution.attribute_history(
        normalized.hours,
        SITE,
        observed,
        dict(SOIL, known_clean_at=ist(2026, 12, 20, 8, 0)),
    )
    assert all(day.soiling_mode == "unknown" and day.soiling_ratio == 1.0
               for day in future_clean)

    # A day missing one aligned hour is reported ineligible, never integrated part-way.
    holed = tuple(
        hour for hour in normalized.hours
        if hour.end != ist(2026, 12, 3, 12, 0)
    )
    gapped = attribution.attribute_history(holed, SITE, observed, SOIL)
    broken = [day for day in gapped if day.date == "2026-12-03"]
    assert len(broken) == 1
    assert broken[0].eligible is False
    assert broken[0].ineligible_reason == "INCOMPLETE_DAY"
    assert broken[0].residual_fraction is None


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

