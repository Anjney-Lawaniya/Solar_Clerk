# Solar_Clerk/tests/test_contract_gaps.py
# python tests/test_contract_gaps.py
"""The behaviours mutation testing showed no test was holding down.

Each test here exists because a small, meaningful change to shipped code survived the
other 104 tests: a status code that could be swapped, a mapping that could be broken, a
frozen order that could be reordered, a bound that could move, a guard that could be
loosened. None of these change the app; they only make the existing behaviour visible to
a test run, so a future edit that breaks it fails here instead of in front of a judge.

Run from the repository root:
    python tests/test_contract_gaps.py
Also runs with pytest:  python -m pytest tests/test_contract_gaps.py -q
"""

from __future__ import annotations

import os
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import api, contract, planner, store
from backend.solar_pv import PlantConfig, SiteGeometry

IST = timezone(timedelta(hours=5, minutes=30))


@contextmanager
def file_store():
    """A temporary file store, wired the way the local server wires one."""
    saved = {name: os.environ.get(name) for name in ("STORE_BACKEND", "STORE_LOCAL_DIR")}
    with tempfile.TemporaryDirectory() as directory:
        os.environ["STORE_BACKEND"] = "file"
        os.environ["STORE_LOCAL_DIR"] = directory
        try:
            yield store.get_store()
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


def test_limit_is_a_rate_limit_not_a_client_error():
    """A budget refusal is 429. Reporting it as 400 tells the user to fix their input."""
    assert api.STATUS_BY_CODE["LIMIT"] == 429
    assert api.STATUS_BY_CODE == {"BAD_REQUEST": 400, "NOT_FOUND": 404, "TOO_LARGE": 413,
                                  "LIMIT": 429, "UNAVAILABLE": 503}
    assert tuple(api.STATUS_BY_CODE) == contract.ERROR_CODES


def test_a_claimed_import_reads_pending_on_the_wire():
    """PROCESSING is the worker's claim. The wire carries PENDING until it finishes, and
    the stored row keeps PROCESSING: a client that knows only the documented values polls
    on instead of showing an empty review table as if it were the answer."""
    session = str(uuid.uuid4())
    import_id = "imp_" + str(uuid.uuid4())
    with file_store() as handle:
        handle.create_import(session, import_id, object_key="", mime="image/png", byte_size=64)
        claim = handle.claim_import(import_id, "")
        assert claim.claimed is True
        assert claim.status == "PROCESSING"
        assert handle.get_import(session, import_id)["status"] == "PROCESSING"

        answer = api._import_status(import_id, {"x-solar-session": session})
        body = __import__("json").loads(answer["body"])
        assert body["status"] == "PENDING", body
        assert body["reason"] is None and body["rows"] == []
        assert handle.get_import(session, import_id)["status"] == "PROCESSING"


def test_warning_order_is_frozen():
    """The order of warnings is part of the wire shape: a receipt records it."""
    assert api.WARNING_ORDER == (
        "REPLAY", "SIMULATED_TELEMETRY", "ASSUMED_MOUNT", "SOILING_UNKNOWN",
        "SOILING_STATIC", "PM_FORECAST_HELD", "PARTIAL_HOUR_EXCLUDED", "MISSING_WEATHER",
        "UNMATCHED_REFERENCE", "DEPOSIT_SENSITIVITY", "INITIAL_SOC_BELOW_FLOOR",
        "NO_CHARGE_WINDOW")


def test_request_bounds_are_the_documented_ones():
    """Four bounds the page and the writeup both promise. Each one can only move on
    purpose, so each one is asserted."""
    assert contract.CSV_MAX_ROWS == 31
    assert contract.IMPORT_MAX_ROWS == 14
    assert contract.IMPORT_MAX_BYTES == 1024 * 1024
    assert contract.PHYSICAL_AC_CAP_HOURS == 24
    assert contract.MAX_KWP == 100.0


SITE = {"lat": 28.61, "lon": 77.21, "alt_m": 217.0, "tilt_deg": 25.0, "az_north_deg": 180.0,
        "dc_kwp": 3.0, "ac_kw": 3.0, "mount": "open_rack_glass_polymer", "gamma_c": -0.0047,
        "inverter_eff": 0.96}
BATTERY = {"capacity_kwh": 7.0, "soc_pct": 60.0, "floor_pct": 20.0, "warn_pct": 30.0,
           "charge_kw": 2.0, "discharge_kw": 2.0, "eta_charge": 0.95, "eta_discharge": 0.95,
           "grid_charge_allowed": True}
