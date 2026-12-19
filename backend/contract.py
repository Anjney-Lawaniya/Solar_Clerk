"""Solar Clerk frozen v1 wire contract: strict validation and CSV normalisation.

Spec: ROADMAP.md section 5 ("JSON wire conventions", "Frontend <-> HTTP API").
Pure standard library: no I/O, no clock reads, no boto3. This module is the only
owner of shapes, bounds and the error envelope; api.py maps ContractError onto
HTTP status codes. Anything not explicitly allowed here is refused, so changing
it means editing section 5 and both sides of the contract together.

Validated inputs come back as plain dicts (keys documented on each validator)
plus the small dataclasses below. Public surface:
    ContractError, DayEnergy, NormalizedRows, RunSource, RunRequest, ImportRequest
    parse_date, parse_timestamp, normalize_energy_rows, parse_csv,
    check_rows_not_future, validate_run_request, validate_import_request
    CONTRACT_VERSION, ERROR_CODES, REFUSAL_REASONS, PRESET_IDS, MOUNT_VALUES,
    SOIL_MODES, SOURCE_KINDS, CSV_MAX_ROWS, IMPORT_MAX_ROWS, IMPORT_MAX_BYTES,
    PHYSICAL_AC_CAP_HOURS, SANITY_DC_HOURS
"""

from __future__ import annotations

import base64
import binascii
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

CONTRACT_VERSION = 1
ERROR_CODES = ("BAD_REQUEST", "NOT_FOUND", "TOO_LARGE", "LIMIT", "UNAVAILABLE")
REFUSAL_REASONS = (
    "NOT_TABLE", "INVALID_SCHEMA", "UNIT_OR_METER", "DATE_OR_ORDER", "COUNTER_RESET",
    "PHYSICAL_BOUND", "MANUAL_CHECK", "AI_UNAVAILABLE", "LIMIT", "TIMEOUT",
)
PRESET_IDS = ("delhi-fog", "delhi-dust", "fault-sim", "clear-control")
MOUNT_VALUES = ("open_rack_glass_polymer", "close_mount_glass_glass")
SOIL_MODES = ("static", "hsu", "unknown")
SOURCE_KINDS = ("preset", "csv", "reviewed_import", "live")
IMPORT_MIMES = ("image/png", "image/jpeg")

CSV_MAX_ROWS = 31
IMPORT_MAX_ROWS = 14
IMPORT_MAX_BYTES = 1024 * 1024
PHYSICAL_AC_CAP_HOURS = 24
SANITY_DC_HOURS = 12
MAX_KWP = 100.0

_PRESET_BODY_KEYS = ("v", "source", "save_evidence", "tariff_inr_kwh")
_RUN_BODY_KEYS = ("v", "source", "site", "battery", "load", "soil", "tariff_inr_kwh",
                  "wash_cost_inr", "save_evidence")
_SITE_KEYS = ("lat", "lon", "alt_m", "tilt_deg", "az_north_deg", "dc_kwp", "ac_kw",
              "mount", "gamma_c", "inverter_eff")
_BATTERY_KEYS = ("capacity_kwh", "soc_pct", "floor_pct", "warn_pct", "charge_kw",
                 "discharge_kw", "eta_charge", "eta_discharge", "grid_charge_allowed")
_FLEX_KEYS = ("kw", "duration_h", "earliest_start_hour", "end_by_hour",
              "baseline_start_hour")
_SOIL_KEYS = ("mode", "known_clean_at", "rate_per_day", "cap", "rain_mm",
              "rain_probability_pct")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d{1,6})?([Zz]|[+-]\d{2}:\d{2})$")
