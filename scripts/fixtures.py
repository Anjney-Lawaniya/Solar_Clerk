# Solar_Clerk/scripts/fixtures.py
# python scripts/fixtures.py --dry-run      (offline: rebuild derived files, verify hashes)
# python scripts/fixtures.py               (fetch once, then pin; --force to re-fetch)
# python scripts/fixtures.py --lab-images  (offline: rewrite data/lab/ only, no payloads)
"""Solar Clerk fixture pinning: Open-Meteo archive/CAMS payloads plus replay configs.

Spec: ROADMAP.md section 8 ("Fixture provenance", fixture table) and section 5
("data/" layout). Standard library only: urllib.request for transport, the repo's
own backend modules for the declared synthetic PV series. Run from the repo root.

What it writes under data/ (originals and derived fixtures kept apart):
    raw/fog-weather.json        exact January archive response bytes
    raw/dust-weather.json       exact June archive response bytes
    raw/dust-air-quality.json   exact June CAMS response bytes
    fog-weather.json            the same January bytes, unmodified: replay fixture
    dust-weather.json           {"weather": ..., "air_quality": ...} joined replay
                                fixture with the original source hashes
    presets.json                the four locked presets: site/battery/load/soil,
                                declared synthetic PV rows, the 14-day healthy
                                reference grid, provenance tags
    manifest.json               exact URLs, UTC fetch time, replay clocks, SHA-256
                                hashes, coverage, provider credit
    lab/sample.csv              clean date,energy_kwh fixture on the replay dates
    lab/image-table-ok.png      synthetic screenshot of a printed table (accepted)
    lab/image-bar-refuse.png    synthetic bar chart, refused as NOT_TABLE
    lab/image-export-refuse.png synthetic export table, refused as UNIT_OR_METER

Replay alignment: ``weather.load_replay(name)`` reads ``data/<name>.json`` and the
manifest entry keyed by that name, so the fixture names are ``fog-weather`` and
``dust-weather``. A preset points at its fixture with ``replay_fixture`` and carries
its own ``clock``: the manifest clock is the fixture default, and api.py passes the
preset clock explicitly (three presets share the January archive at two clocks).

The synthetic PV series is declared, not measured: each complete local day's
expected AC energy comes from the same plant function as the ledger, and the
observed reading is ``round(expected * (1 - gap), 1)``. The gap per day is fixed in
PRESET_SPECS, so a re-run reproduces the same readings on the same payload.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import zlib
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import attribution, solar_pv, weather  # noqa: E402
from backend.contract import CONTRACT_VERSION, PRESET_IDS  # noqa: E402

DATA_DIR = ROOT / "data"
IST = weather.IST
SCHEMA = 1
FETCH_TIMEOUT_S = 20.0
USER_AGENT = "solar-clerk-fixtures/1"

# Delhi site, section 8: 28.61 N, 77.21 E, 25 deg tilt, due south, 3 kWp / 3 kW.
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

# Section 5 sandbox battery and load; scenario values, not advice for a chemistry.
# ``capacity_kwh`` here is the default for a custom CSV run (and the contract's own
# example): at 5 kWh the 18:00-06:00 block is not carryable, so a user's own run keeps
# LOAD_REDUCE reachable. Each preset overrides it with ``battery_kwh`` below.
BATTERY = {
    "capacity_kwh": 5.0,
    "soc_pct": 60.0,
    "floor_pct": 20.0,
    "warn_pct": 30.0,
    "charge_kw": 2.0,
    "discharge_kw": 2.0,
    "eta_charge": 0.95,
    "eta_discharge": 0.95,
    "grid_charge_allowed": True,
}
LOAD = {
    "base_hour_kwh": [
        0.2, 0.2, 0.2, 0.2, 0.2, 0.2, 0.3, 0.5, 0.4, 0.3, 0.3, 0.4,
        0.5, 0.5, 0.4, 0.4, 0.5, 0.6, 0.7, 0.8, 0.7, 0.5, 0.4, 0.3,
    ],
    "flex": {
        "kw": 1.5,
        "duration_h": 1,
        "earliest_start_hour": 8,
        "end_by_hour": 17,
        "baseline_start_hour": 19,
    },
}

SOIL_FOG = {
    "mode": "static",
    "known_clean_at": "2024-01-09T08:00:00+05:30",
    "rate_per_day": 0.002,
    "cap": 0.10,
    "rain_mm": 3.0,
    "rain_probability_pct": 60.0,
}
SOIL_CLEAR = dict(SOIL_FOG, known_clean_at="2024-01-16T08:00:00+05:30")
SOIL_DUST = {
    "mode": "hsu",
    "known_clean_at": "2024-06-03T00:00:00+05:30",
    "rate_per_day": 0.006,
    "cap": 0.10,
    "rain_mm": 3.0,
    "rain_probability_pct": 60.0,
}

# Exact section 8 queries. Recorded verbatim in the manifest, so a re-fetch asks the
# provider for precisely the same selection.
FOG_WX_URL = (
    "https://archive-api.open-meteo.com/v1/archive?latitude=28.61&longitude=77.21"
    "&start_date=2024-01-11&end_date=2024-01-18"
    "&hourly=global_tilted_irradiance%2Cshortwave_radiation%2Ctemperature_2m"
    "%2Cwind_speed_10m%2Crain%2Cweather_code"
    "&timezone=Asia%2FKolkata&wind_speed_unit=ms&tilt=25&azimuth=0"
)
DUST_WX_URL = (
    "https://archive-api.open-meteo.com/v1/archive?latitude=28.61&longitude=77.21"
    "&start_date=2024-06-03&end_date=2024-06-10"
    "&hourly=global_tilted_irradiance%2Ctemperature_2m%2Cwind_speed_10m%2Crain"
    "%2Cweather_code&timezone=Asia%2FKolkata&wind_speed_unit=ms&tilt=25&azimuth=0"
)
DUST_AQ_URL = (
    "https://air-quality-api.open-meteo.com/v1/air-quality?latitude=28.61"
    "&longitude=77.21&hourly=pm10%2Cpm2_5&start_date=2024-06-03&end_date=2024-06-10"
    "&timezone=Asia%2FKolkata"
)

PROVIDER = {
    "name": "Open-Meteo",
    "archive": "https://open-meteo.com/en/docs/historical-weather-api",
    "air_quality": "https://open-meteo.com/en/docs/air-quality-api",
    "credit": "Weather and CAMS air-quality series served by Open-Meteo; attribution "
              "and the provider's licence terms apply.",
    "licence": "https://open-meteo.com/en/license",
}

# gap = declared fraction of expected AC energy the synthetic reading does not show.
PRESET_SPECS = {
    "delhi-fog": {
        # The 5 kWh sandbox battery cannot carry the 18:00-06:00 block, so
        # every preset used to lead with LOAD_REDUCE. 7.0 kWh is the smallest
        # capacity whose outage is reachable at all; the fog day then needs a
        # 96% onset charge, which is the preset's own headline.
        "battery_kwh": 7.0,
        "fixture": "fog-weather",
        "clock": "2024-01-14T13:00:00+05:30",
        "soil": SOIL_FOG,
        "default_gap": 0.03,
        "gaps": {"2024-01-14": 0.06},
        "telemetry_note": "Declared synthetic inverter readings: fog on 14 Jan is "
                          "mostly a modelled-weather loss, so the residual stays small.",
    },
    "delhi-dust": {
        # June has a long solar day, so a larger battery needs no pre-charge;
        # 11.5 kWh is the smallest capacity where the block is carried with a
        # zero target, leaving the deferrable appliance as the real action.
        "battery_kwh": 11.5,
        "fixture": "dust-weather",
        "clock": "2024-06-06T13:00:00+05:30",
        "soil": SOIL_DUST,
        "default_gap": 0.02,
        "gaps": {"2024-06-08": 0.03},
        "telemetry_note": "Declared synthetic readings on the CAMS dust window; HSU "
                          "needs the PM series and the known-clean anchor.",
    },
    "fault-sim": {
        # Same fixture and clock as delhi-fog, so the same declared capacity:
        # the injected two-day residual must stay the headline.
        "battery_kwh": 7.0,
        "fixture": "fog-weather",
        "clock": "2024-01-14T13:00:00+05:30",
        "soil": SOIL_FOG,
        "default_gap": 0.03,
        "gaps": {"2024-01-12": 0.45, "2024-01-13": 0.45},
        "telemetry_note": "Injected test: two contiguous days at 55% of expected "
                          "(section 8 fault-sim). Not matched site evidence.",
    },
    "clear-control": {
        # January clear day; 12.0 kWh is the smallest capacity where the
        # block needs no pre-charge, so the clean array reports an ordinary
        # day instead of a load warning.
        "battery_kwh": 12.0,
        "fixture": "fog-weather",
        "clock": "2024-01-15T13:00:00+05:30",
        "soil": SOIL_CLEAR,
        "default_gap": 0.01,
        "gaps": {},
        "telemetry_note": "Clean synthetic array (SR=1 after the 16 Jan clean) with a "
                          "narrow residual; 17 Jan is the clearest day of the window.",
    },
}

# Section 3: declared healthy noise grid, r_ref in {-0.065, -0.055, ..., 0.065}.
HEALTHY_GRID = [round(-0.065 + 0.01 * index, 3) for index in range(14)]
RESERVED_MANIFEST_KEYS = (
    "v", "schema", "contract_version", "engine_rev", "weather_rev", "generated_utc",
    "site", "presets", "sources", "reserved_keys",
)


class FixtureError(Exception):
    """A pinning problem the operator must fix; the message is safe to print."""


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rfc3339(when: datetime) -> str:
    return weather.format_rfc3339(when)


def utc_stamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise FixtureError(f"cannot read {path}: {error.strerror}") from None


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _write_json(path: Path, payload) -> None:
    text = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    _write(path, text.encode("utf-8"))


def _load_json(path: Path):
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise FixtureError(f"cannot parse {path}: {error}") from None


def fetch_bytes(url: str, *, timeout_s: float = FETCH_TIMEOUT_S) -> bytes:
    """One GET with a bounded timeout; a second attempt only after a transport error."""
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
    )
    last_error = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                if response.status != 200:
                    raise FixtureError(f"provider returned HTTP {response.status}")
                return response.read()
        except urllib.error.HTTPError as error:
            raise FixtureError(f"provider returned HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = error
    raise FixtureError(f"provider unreachable: {last_error}")


def obtain(path: Path, url: str, *, network: bool, force: bool) -> tuple[bytes, str]:
    """Return the pinned bytes and how they were obtained."""
    if path.is_file() and not force:
        return _read(path), "pinned"
    if not network:
        raise FixtureError(
            f"{path.name} is missing and --dry-run does not fetch; "
            "run without --dry-run once, or pass --data-dir"
        )
    data = fetch_bytes(url)
    _write(path, data)
    return data, "fetched"


def _payload(data: bytes, label: str) -> dict:
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise FixtureError(f"{label} is not UTF-8 JSON") from None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("hourly"), dict):
        raise FixtureError(f"{label} has no hourly block")
    if parsed.get("error"):
        raise FixtureError(f"{label} reports a provider error")
    return parsed


def _coverage(payload: dict) -> dict:
    hourly = payload["hourly"]
    times = hourly.get("time") or []
    return {
        "start": times[0] if times else None,
        "end": times[-1] if times else None,
        "hours": len(times),
        "columns": sorted(key for key in hourly if key != "time"),
    }


def _day_bounds(rows) -> dict:
    """Complete local days of a fixture, in order, with their expected AC energy."""
    counts = weather.complete_local_days(rows)
    complete = [day for day, count in counts.items() if count == 24]
    return {"counts": counts, "complete": complete}


def soil_block(soil: dict) -> dict:
    """Preset soil config in the engine's shape: timestamps become aware datetimes."""
    block = dict(soil)
    clean_at = block.get("known_clean_at")
    if isinstance(clean_at, str):
        block["known_clean_at"] = weather.parse_local_time(clean_at)
    return block