LOAD = {"base_hour_kwh": [0.2, 0.2, 0.2, 0.2, 0.2, 0.2, 0.3, 0.5, 0.4, 0.3, 0.3, 0.4,
                          0.5, 0.5, 0.4, 0.4, 0.5, 0.6, 0.7, 0.8, 0.7, 0.5, 0.4, 0.3],
        "flex": {"kw": 1.5, "duration_h": 1, "earliest_start_hour": 8, "end_by_hour": 17,
                 "baseline_start_hour": 19}}
SOIL = {"mode": "static", "known_clean_at": "2026-12-06T08:00:00+05:30", "rate_per_day": 0.002,
        "cap": 0.1, "rain_mm": 3.0, "rain_probability_pct": 60.0}


def _csv_body(rows):
    return {"v": 1, "source": {"kind": "csv", "rows": rows}, "site": dict(SITE),
            "battery": dict(BATTERY),
            "load": {"base_hour_kwh": list(LOAD["base_hour_kwh"]), "flex": dict(LOAD["flex"])},
            "soil": dict(SOIL), "tariff_inr_kwh": None, "wash_cost_inr": 150.0,
            "save_evidence": False}


def test_a_row_over_the_csv_bound_is_refused_and_one_at_the_bound_is_not():
    """31 rows of readings are a month plus a spare; 32 is not a month anyone has."""
    start = datetime(2026, 11, 1, tzinfo=IST)
    rows = [{"date": (start + timedelta(days=index)).date().isoformat(), "energy_kwh": 10.0}
            for index in range(31)]
    accepted = contract.validate_run_request(_csv_body(rows))
    assert len(accepted.source.rows) == 31
    refused = False
    try:
        contract.validate_run_request(_csv_body(
            rows + [{"date": (start + timedelta(days=31)).date().isoformat(),
                     "energy_kwh": 10.0}]))
    except contract.ContractError:
        refused = True
    assert refused is True


def test_planner_guards_and_constants():
    """The stress factor, the rain threshold, the SOC tolerance and the clamp are the
    four numbers every plan is built on; none of them was asserted anywhere."""
    assert planner.LOW_SUN_FACTOR == 0.75
    assert planner.RAIN_PROBABILITY_MIN_PCT == 60.0
    assert planner.SOC_MATCH_TOLERANCE_PCT == 1.0
    assert planner.FORECAST_HOURS == 72
    assert planner.OUTAGE_START_HOUR == 18
    assert planner.OUTAGE_END_HOUR == 6

    # The clamp is what keeps a reported state of charge inside its axis.
    assert planner._clamp_soc(150.0) == 100.0
    assert planner._clamp_soc(-5.0) == 0.0
    assert planner._clamp_soc(42.5) == 42.5

    # A battery whose floor equals its warning line is legal; only floor above warn is not.
    allowed = planner.BatterySpec(capacity_kwh=7.0, soc_pct=60.0, floor_pct=20.0,
                                  warn_pct=20.0, charge_kw=2.0, discharge_kw=2.0)
    assert allowed.floor_pct == allowed.warn_pct
    refused = False
    try:
        planner.BatterySpec(capacity_kwh=7.0, soc_pct=60.0, floor_pct=30.0, warn_pct=20.0,
                            charge_kw=2.0, discharge_kw=2.0)
    except ValueError:
        refused = True
    assert refused is True


def test_the_low_sun_factor_guard_accepts_one_and_refuses_more():
    """A factor of 1 is the nominal path and is allowed; above 1 would let the stress
    path exceed nominal, which is not a stress path at all."""
    plant = PlantConfig(dc_kwp=3.0, ac_kw=3.0, mount="open_rack_glass_polymer",
                        gamma_c=-0.0047, inverter_eff=0.96)
    site = SiteGeometry(lat_deg=28.61, lon_deg=77.21, tilt_deg=25.0, az_north_deg=180.0)
    clock = datetime(2026, 12, 19, 13, 0, tzinfo=IST)
    assert planner.build_forecast((), plant, site, clock=clock, low_sun_factor=1.0) == ()
    refused = False
    try:
        planner.build_forecast((), plant, site, clock=clock, low_sun_factor=1.5)
    except ValueError:
        refused = True
    assert refused is True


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
