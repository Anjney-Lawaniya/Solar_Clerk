"""The two request bodies suite 11 sends to both servers.

Same numbers as suite 1's fixtures, declared here rather than imported so a change in
another suite folder cannot move this suite's expected values. Sessions and keys are
not needed: neither body opts into evidence, so neither route touches a store.
"""

from __future__ import annotations

import json

SITE = {
    "lat": 28.61, "lon": 77.21, "alt_m": 217.0, "tilt_deg": 25.0,
    "az_north_deg": 180.0, "dc_kwp": 3.0, "ac_kw": 3.0,
    "mount": "open_rack_glass_polymer", "gamma_c": -0.0047, "inverter_eff": 0.96,
}

BATTERY = {
    "capacity_kwh": 7.0, "soc_pct": 60.0, "floor_pct": 20.0, "warn_pct": 30.0,
    "charge_kw": 2.0, "discharge_kw": 2.0, "eta_charge": 0.95,
    "eta_discharge": 0.95, "grid_charge_allowed": True,
}

LOAD = {
    "base_hour_kwh": [0.2, 0.2, 0.2, 0.2, 0.2, 0.2, 0.3, 0.5, 0.4, 0.3, 0.3, 0.4,
                      0.5, 0.5, 0.4, 0.4, 0.5, 0.6, 0.7, 0.8, 0.7, 0.5, 0.4, 0.3],
    "flex": {"kw": 1.5, "duration_h": 1, "earliest_start_hour": 8, "end_by_hour": 17,
             "baseline_start_hour": 19},
}

SOIL = {
    "mode": "static", "known_clean_at": "2024-01-09T08:00:00+05:30",
    "rate_per_day": 0.002, "cap": 0.1, "rain_mm": 3.0, "rain_probability_pct": 60.0,
}

# Inside the pinned January fixture, so a server that cannot reach the archive serves
# the same days from the replay file and the shape still compares.
FIXTURE_ROWS = [
    {"date": "2024-01-11", "energy_kwh": 10.5},
    {"date": "2024-01-12", "energy_kwh": 11.6},
    {"date": "2024-01-13", "energy_kwh": 8.9},
]

PRESET = "delhi-fog"


def clone(value):
    return json.loads(json.dumps(value))


def preset_body(preset_id: str = PRESET) -> dict:
    return {"v": 1, "source": {"kind": "preset", "preset_id": preset_id},
            "save_evidence": False, "tariff_inr_kwh": None}


def csv_body() -> dict:
    return {"v": 1, "source": {"kind": "csv", "rows": clone(FIXTURE_ROWS)},
            "site": clone(SITE), "battery": clone(BATTERY), "load": clone(LOAD),
            "soil": clone(SOIL), "tariff_inr_kwh": 8.0, "wash_cost_inr": 150.0,
            "save_evidence": False}


def import_body(size_bytes: int = 60) -> dict:
    import base64
    payload = b"\x89PNG\r\n\x1a\n" + b"\x00" * max(0, size_bytes - 8)
    return {"v": 1, "mime": "image/png",
            "data_b64": base64.b64encode(payload).decode("ascii"),
            "consent": True, "site_ratings": {"dc_kwp": 3.0, "ac_kw": 3.0}}