def expected_days(rows, soil) -> dict:
    """Declared expected AC kWh per complete local day, from the ledger's plant."""
    block = soil_block(soil)
    plant = attribution.plant_from_site(SITE)
    geometry = attribution.geometry_from_site(SITE)
    out = {}
    for day in _day_bounds(rows)["complete"]:
        day_hours = weather.hours_for_local_day(rows, day)
        noon = datetime(day.year, day.month, day.day, 12, tzinfo=IST)
        state = attribution.static_soiling_ratio(block, noon)
        ratio = state.ratio if state.known else 1.0
        row = attribution.daily_waterfall(
            day_hours,
            plant,
            geometry,
            None,
            day=day,
            soiling_ratio=ratio,
            soiling_mode=state.mode,
            complete=True,
        )
        out[day.isoformat()] = {
            "expected_kwh": round(row.expected_kwh, 1),
            "expected_exact_kwh": round(row.expected_kwh, 6),
            "soiling_ratio": round(ratio, 6),
            "hours": len(day_hours),
        }
    return out


def build_telemetry(preset_id: str, expected: dict) -> list:
    spec = PRESET_SPECS[preset_id]
    rows = []
    for day, values in expected.items():
        gap = float(spec["gaps"].get(day, spec["default_gap"]))
        observed = round(values["expected_exact_kwh"] * (1.0 - gap), 1)
        rows.append({
            "date": day,
            "energy_kwh": observed,
            "declared_gap": gap,
            "expected_kwh": values["expected_kwh"],
            "provenance": "synthetic_pv",
        })
    return rows