_DECIMAL_RE = re.compile(r"^\d+(\.\d{1,3})?$")
_IMPORT_ID_RE = re.compile(r"^imp_[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


class ContractError(Exception):
    """A v1 contract violation: HTTP-style code, JSON field path, safe message."""

    def __init__(self, code, field, message, reason=None):
        if code not in ERROR_CODES:
            raise ValueError(f"unknown contract error code: {code!r}")
        if reason is not None and reason not in REFUSAL_REASONS:
            raise ValueError(f"unknown refusal reason: {reason!r}")
        super().__init__(message)
        self.code, self.field, self.message, self.reason = code, field, message, reason

    def to_envelope(self):
        """Section 5 general error body; ``field`` is nullable."""
        return {"v": CONTRACT_VERSION,
                "error": {"code": self.code, "field": self.field, "message": self.message}}

    def __str__(self):
        return f"{self.code} {self.field}: {self.message}"


def _bad(field, message, reason=None):
    raise ContractError("BAD_REQUEST", field, message, reason)


def _mapping(value, field):
    if not isinstance(value, dict):
        _bad(field, "Expected a JSON object.")
    return value


def _keys(value, field, required, optional=()):
    for key in value:
        if key not in required and key not in optional:
            _bad(f"{field}.{key}", "Unknown key.")
    for key in required:
        if key not in value:
            _bad(f"{field}.{key}", "Missing required key.")
    return value


def _int(value, field, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        _bad(field, "Expected an integer.")
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        _bad(field, f"Must be within {minimum}..{maximum}.")
    return value


def _num(value, field, minimum=None, maximum=None, nullable=False, upper_open=False,
         lower_open=False):
    if value is None:
        if nullable:
            return None
        _bad(field, "Expected a finite number.")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _bad(field, "Expected a finite number.")
    try:
        number = float(value)
    except OverflowError:
        # 1e309 arrives as an integer past float range (json parses it through
        # Decimal), so float() would raise where the contract wants a refusal.
        _bad(field, "Expected a finite number.")
    if not math.isfinite(number):
        _bad(field, "Expected a finite number.")
    if minimum is not None and (number <= minimum if lower_open else number < minimum):
        _bad(field, f"Must be {'above' if lower_open else 'at least'} {minimum}.")
    if maximum is not None and (number >= maximum if upper_open else number > maximum):
        _bad(field, f"Must be {'below' if upper_open else 'at most'} {maximum}.")
    return number


def _bool(value, field):
    if not isinstance(value, bool):
        _bad(field, "Expected true or false.")
    return value


def _str(value, field, max_length=200):
    if not isinstance(value, str) or not 0 < len(value) <= max_length:
        _bad(field, f"Expected a string of 1 to {max_length} characters.")
    return value


def _choice(value, field, allowed):
    text = _str(value, field, 60)
    if text not in allowed:
        _bad(field, "Expected one of: " + ", ".join(allowed) + ".")
    return text


def parse_date(value, field):
    """Strict calendar date, literal YYYY-MM-DD only."""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        _bad(field, "Expected a date as YYYY-MM-DD.")
    try:
        return date.fromisoformat(value)
    except ValueError:
        _bad(field, "Not a real calendar date.")


def parse_timestamp(value, field):
    """RFC 3339 timestamp with an explicit offset (or Z)."""
    if not isinstance(value, str) or not _TIMESTAMP_RE.match(value):
        _bad(field, "Expected an RFC 3339 timestamp with an offset.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        _bad(field, "Not a real timestamp.")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _bad(field, "Timestamp needs an explicit offset.")
    return parsed


@dataclass(frozen=True)
class DayEnergy:
    """One local-calendar day of AC PV energy, already normalised to kWh."""

    date: str
    energy_kwh: float


@dataclass(frozen=True)
class NormalizedRows:
    """Validated daily rows plus the flags the ledger must display."""

    mode: str
    rows: tuple[DayEnergy, ...]
    sanity_flagged: tuple[str, ...]
    gaps: tuple[str, ...]


def _cap_energy(energy_kwh, field, ac_kw, dc_kwp, sanity):
    if energy_kwh < 0.0:
        _bad(field, "Energy must be zero or more.", "PHYSICAL_BOUND")
    if energy_kwh > PHYSICAL_AC_CAP_HOURS * ac_kw:
        _bad(field, "Daily energy above 24 x AC kW is impossible.", "PHYSICAL_BOUND")
    if energy_kwh > SANITY_DC_HOURS * dc_kwp:
        sanity.append(field)


def normalize_energy_rows(pairs, *, ac_kw, dc_kwp, mode="interval", max_rows=CSV_MAX_ROWS):
    """Validate ordered (date, value) pairs and convert them to daily kWh.

    ``mode="interval"`` reads each value as that day's kWh. ``mode="cumulative"``
    reads an end-of-day meter: the first row is a baseline only, later values must
    be non-decreasing, and consecutive differences become daily kWh. Date gaps are
    reported in ``gaps``, never interpolated.
    """
    if mode not in ("interval", "cumulative"):
        raise ValueError(f"unknown row mode: {mode!r}")
    if not 0 < len(pairs) <= max_rows:
        _bad("source.rows", f"Expected 1 to {max_rows} rows.", "INVALID_SCHEMA")
    dates, values = [], []
    for index, (raw_date, raw_value) in enumerate(pairs):
        row_date = parse_date(raw_date, f"source.rows[{index}].date")
        if dates and row_date <= dates[-1]:
            _bad(f"source.rows[{index}].date", "Dates must strictly increase.", "DATE_OR_ORDER")
        dates.append(row_date)
        values.append(_num(raw_value, f"source.rows[{index}].value", minimum=0.0))

    rows, sanity, gaps = [], [], []
    for index, (row_date, row_value) in enumerate(zip(dates, values)):
        if mode == "cumulative":
            if index == 0:
                continue  # baseline reading only: no energy belongs to it
            if row_value < values[index - 1]:
                _bad(f"source.rows[{index}].value", "Meter reading went backwards.",
                     "COUNTER_RESET")
            row_value -= values[index - 1]
        _cap_energy(row_value, f"source.rows[{index}].value", ac_kw, dc_kwp, sanity)
        rows.append(DayEnergy(row_date.isoformat(), row_value))
    for index in range(1, len(dates)):
        if (dates[index] - dates[index - 1]).days > 1:
            first = dates[index - 1] + timedelta(days=1)
            last = dates[index] - timedelta(days=1)
            gaps.append(first.isoformat() if first == last
                        else f"{first.isoformat()}..{last.isoformat()}")
    if not rows:
        _bad("source.rows", "Cumulative input needs a day after the baseline.",
             "INVALID_SCHEMA")
    return NormalizedRows(mode, tuple(rows), tuple(sanity), tuple(gaps))


def _is_decimal_comma_row(cells) -> bool:
    """True when a three-cell row is really ``date,whole,fraction`` (``12,5``)."""
    if len(cells) != 3:
        return False
    return (bool(_DATE_RE.match(cells[0])) and cells[1].isdigit()
            and cells[2].isdigit())


def parse_csv(data, *, ac_kw, dc_kwp, max_rows=CSV_MAX_ROWS):
    """Pure CSV adapter: UTF-8 (BOM tolerated), CRLF tolerated, commas only.

    Header is ``date,energy_kwh`` or ``date,cumulative_kwh``. Values must be
    unsigned plain base-10 decimals with at most 3 fractional digits; decimal
    commas, reversed or duplicate dates and meter resets are refused.
    """
    text = data
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8-sig")
        except UnicodeDecodeError:
            _bad("source.csv", "CSV must be UTF-8.", "INVALID_SCHEMA")
    if not isinstance(text, str):
        raise TypeError("parse_csv expects str or bytes")
    lines = [line.strip() for line in text.replace("\ufeff", "").splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        _bad("source.csv", "CSV is empty.", "INVALID_SCHEMA")
    header = [cell.strip().strip('"').lower() for cell in lines[0].split(",")]
    if len(header) != 2 or header[0] != "date" or header[1] not in (
            "energy_kwh", "cumulative_kwh"):
        _bad("source.csv", "Header must be date,energy_kwh or date,cumulative_kwh.",
             "INVALID_SCHEMA")
    mode = "interval" if header[1] == "energy_kwh" else "cumulative"
    pairs = []
    for offset, line in enumerate(lines[1:], start=1):
        cells = [cell.strip().strip('"') for cell in line.split(",")]
        if len(cells) != 2:
            # The split has already consumed every comma, so a decimal comma can only
            # be recognised from the shape it leaves behind: date, 12, 5.
            if _is_decimal_comma_row(cells):
                _bad(f"source.csv row {offset}",
                     "Decimal commas are not accepted; write 12.5, not 12,5.",
                     "INVALID_SCHEMA")
            _bad(f"source.csv row {offset}", "Expected exactly two columns.",
                 "INVALID_SCHEMA")
        if not _DECIMAL_RE.match(cells[1]):
            _bad(f"source.csv row {offset}", "Expected a plain decimal number of kWh.",
                 "INVALID_SCHEMA")
        pairs.append((cells[0], float(cells[1])))
    return normalize_energy_rows(pairs, ac_kw=ac_kw, dc_kwp=dc_kwp, mode=mode,
                                 max_rows=max_rows)


def check_rows_not_future(rows, today, field="source.rows"):
    """Refuse today's incomplete day and any future date; the caller supplies the clock."""
    for index, row in enumerate(rows):
        if date.fromisoformat(row.date) >= today:
            _bad(f"{field}[{index}].date", "Only complete past days are accepted.",
                 "DATE_OR_ORDER")
    return rows


@dataclass(frozen=True)
class RunSource:
    """One input variant. ``rows`` is ``(date, energy_kwh)`` pairs until validated.

    ``site`` is set only for ``kind="live"``, where the caller's own geometry is the
    whole input and there are no rows to bound it against.
    """

    kind: str
    preset_id: str | None
    import_id: str | None
    rows: tuple
    site: dict | None = None


@dataclass(frozen=True)
class RunRequest:
    """A validated POST /v1/runs body. Sub-blocks are validated dicts or None."""

    source: RunSource
    site: dict | None
    battery: dict | None
    load: dict | None
    soil: dict | None
    tariff_inr_kwh: float | None
    wash_cost_inr: float | None
    save_evidence: bool


@dataclass(frozen=True)
class ImportRequest:
    """A validated POST /v1/imports body: decoded bytes, never a data URL."""

    mime: str
    data: bytes
    site_ratings_dc_kwp: float
    site_ratings_ac_kw: float


def _validate_site(body):
    """Site block: lat/lon/alt_m, tilt_deg, az_north_deg, dc_kwp, ac_kw, mount,
    gamma_c, inverter_eff."""
    _keys(_mapping(body, "site"), "site", _SITE_KEYS)
    return {
        "lat": _num(body["lat"], "site.lat", -90.0, 90.0),
        "lon": _num(body["lon"], "site.lon", -180.0, 180.0),
        "alt_m": _num(body["alt_m"], "site.alt_m", -500.0, 9000.0, nullable=True),
        "tilt_deg": _num(body["tilt_deg"], "site.tilt_deg", 0.0, 90.0),
        "az_north_deg": _num(body["az_north_deg"], "site.az_north_deg", 0.0, 360.0,
                             upper_open=True),
        "dc_kwp": _num(body["dc_kwp"], "site.dc_kwp", 0.0, MAX_KWP, lower_open=True),
        "ac_kw": _num(body["ac_kw"], "site.ac_kw", 0.0, MAX_KWP, lower_open=True),
        "mount": _choice(body["mount"], "site.mount", MOUNT_VALUES),
        "gamma_c": _num(body["gamma_c"], "site.gamma_c"),
        "inverter_eff": _num(body["inverter_eff"], "site.inverter_eff", 0.0, 1.0,
                            lower_open=True),
    }


def _validate_battery(body):
    """Battery block or None; floor_pct must not exceed warn_pct."""
    if body is None:
        return None
    _keys(_mapping(body, "battery"), "battery", _BATTERY_KEYS)
    battery = {
        "capacity_kwh": _num(body["capacity_kwh"], "battery.capacity_kwh", 0.0,
                           lower_open=True),
        "soc_pct": _num(body["soc_pct"], "battery.soc_pct", 0.0, 100.0),
        "floor_pct": _num(body["floor_pct"], "battery.floor_pct", 0.0, 100.0),
        "warn_pct": _num(body["warn_pct"], "battery.warn_pct", 0.0, 100.0),
        "charge_kw": _num(body["charge_kw"], "battery.charge_kw", 0.0, lower_open=True),
        "discharge_kw": _num(body["discharge_kw"], "battery.discharge_kw", 0.0,
                              lower_open=True),
        "eta_charge": _num(body["eta_charge"], "battery.eta_charge", 0.0, 1.0,
                          lower_open=True),
        "eta_discharge": _num(body["eta_discharge"], "battery.eta_discharge", 0.0, 1.0,
                             lower_open=True),
        "grid_charge_allowed": _bool(body["grid_charge_allowed"],
                                     "battery.grid_charge_allowed"),
    }
    if battery["floor_pct"] > battery["warn_pct"]:
        _bad("battery.floor_pct", "Lower operating limit must not exceed the warning reserve.")
    return battery


def _validate_load(body):
    """Load block or None: exactly 24 base hours, optional one flex window."""
    if body is None:
        return None
    _keys(_mapping(body, "load"), "load", ("base_hour_kwh", "flex"), ("flex",))
    hourly = body["base_hour_kwh"]
    if not isinstance(hourly, list) or len(hourly) != 24:
        _bad("load.base_hour_kwh", "Expected exactly 24 hourly values.")
    load = {
        "base_hour_kwh": tuple(
            _num(value, f"load.base_hour_kwh[{i}]", 0.0) for i, value in enumerate(hourly)),
        "flex": None,
    }
    flex_body = body.get("flex")
    if flex_body is None:
        return load
    _keys(_mapping(flex_body, "load.flex"), "load.flex", _FLEX_KEYS)
    flex = {
        "kw": _num(flex_body["kw"], "load.flex.kw", 0.0, lower_open=True),
        "duration_h": _int(flex_body["duration_h"], "load.flex.duration_h", 1, 24),
        "earliest_start_hour": _int(flex_body["earliest_start_hour"],
                                    "load.flex.earliest_start_hour", 0, 23),
        "end_by_hour": _int(flex_body["end_by_hour"], "load.flex.end_by_hour", 1, 24),
        "baseline_start_hour": _int(flex_body["baseline_start_hour"],
                                    "load.flex.baseline_start_hour", 0, 23),
    }
    if flex["earliest_start_hour"] + flex["duration_h"] > flex["end_by_hour"]:
        _bad("load.flex.end_by_hour", "The appliance window must fit one local day.")
    if flex["baseline_start_hour"] + flex["duration_h"] > 24:
        _bad("load.flex.baseline_start_hour", "The baseline window must fit one local day.")
    load["flex"] = flex
    return load


def _validate_soil(body):
    """Soiling block or None. mode=unknown has no clean date by definition."""
    if body is None:
        return None
    _keys(_mapping(body, "soil"), "soil", _SOIL_KEYS)
    known_clean_at = body["known_clean_at"]
    soil = {
        "mode": _choice(body["mode"], "soil.mode", SOIL_MODES),
        "known_clean_at": None if known_clean_at is None
        else parse_timestamp(known_clean_at, "soil.known_clean_at"),
        "rate_per_day": _num(body["rate_per_day"], "soil.rate_per_day", 0.0),
        "cap": _num(body["cap"], "soil.cap", 0.0, 1.0),
        "rain_mm": _num(body["rain_mm"], "soil.rain_mm", 0.0),
        "rain_probability_pct": _num(body["rain_probability_pct"],
                                     "soil.rain_probability_pct", 0.0, 100.0, nullable=True),
    }
    if soil["mode"] == "unknown" and soil["known_clean_at"] is not None:
        _bad("soil.known_clean_at", "An unknown soiling mode has no clean date.")
    return soil


def _validate_source(body):
    """Shape and type checks only; energy bounds need the site ratings."""
    source = _mapping(body, "source")
    kind = _choice(source.get("kind"), "source.kind", SOURCE_KINDS)
    if kind == "preset":
        _keys(source, "source", ("kind", "preset_id"))
        preset_id = _choice(source["preset_id"], "source.preset_id", PRESET_IDS)
        return RunSource(kind, preset_id, None, ())
    if kind == "live":
        # A live run carries its own site block: the geometry is the input, the clock
        # is now, and there are no measured rows to attach to it.
        _keys(source, "source", ("kind", "site"))
        return RunSource(kind, None, None, (), _validate_site(source["site"]))
    if kind == "csv":
        _keys(source, "source", ("kind", "rows"))
        import_id = None
    else:
        _keys(source, "source", ("kind", "import_id", "rows"))
        import_id = _str(source["import_id"], "source.import_id", 132)
        if not _IMPORT_ID_RE.match(import_id):
            _bad("source.import_id", "Expected an opaque imp_ identifier.")
    if not isinstance(source["rows"], list):
        _bad("source.rows", "Expected a list of daily rows.")
    pairs = []
    for index, row in enumerate(source["rows"]):
        _keys(_mapping(row, f"source.rows[{index}]"), f"source.rows[{index}]",
              ("date", "energy_kwh"))
        pairs.append((row["date"], row["energy_kwh"]))
    return RunSource(kind, None, import_id, tuple(pairs))


def validate_run_request(body):
    """Validate POST /v1/runs for preset, csv, reviewed_import and live variants."""
    _mapping(body, "body")
    if _int(body.get("v"), "v") != CONTRACT_VERSION:
        _bad("v", "Only contract version 1 is accepted.")
    save_evidence = _bool(body.get("save_evidence"), "save_evidence")
    tariff = _num(body.get("tariff_inr_kwh"), "tariff_inr_kwh", 0.0, nullable=True)
    source = _validate_source(body.get("source"))
    if source.kind == "preset":
        # Everything except v, source, save_evidence and tariff comes from the preset.
        _keys(body, "body", _PRESET_BODY_KEYS)
        return RunRequest(source, None, None, None, None, tariff, None, save_evidence)
    if source.kind == "live":
        # The site block travels inside the source, so the same four body keys apply.
        # No battery, load or soil is accepted: a live run has no measured history to
        # calibrate them against, and the panels that need one say so.
        _keys(body, "body", _PRESET_BODY_KEYS)
        return RunRequest(source, source.site, None, None, None, tariff, None,
                          save_evidence)
    _keys(body, "body", _RUN_BODY_KEYS)
    site = _validate_site(body["site"])
    rows = normalize_energy_rows(source.rows, ac_kw=site["ac_kw"], dc_kwp=site["dc_kwp"],
                                 mode="interval", max_rows=CSV_MAX_ROWS)
    return RunRequest(
        RunSource(source.kind, None, source.import_id, rows.rows),
        site,
        _validate_battery(body["battery"]),
        _validate_load(body["load"]),
        _validate_soil(body["soil"]),
        tariff,
        _num(body["wash_cost_inr"], "wash_cost_inr", 0.0, nullable=True),
        save_evidence,
    )


def validate_import_request(body):
    """Validate POST /v1/imports: PNG/JPEG only, 1 MiB decoded, explicit consent."""
    _mapping(body, "body")
    _keys(body, "body", ("v", "mime", "data_b64", "consent", "site_ratings"))
    if _int(body["v"], "v") != CONTRACT_VERSION:
        _bad("v", "Only contract version 1 is accepted.")
    mime = _choice(body["mime"], "mime", IMPORT_MIMES)
    encoded = _str(body["data_b64"], "data_b64", 4 * IMPORT_MAX_BYTES)
    if not _bool(body["consent"], "consent"):
        _bad("consent", "Upload consent is required.")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        _bad("data_b64", "Expected base64 image data.")
    if len(data) > IMPORT_MAX_BYTES:
        raise ContractError("TOO_LARGE", "data_b64", "Image must decode to 1 MiB or less.")
    ratings = _keys(_mapping(body["site_ratings"], "site_ratings"), "site_ratings",
                    ("dc_kwp", "ac_kw"))
    return ImportRequest(
        mime=mime,
        data=data,
        site_ratings_dc_kwp=_num(ratings["dc_kwp"], "site_ratings.dc_kwp", 0.0, MAX_KWP),
        site_ratings_ac_kw=_num(ratings["ac_kw"], "site_ratings.ac_kw", 0.0, MAX_KWP),
    )

