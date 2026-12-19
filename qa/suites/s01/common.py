"""Fixtures and helpers shared by every Suite 1 probe.

Two rules keep the suite honest and repeatable:

* Sessions and idempotency keys are uuid5 fixtures with fixed namespaces, so two
  runs of the harness send the same bytes. They are test values, not capabilities.
* Bodies are built from the same numbers the locked presets use, so a probe's
  expected value is written next to the input it belongs to instead of being read
  from the file the backend is about to read.
"""

from __future__ import annotations

import base64
import json
import uuid
from pathlib import Path

NAMESPACE = uuid.UUID("6f1d3c4a-2b8e-4c5d-9a71-0c3e5b7d9f21")


def fixture_uuid(name: str) -> str:
    return str(uuid.uuid5(NAMESPACE, name))


SESSION_A = fixture_uuid("s01/session-a")
SESSION_B = fixture_uuid("s01/session-b")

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

# Inside the pinned fog fixture, so a run served from the archive and a run served
# from the replay file agree that these are complete past days.
FIXTURE_ROWS = [
    {"date": "2024-01-11", "energy_kwh": 10.5},
    {"date": "2024-01-12", "energy_kwh": 11.6},
    {"date": "2024-01-13", "energy_kwh": 8.9},
]

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
PNG_B64 = base64.b64encode(PNG_BYTES).decode("ascii")


def clone(value):
    return json.loads(json.dumps(value))


def preset_body(preset_id="delhi-fog", **extra) -> dict:
    body = {"v": 1, "source": {"kind": "preset", "preset_id": preset_id},
            "save_evidence": False, "tariff_inr_kwh": None}
    body.update(extra)
    return body


def csv_body(rows=None, **extra) -> dict:
    body = {"v": 1, "source": {"kind": "csv",
                              "rows": clone(rows if rows is not None else FIXTURE_ROWS)},
            "site": clone(SITE), "battery": clone(BATTERY), "load": clone(LOAD),
            "soil": clone(SOIL), "tariff_inr_kwh": 8.0, "wash_cost_inr": 150.0,
            "save_evidence": False}
    body.update(extra)
    return body


def reviewed_body(import_id, rows=None, **extra) -> dict:
    body = csv_body()
    body["source"] = {"kind": "reviewed_import", "import_id": import_id,
                      "rows": clone(rows if rows is not None else FIXTURE_ROWS)}
    body.update(extra)
    return body


def live_body(**extra) -> dict:
    body = {"v": 1, "source": {"kind": "live", "site": clone(SITE)},
            "save_evidence": False, "tariff_inr_kwh": None}
    body.update(extra)
    return body


def import_body(data_b64=None, mime="image/png", dc=3.0, ac=3.0, consent=True) -> dict:
    return {"v": 1, "mime": mime, "data_b64": PNG_B64 if data_b64 is None else data_b64,
            "consent": consent, "site_ratings": {"dc_kwp": dc, "ac_kw": ac}}


def headers(session=None, key=None, origin=None, content_type=None) -> dict:
    found = {}
    if session is not None:
        found["X-Solar-Session"] = session
    if key is not None:
        found["Idempotency-Key"] = key
    if origin is not None:
        found["Origin"] = origin
    if content_type is not None:
        found["Content-Type"] = content_type
    return found


def check(label, ok, got=None) -> dict:
    entry = {"label": label, "ok": bool(ok)}
    if got is not None:
        entry["got"] = got
    return entry


def flaw(label, found) -> dict:
    return {"label": label, "found": bool(found)}


def envelope(answer) -> dict:
    body = answer.get("json")
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return body["error"]
    return {}


def deep_set(body, path, value):
    """Set body['a']['b'] where path is 'a.b'; a leading '[' indexes a list."""
    parts = path.split(".")
    target = body
    for part in parts[:-1]:
        target = target[part]
    last = parts[-1]
    if last.endswith("]"):
        name, index = last[:-1].split("[")
        target[name][int(index)] = value
    else:
        target[last] = value
    return body


class StoreFile:
    """Direct access to the file backend's JSON document, for state setup only.

    Some states a worker reaches (a claimed job, a passed deadline) have no route
    that produces them, so a probe writes them with the same store code the server
    uses, or patches the documented item fields. Reading them back always goes
    through the HTTP route.
    """

    def __init__(self, store_dir):
        self.path = Path(store_dir) / "store.json"

    def read(self) -> dict:
        if not self.path.exists():
            return {"v": 1, "items": {}}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def write(self, doc: dict) -> None:
        self.path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def item(self, session, import_id) -> dict | None:
        doc = self.read()
        return (doc.get("items", {}).get("SESSION#" + session, {})
                .get("IMP#" + import_id))

    def patch_import(self, session, import_id, **fields) -> dict:
        doc = self.read()
        bucket = doc.setdefault("items", {}).setdefault("SESSION#" + session, {})
        item = bucket.get("IMP#" + import_id)
        if item is None:
            raise KeyError("no stored job " + import_id)
        item.update(fields)
        self.write(doc)
        return item

    def import_count(self) -> int:
        doc = self.read()
        return sum(1 for bucket in doc.get("items", {}).values()
                   for key in bucket if key.startswith("IMP#"))


def store_handle(store_dir):
    """A real Store over the same directory the server is using."""
    from backend.store import Store

    return Store("file", local_dir=str(store_dir))