def build_healthy_reference(expected: dict) -> dict:
    """14 declared healthy days on the section 3 noise grid, tied to this plant."""
    values = list(expected.values())
    if not values:
        raise FixtureError("no complete day to anchor the healthy reference")
    baseline = sum(item["expected_exact_kwh"] for item in values) / len(values)
    rows = []
    for index, r_ref in enumerate(HEALTHY_GRID, start=1):
        rows.append({
            "day": f"healthy-ref-{index:02d}",
            "r_ref": r_ref,
            "expected_kwh": round(baseline, 1),
            "observed_kwh": round(baseline * (1.0 - r_ref), 1),
        })
    return {
        "synthetic": True,
        "n": len(rows),
        "label": f"simulated healthy reference, n={len(rows)}",
        "grid": list(HEALTHY_GRID),
        "baseline_expected_kwh": round(baseline, 1),
        "rows": rows,
        "note": "Generated from a locked manifest and the declared noise grid; "
                "observed = expected * (1 - r_ref). Not linked to site reliability.",
    }


def build_preset(preset_id: str, expected: dict) -> dict:
    spec = PRESET_SPECS[preset_id]
    return {
        "preset_id": preset_id,
        "replay_fixture": spec["fixture"],
        "clock": spec["clock"],
        "site": dict(SITE),
        "battery": dict(BATTERY, capacity_kwh=spec["battery_kwh"]),
        "load": {"base_hour_kwh": list(LOAD["base_hour_kwh"]), "flex": dict(LOAD["flex"])},
        "soil": dict(spec["soil"]),
        "tariff_inr_kwh": 8.0,
        "wash_cost_inr": 150.0,
        "telemetry": {
            "mode": "interval",
            "provenance": "synthetic_pv",
            "rows": build_telemetry(preset_id, expected),
        },
        "healthy_reference": build_healthy_reference(expected),
        "provenance_tags": ["modeled_weather", "synthetic_pv"],
        "notes": [spec["telemetry_note"],
                  f"Declared {spec['battery_kwh']:g} kWh battery for this preset: the "
                  "5 kWh sandbox default cannot carry the 18:00-06:00 block.",
                  "Weather is modelled archive data, not a rooftop sensor."],
    }


def _sources_with_kept_how(previous: dict, sources: list) -> list:
    """Keep the recorded provenance of a source whose bytes did not change.

    A ``--dry-run`` reads the pinned payloads instead of fetching them, so this run's
    own ``how`` would say "pinned" for a file that was fetched once. The manifest is a
    provenance record, not a log of the last run: unchanged bytes keep their history.
    """
    kept = {
        source.get("role"): source
        for source in (previous.get("sources") or ())
        if isinstance(source, dict)
    }
    for source in sources:
        before = kept.get(source["role"]) or {}
        if before.get("sha256") == source["sha256"] and before.get("how"):
            source["how"] = before["how"]
    return sources


def _entry(name, path, raw_path, url, payload_bytes, file_bytes, fetched_at,
           sources, clock, notes, healthy=None) -> dict:
    payload = _payload(payload_bytes, name)
    entry = {
        "path": f"data/{path.name}",
        "raw_path": f"data/raw/{raw_path.name}",
        "provenance": "modeled_weather",
        "clock": clock,
        "weather_fetched_at": fetched_at,
        "fetched_at_utc": fetched_at,
        "sha256": sha256_hex(file_bytes),
        "source_hashes": [f"{path.name}:{sha256_hex(file_bytes)}"],
        "sources": sources,
        "coverage": _coverage(payload),
        "units": payload.get("hourly_units") or {},
        "location": {
            "lat": payload.get("latitude"),
            "lon": payload.get("longitude"),
            "requested": {"lat": SITE["lat"], "lon": SITE["lon"]},
            "elevation_m": payload.get("elevation"),
            "precision": "requested site coordinates; provider grid is not a rooftop",
        },
        "provider": dict(PROVIDER),
        "notes": list(notes),
    }
    if healthy:
        entry["healthy_ref_residual"] = list(healthy)
    return entry


def build_sample_csv(rows) -> str:
    """Clean interval CSV on the replay dates; UTF-8, LF, plain decimals."""
    lines = ["date,energy_kwh"]
    for row in rows:
        lines.append(f"{row['date']},{row['energy_kwh']:.1f}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# Lab screenshots: synthetic PNG fixtures for the import and refusal flow
# --------------------------------------------------------------------------- #
#
# Three small images, drawn here with the standard library only, so a fresh clone can
# rebuild them without a camera, a screenshot tool or an image library. They are
# fixtures for the screenshot path, and each one is meant to reach a different branch:
#
#   lab/image-table-ok.png      a printed daily table, accepted for human review
#   lab/image-bar-refuse.png    a bar chart with no printed rows: NOT_TABLE
#   lab/image-export-refuse.png a table headed "Grid export (kWh)": UNIT_OR_METER
#
# What the gate decides for each is listed in LAB_EXPECTATIONS and printed on write;
# the model's reading of the image is the only part a human has to confirm.

LAB_IMAGES = ("image-table-ok.png", "image-bar-refuse.png", "image-export-refuse.png")
LAB_EXPECTATIONS = {
    "image-table-ok.png": ("table", "Daily AC generation (kWh)", "REVIEW_REQUIRED"),
    "image-bar-refuse.png": ("bar_chart", None, "REFUSED:NOT_TABLE"),
    "image-export-refuse.png": ("table", "Grid export (kWh)", "REFUSED:UNIT_OR_METER"),
}

# 5x7 bitmap font: caps, digits and the punctuation these three sheets use. Drawing
# real glyphs keeps the fixtures legible to a vision model without any dependency.
_FONT = {
    "A": (".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".###.", "#...#", "#....", "#....", "#....", "#...#", ".###."),
    "D": ("####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": ("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "G": (".###.", "#...#", "#....", "#.###", "#...#", "#...#", ".###."),
    "H": ("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "I": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "#####"),
    "J": ("..###", "...#.", "...#.", "...#.", "...#.", "#..#.", ".##.."),
    "K": ("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#...#", "#...#", "#...#", "#...#"),
    "N": ("#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#", "#...#"),
    "O": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "Q": (".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": ("#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "W": ("#...#", "#...#", "#...#", "#.#.#", "#.#.#", "##.##", "#...#"),
    "X": ("#...#", "#...#", ".#.#.", "..#..", ".#.#.", "#...#", "#...#"),
    "Y": ("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "Z": ("#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"),
    "0": (".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"),
    "3": ("#####", "...#.", "..#..", "...#.", "....#", "#...#", ".###."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": ("..##.", ".#...", "#....", "####.", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##.."),
    " ": (".....", ".....", ".....", ".....", ".....", ".....", "....."),
    ".": (".....", ".....", ".....", ".....", ".....", ".##..", ".##.."),
    ",": (".....", ".....", ".....", ".....", ".##..", ".##..", ".#..."),
    "-": (".....", ".....", ".....", "#####", ".....", ".....", "....."),
    ":": (".....", ".##..", ".##..", ".....", ".##..", ".##..", "....."),
    "(": ("...#.", "..#..", ".#...", ".#...", ".#...", "..#..", "...#."),
    ")": (".#...", "..#..", "...#.", "...#.", "...#.", "..#..", ".#..."),
    "/": ("....#", "....#", "...#.", "..#..", ".#...", "#....", "#...."),
    "%": ("##..#", "##..#", "...#.", "..#..", ".#...", "#..##", "#..##"),
}

_INK = (31, 41, 55)
_MUTED = (90, 107, 123)
_RULE = (203, 213, 225)
_BAND = (241, 245, 249)
_ACCENT = (217, 119, 6)
_PAPER = (255, 255, 255)
_BAR = (180, 83, 9)


class _Canvas:
    """A white RGB sheet with a few primitives; enough for a legible fixture."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self.rows = [bytearray(bytes(_PAPER) * width) for _ in range(height)]

    def rect(self, x: int, y: int, width: int, height: int, colour) -> None:
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.width, x + width), min(self.height, y + height)
        band = bytes(colour)
        for row in range(y0, y1):
            self.rows[row][x0 * 3:x1 * 3] = band * (x1 - x0)

    def text(self, x: int, y: int, message: str, colour=_INK, scale: int = 2) -> int:
        cursor = x
        for char in message.upper():
            glyph = _FONT.get(char, _FONT[" "])
            for row_index, bits in enumerate(glyph):
                for column, bit in enumerate(bits):
                    if bit == "#":
                        self.rect(cursor + column * scale, y + row_index * scale,
                                  scale, scale, colour)
            cursor += 6 * scale
        return cursor

    def line(self, x: int, y: int, width: int, colour=_RULE, thickness: int = 1) -> None:
        self.rect(x, y, width, thickness, colour)

    def to_png(self) -> bytes:
        return _png(self.width, self.height, self.rows)


def _png(width: int, height: int, rows) -> bytes:
    """Minimal RGB PNG: 8-bit truecolour, no interlace, one zlib stream."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _lab_sheet(subtitle: str, footer: str) -> _Canvas:
    """The shared frame: app title bar, one subtitle line, a footer."""
    canvas = _Canvas(780, 620)
    canvas.rect(0, 0, canvas.width, 84, _INK)
    canvas.text(28, 26, "INVERTER APP  /  DAILY TOTALS", _PAPER, 2)
    canvas.text(28, 112, subtitle, _INK, 3)
    canvas.text(28, canvas.height - 40, footer, _MUTED, 2)
    return canvas


def _table_image(rows, footer: str, subtitle: str) -> bytes:
    """A printed two-column table: date, then one value per row."""
    canvas = _lab_sheet(subtitle, footer)
    canvas.rect(28, 176, 724, 44, _BAND)
    canvas.text(48, 190, "DATE", _MUTED, 2)
    canvas.text(600, 190, "KWH", _MUTED, 2)
    canvas.line(28, 220, 724, _INK, 2)
    y = 236
    for row in rows[:7]:
        canvas.text(48, y + 10, row["date"], _INK, 2)
        canvas.text(600, y + 10, f"{float(row['energy_kwh']):.1f}", _INK, 2)
        y += 44
        canvas.line(28, y - 4, 724, _RULE, 1)
    return canvas.to_png()


def _bar_image(rows, footer: str) -> bytes:
    """A bar chart: bars and day labels, no printed table and no ISO dates."""
    canvas = _lab_sheet("Daily AC generation (kWh)", footer)
    base, top = 460, 240
    canvas.line(60, base, 660, _INK, 2)
    canvas.text(28, top - 30, "KWH", _MUTED, 2)
    peak = max(float(row["energy_kwh"]) for row in rows[:7]) or 1.0
    slot = 84
    for index, row in enumerate(rows[:7]):
        height = int((base - top) * float(row["energy_kwh"]) / peak)
        x = 78 + index * slot
        canvas.rect(x, base - height, 52, height, _BAR)
        canvas.rect(x, base - height, 52, 6, _ACCENT)
        day = row["date"][-2:]
        canvas.text(x + 4, base + 16, f"{day} JAN", _MUTED, 2)
    return canvas.to_png()


def build_lab_images(rows) -> dict:
    """The three lab PNGs, keyed by file name; ``rows`` is the replay telemetry."""
    if not rows:
        raise FixtureError("lab images need at least one telemetry row")
    return {
        "image-table-ok.png": _table_image(
            rows, "TOTALS FOR THE WEEK  /  AC GENERATION", "Daily AC generation (kWh)"),
        "image-bar-refuse.png": _bar_image(rows, "CHART VIEW  /  AC GENERATION"),
        "image-export-refuse.png": _table_image(
            rows, "EXPORTED TO GRID  /  BILLING PERIOD", "Grid export (kWh)"),
    }


def write_lab_images(data_dir: Path, rows) -> list:
    """Write the three fixtures and print what each one is for."""
    written = []
    for name, data in build_lab_images(rows).items():
        path = data_dir / "lab" / name
        _write(path, data)
        kind, header, expected = LAB_EXPECTATIONS[name]
        shown = f' header="{header}"' if header else ""
        print(f"lab/{name:<24} {len(data):>6} B  kind={kind}{shown}  -> {expected}")
        written.append(path)
    return written


def verify(data_dir: Path) -> list:
    """Re-normalize every pinned fixture through the live replay loader."""
    report = []
    for name in ("fog-weather", "dust-weather"):
        snapshot = weather.load_replay(name, data_dir=data_dir)
        days = _day_bounds(snapshot.weather.hours)
        report.append({
            "fixture": name,
            "hours": len(snapshot.weather.hours),
            "dropped": len(snapshot.weather.dropped_hours),
            "complete_days": [day.isoformat() for day in days["complete"]],
            "clock": rfc3339(snapshot.clock) if snapshot.clock else None,
            "hashes": len(snapshot.source_hashes),
            "provenance": snapshot.provenance,
        })
    return report


def lab_images_only(data_dir: Path) -> int:
    """Rewrite data/lab/ from the pinned presets: no network, no raw payloads."""
    presets = _load_json(data_dir / "presets.json") or {}
    fog = (presets.get("presets") or {}).get("delhi-fog") or {}
    rows = (fog.get("telemetry") or {}).get("rows") or []
    if not rows:
        raise FixtureError("data/presets.json has no delhi-fog telemetry rows")
    _write(data_dir / "lab" / "sample.csv", build_sample_csv(rows).encode("utf-8"))
    print(f"lab/sample.csv            {len(rows)} rows")
    write_lab_images(data_dir, rows)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", default=None, help="override the data directory")
    parser.add_argument("--dry-run", action="store_true",
                        help="no network: rebuild derived files from pinned payloads")
    parser.add_argument("--force", action="store_true", help="re-fetch pinned payloads")
    parser.add_argument("--lab-images", action="store_true",
                        help="write only the lab CSV and screenshots from pinned presets")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).resolve() if args.data_dir else DATA_DIR
    if args.lab_images:
        return lab_images_only(data_dir)
    network = not args.dry_run
    previous = _load_json(data_dir / "manifest.json") or {}
    fetched_at = utc_stamp()

    fog_raw, fog_how = obtain(data_dir / "raw" / "fog-weather.json", FOG_WX_URL,
                              network=network, force=args.force)
    dust_wx_raw, dust_wx_how = obtain(data_dir / "raw" / "dust-weather.json",
                                      DUST_WX_URL, network=network, force=args.force)
    dust_aq_raw, dust_aq_how = obtain(data_dir / "raw" / "dust-air-quality.json",
                                      DUST_AQ_URL, network=network, force=args.force)

    fog_payload = _payload(fog_raw, "fog-weather")
    dust_wx = _payload(dust_wx_raw, "dust-weather")
    dust_aq = _payload(dust_aq_raw, "dust-air-quality")

    # Original bytes for the January window are also the replay fixture: unmodified.
    _write(data_dir / "fog-weather.json", fog_raw)
    joined = {
        "weather": dust_wx,
        "air_quality": dust_aq,
        "source_sha256": {
            "dust-weather.json": sha256_hex(dust_wx_raw),
            "dust-air-quality.json": sha256_hex(dust_aq_raw),
        },
        "source_urls": {"weather": DUST_WX_URL, "air_quality": DUST_AQ_URL},
        "provenance": "modeled_weather",
    }
    dust_bytes = (json.dumps(joined, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _write(data_dir / "dust-weather.json", dust_bytes)

    fog_rows = weather.normalize_open_meteo(fog_payload, tz=IST).hours
    dust_rows = weather.normalize_open_meteo(dust_wx, air_quality=dust_aq, tz=IST).hours
    if not fog_rows or not dust_rows:
        raise FixtureError("a pinned payload produced no usable hours")

    presets = {}
    for preset_id in PRESET_IDS:
        if preset_id not in PRESET_SPECS:
            raise FixtureError(f"no locked spec for preset {preset_id}")
        spec = PRESET_SPECS[preset_id]
        rows = dust_rows if spec["fixture"] == "dust-weather" else fog_rows
        presets[preset_id] = build_preset(preset_id, expected_days(rows, spec["soil"]))

    healthy = HEALTHY_GRID
    manifest = {
        "v": SCHEMA,
        "schema": "solar-clerk-data-manifest:v1",
        "contract_version": CONTRACT_VERSION,
        "engine_rev": solar_pv.MODEL_REV,
        "weather_rev": weather.WEATHER_REV,
        "generated_utc": fetched_at,
        "site": dict(SITE),
        "reserved_keys": list(RESERVED_MANIFEST_KEYS),
        "presets": {
            preset_id: {
                "replay_fixture": spec["fixture"],
                "clock": spec["clock"],
                "provenance_tags": presets[preset_id]["provenance_tags"],
            }
            for preset_id, spec in PRESET_SPECS.items()
        },
        "sources": _sources_with_kept_how(previous, [
            {"role": "fog-weather", "url": FOG_WX_URL, "how": fog_how,
             "sha256": sha256_hex(fog_raw)},
            {"role": "dust-weather", "url": DUST_WX_URL, "how": dust_wx_how,
             "sha256": sha256_hex(dust_wx_raw)},
            {"role": "dust-air-quality", "url": DUST_AQ_URL, "how": dust_aq_how,
             "sha256": sha256_hex(dust_aq_raw)},
        ]),
        "fog-weather": _entry(
            "fog-weather", data_dir / "fog-weather.json",
            data_dir / "raw" / "fog-weather.json", FOG_WX_URL, fog_raw, fog_raw,
            fetched_at,
            [{"role": "weather", "url": FOG_WX_URL, "sha256": sha256_hex(fog_raw),
              "bytes": len(fog_raw)}],
            PRESET_SPECS["delhi-fog"]["clock"],
            ["Delhi 11-18 Jan 2024 archive, unmodified provider payload.",
             "14 Jan is the documented low-visibility day; the archived GTI is modelled.",
             "Three presets replay this payload: delhi-fog, fault-sim, clear-control."],
            healthy),
        "dust-weather": _entry(
            "dust-weather", data_dir / "dust-weather.json",
            data_dir / "raw" / "dust-weather.json", DUST_WX_URL, dust_wx_raw,
            dust_bytes, fetched_at,
            [{"role": "weather", "url": DUST_WX_URL, "sha256": sha256_hex(dust_wx_raw),
              "bytes": len(dust_wx_raw)},
             {"role": "air_quality", "url": DUST_AQ_URL,
              "sha256": sha256_hex(dust_aq_raw), "bytes": len(dust_aq_raw)}],
            PRESET_SPECS["delhi-dust"]["clock"],
            ["Delhi 3-10 Jun 2024 archive joined with the CAMS PM10/PM2.5 series.",
             "PM is modelled (CAMS), not a roof dust sensor; a dry-season stress case.",
             "The original provider responses are pinned under data/raw/."],
            healthy),
    }
    for name in ("fog-weather", "dust-weather"):
        kept = previous.get(name) or {}
        if kept.get("fetched_at_utc") and kept.get("sha256") == manifest[name]["sha256"]:
            # Reuse the original fetch time when the bytes are unchanged.
            manifest[name]["fetched_at_utc"] = kept["fetched_at_utc"]
            manifest[name]["weather_fetched_at"] = kept.get(
                "weather_fetched_at", kept["fetched_at_utc"]
            )
            manifest[name]["sources"] = kept.get("sources", manifest[name]["sources"])
    manifest["dust-weather"]["source_hashes"] = [
        f"dust-weather.json:{sha256_hex(dust_wx_raw)}",
        f"dust-air-quality.json:{sha256_hex(dust_aq_raw)}",
    ]

    unchanged = all(
        (previous.get(name) or {}).get("sha256") == manifest[name]["sha256"]
        for name in ("fog-weather", "dust-weather")
    ) and previous.get("generated_utc")
    generated = previous["generated_utc"] if unchanged else fetched_at
    manifest["generated_utc"] = generated
    _write_json(data_dir / "presets.json", {
        "v": SCHEMA,
        "schema": "solar-clerk-presets:v1",
        "generated_utc": generated,
        "engine_rev": solar_pv.MODEL_REV,
        "site": dict(SITE),
        "provenance_tags": ["measured_operational", "measured_aggregate",
                            "modeled_weather", "synthetic_pv", "synthetic_image"],
        "presets": presets,
    })
    _write_json(data_dir / "manifest.json", manifest)

    fog_preset = presets["delhi-fog"]
    _write(data_dir / "lab" / "sample.csv",
           build_sample_csv(fog_preset["telemetry"]["rows"]).encode("utf-8"))
    write_lab_images(data_dir, fog_preset["telemetry"]["rows"])

    print(f"data dir: {data_dir}")
    print(f"fog-weather.json   {len(fog_raw):>7} B  sha256 {sha256_hex(fog_raw)[:16]}")
    print(f"dust-weather.json  {len(dust_wx_raw):>7} B  sha256 {sha256_hex(dust_wx_raw)[:16]}")
    print(f"dust-air-quality   {len(dust_aq_raw):>7} B  sha256 {sha256_hex(dust_aq_raw)[:16]}")
    for row in verify(data_dir):
        print(f"{row['fixture']:<12} hours={row['hours']} dropped={row['dropped']} "
              f"complete_days={len(row['complete_days'])} clock={row['clock']}")
    for preset_id, preset in presets.items():
        gaps = ", ".join(
            f"{row['date']}={row['declared_gap']:.2f}"
            for row in preset["telemetry"]["rows"]
            if row["declared_gap"] != PRESET_SPECS[preset_id]["default_gap"]
        )
        print(f"{preset_id:<14} {len(preset['telemetry']['rows'])} rows  "
              f"fixture={preset['replay_fixture']}  clock={preset['clock']}  "
              f"battery={preset['battery']['capacity_kwh']:g}kWh  "
              f"gaps: {gaps or 'default only'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except FixtureError as error:
        print(f"fixtures: {error}", file=sys.stderr)
        raise SystemExit(1) from None


