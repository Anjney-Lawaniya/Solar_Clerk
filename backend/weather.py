# Solar_Clerk/backend/weather.py
# python -m pytest tests/test_planner.py -q
"""Solar Clerk weather adapter: Open-Meteo live/archive client, replay loader and
strict hourly right-edge alignment in Asia/Kolkata.

Spec: ROADMAP.md section 3 ("Time, units and input meaning") and section 5
("Normalized weather <-> pure physics"). Standard library only: urllib.request for
transport, no third-party packages, no engine dependency. The physics modules never
import this module; api.py passes the normalized object down to attribution.py and
planner.py.

The one convention everything else depends on: Open-Meteo returns hourly values
tagged at the END of the hour they describe. A reading tagged ``t`` is attached to
the interval ``[t-1h, t)``, so the 00:00 reading belongs to the previous local day.
Timestamps come back naive in the requested local timezone, so +05:30 is attached
explicitly when the RFC 3339 right edge is emitted.

Public surface:
    IST, WeatherError, WeatherHour, NormalizedWeather, ReplaySnapshot
    to_open_meteo_azimuth, azimuth_from_open_meteo, parse_local_time, format_rfc3339
    interval_start, local_day_of, select_whole_intervals, hours_for_local_day,
    complete_local_days, is_complete_day
    normalize_open_meteo, join_air_quality, forecast_from_hours
    fetch_json, fetch_forecast, fetch_archive, fetch_air_quality, clear_cache
    load_replay, load_manifest
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from backend.contract import CONTRACT_VERSION

WEATHER_REV = "open-meteo-hourly-right-edge:v1"
IST = timezone(timedelta(hours=5, minutes=30))
HOUR = timedelta(hours=1)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"

DEFAULT_TIMEOUT_S = 8.0
MAX_ATTEMPTS = 2  # the first attempt plus exactly one safe retry
RETRY_BACKOFF_S = 0.75
CACHE_TTL_S = 900.0
FORECAST_DAYS = 5

# Requested variables. ``rain`` is requested on its own because ``precipitation``
# also counts snow and showers; the wash decision must not read those as rain.
FORECAST_HOURLY = (
    "global_tilted_irradiance",
    "temperature_2m",
    "wind_speed_10m",
    "rain",
    "precipitation_probability",
    "weather_code",
    "visibility",
)
ARCHIVE_HOURLY = (
    "global_tilted_irradiance",
    "temperature_2m",
    "wind_speed_10m",
    "rain",
    "weather_code",
)
AIR_QUALITY_HOURLY = ("pm10", "pm2_5")

# An hour is only usable when every one of these is a finite number. A missing
# daytime value is a gap to report, never a zero reading to fill in.
ENERGY_CRITICAL_FIELDS = ("gti_w_m2", "temp_c", "wind_m_s")

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

_CACHE: dict = {}
_CACHE_CLOCK = time.monotonic


class WeatherError(Exception):
    """An operational weather failure, carrying a contract error code.

    ``code`` is one of contract.ERROR_CODES so api.py can map it without a
    translation table. Provider text never reaches this message.
    """

    def __init__(self, code, message, field="weather"):
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field

    def to_envelope(self):
        return {
            "v": CONTRACT_VERSION,
            "error": {"code": self.code, "field": self.field, "message": self.message},
        }


def _finite(value):
    """Provider numbers arrive as float, int or null; anything else is a gap."""
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _optional_float(value):
    number = _finite(value)
    return number


def _optional_int(value):
    number = _finite(value)
    return None if number is None else int(round(number))


# --------------------------------------------------------------------------- #
# Angle and time helpers
# --------------------------------------------------------------------------- #


def to_open_meteo_azimuth(az_north_deg: float) -> float:
    """UI azimuth (deg clockwise from north) -> Open-Meteo signed azimuth.

    Open-Meteo counts from south, so ``az_om = az_north_deg - 180`` and the result
    is normalised into [-180, 180). South 180 becomes 0, east 90 becomes -90.
    """
    if not math.isfinite(az_north_deg):
        raise ValueError("az_north_deg must be finite")
    if not 0.0 <= az_north_deg < 360.0:
        raise ValueError("az_north_deg must be in [0, 360)")
    value = (az_north_deg - 180.0) % 360.0
    return value - 360.0 if value >= 180.0 else value


def azimuth_from_open_meteo(az_om_deg: float) -> float:
    """Inverse of :func:`to_open_meteo_azimuth`, back to degrees from north."""
    if not math.isfinite(az_om_deg):
        raise ValueError("az_om_deg must be finite")
    return (az_om_deg + 180.0) % 360.0


def parse_local_time(text, tz=IST) -> datetime:
    """Parse an Open-Meteo naive local timestamp and attach the site offset.

    The provider returns ``2024-01-14T13:00`` with no offset. Attaching +05:30 here
    (rather than letting the platform guess) is what keeps the right edge exact.
    """
    if not isinstance(text, str):
        raise WeatherError("BAD_REQUEST", "Weather timestamps must be strings.", "weather.time")
    cleaned = text.strip()
    if cleaned.endswith("Z") or cleaned.endswith("z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        raise WeatherError(
            "BAD_REQUEST", "Unparseable weather timestamp.", "weather.time"
        ) from None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


def format_rfc3339(when: datetime, tz=IST) -> str:
    """RFC 3339 with an explicit offset; +05:30, never a bare local time."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=tz)
    local = when.astimezone(tz)
    if local.microsecond:
        return local.isoformat(timespec="milliseconds")
    return local.isoformat(timespec="seconds")


def interval_start(end: datetime) -> datetime:
    """Left edge of a one-hour interval given its right edge."""
    return end - HOUR


def local_day_of(end: datetime, tz=IST) -> date:
    """Local day the interval belongs to: the day of its START, not its right edge.

    The midnight reading closes the previous day, so ``local_day_of(00:00)`` is
    yesterday. This single rule is what the daily integration depends on.
    """
    return (end.astimezone(tz) - HOUR).date()


# --------------------------------------------------------------------------- #
# Frozen shapes
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class WeatherHour:
    """One normalized hourly interval; ``end`` is the exclusive right edge."""

    end: datetime
    gti_w_m2: float
    temp_c: float
    wind_m_s: float
    rain_mm: float | None = None
    rain_pct: float | None = None
    visible_m: float | None = None
    wmo_code: int | None = None
    pm10_ug_m3: float | None = None
    pm25_ug_m3: float | None = None
    temp_approx: bool = False
    wind_approx: bool = False
    visible_approx: bool = False

    def __post_init__(self) -> None:
        if self.end.tzinfo is None:
            raise ValueError("WeatherHour.end must be timezone-aware")
        for name in ENERGY_CRITICAL_FIELDS:
            if _finite(getattr(self, name)) is None:
                raise ValueError(f"{name} must be finite; omit the hour instead")

    @property
    def start(self) -> datetime:
        return self.end - HOUR

    @property
    def day(self) -> date:
        return local_day_of(self.end)

    @property
    def approximated(self) -> tuple:
        """Which averaged fields fell back to a single available endpoint."""
        names = []
        if self.temp_approx:
            names.append("temp_c")
        if self.wind_approx:
            names.append("wind_m_s")
        if self.visible_approx:
            names.append("visible_m")
        return tuple(names)

    def to_wire(self) -> dict:
        """The section 5 hour object; nullable fields stay null when absent."""
        return {
            "end": format_rfc3339(self.end),
            "gti_w_m2": self.gti_w_m2,
            "temp_c": self.temp_c,
            "wind_m_s": self.wind_m_s,
            "rain_mm": self.rain_mm,
            "rain_pct": self.rain_pct,
            "visible_m": self.visible_m,
            "wmo_code": self.wmo_code,
            "pm10_ug_m3": self.pm10_ug_m3,
            "pm25_ug_m3": self.pm25_ug_m3,
        }


@dataclass(frozen=True)
class NormalizedWeather:
    """Section 5 normalized weather object: v, forecast_from, hours, residuals."""

    hours: tuple
    healthy_ref_residual: tuple = ()
    dropped_hours: tuple = ()
    endpoint_fallbacks: int = 0
    revision: str = WEATHER_REV

    def __post_init__(self) -> None:
        previous = None
        for hour in self.hours:
            if previous is not None and hour.end <= previous:
                raise ValueError("hour right edges must be strictly increasing")
            previous = hour.end
        for value in self.healthy_ref_residual:
            if _finite(value) is None:
                raise ValueError("healthy_ref_residual values must be finite")

    @property
    def forecast_from(self) -> datetime | None:
        """First interval's START (section 5), not its right end."""
        return interval_start(self.hours[0].end) if self.hours else None

    @property
    def empty(self) -> bool:
        return not self.hours

    def to_wire(self) -> dict:
        return {
            "v": CONTRACT_VERSION,
            "forecast_from": (
                format_rfc3339(self.forecast_from) if self.hours else None
            ),
            "hours": [hour.to_wire() for hour in self.hours],
            "healthy_ref_residual": list(self.healthy_ref_residual),
        }

    def with_residual(self, values) -> "NormalizedWeather":
        return replace(self, healthy_ref_residual=tuple(float(v) for v in values))


@dataclass(frozen=True)
class ReplaySnapshot:
    """A pinned fixture read from ``data/``; labelled replay, never live."""

    name: str
    weather: NormalizedWeather
    clock: datetime | None = None
    fetched_at: datetime | None = None
    provenance: str = "modeled_weather"
    source_hashes: tuple = ()
    notes: tuple = ()

    @property
    def label(self) -> str:
        return "replay"


# --------------------------------------------------------------------------- #
# Alignment
# --------------------------------------------------------------------------- #


def _average_endpoints(left, right):
    """Average two adjacent instantaneous samples.

    Returns ``(value, approximated)``. Both present: exact average of the two
    endpoints bracketing the interval. One present: that endpoint, flagged. Neither:
    ``(None, False)`` so the caller treats the hour as a gap.
    """
    left_value, right_value = _finite(left), _finite(right)
    if left_value is not None and right_value is not None:
        return ((left_value + right_value) / 2.0, False)
    if right_value is not None:
        return (right_value, True)
    if left_value is not None:
        return (left_value, True)
    return (None, False)


def normalize_open_meteo(
    payload,
    *,
    air_quality=None,
    tz=IST,
    keep_gaps: bool = False,
) -> NormalizedWeather:
    """Adapt a raw Open-Meteo payload into the frozen normalized object.

    Each hourly row tagged ``t`` becomes the interval ``[t-1h, t)``. GTI, rain,
    rain probability and WMO code are read at the right edge (they describe the hour
    that just ended). Temperature, wind and visibility are averaged across the two
    adjacent instantaneous samples, with a flagged endpoint fallback.

    Hours missing any energy-critical field are dropped and recorded in
    ``dropped_hours``; ``keep_gaps`` is only for diagnostics and never zero-fills.
    """
    if not isinstance(payload, dict):
        raise WeatherError("UNAVAILABLE", "Weather payload was not an object.")
    hourly = payload.get("hourly")
    if not isinstance(hourly, dict):
        raise WeatherError("UNAVAILABLE", "Weather payload has no hourly block.")
    times = hourly.get("time")
    if not isinstance(times, list) or not times:
        raise WeatherError("UNAVAILABLE", "Weather payload has no hourly times.")

    rows = []
    seen = set()
    for index, raw_time in enumerate(times):
        when = parse_local_time(raw_time, tz)
        if when in seen:
            raise WeatherError("INVALID_SCHEMA", "Duplicate weather timestamp.",
                               "weather.hours")
        seen.add(when)
        rows.append((when, index))
    rows.sort(key=lambda item: item[0])

    columns = {}
    for name in (
        "global_tilted_irradiance",
        "temperature_2m",
        "wind_speed_10m",
        "rain",
        "precipitation_probability",
        "weather_code",
        "visibility",
        "shortwave_radiation",
    ):
        column = hourly.get(name)
        if column is not None and not isinstance(column, list):
            # The provider always returns parallel arrays; a scalar means the payload
            # is malformed, which must not look like a day of missing weather.
            raise WeatherError(
                "INVALID_SCHEMA", "Hourly weather columns must be arrays.",
                f"weather.{name}",
            )
        columns[name] = column if isinstance(column, list) else []

    pm_columns = {}
    if isinstance(air_quality, dict):
        air_hourly = air_quality.get("hourly")
        if isinstance(air_hourly, dict):
            for name in AIR_QUALITY_HOURLY:
                column = air_hourly.get(name)
                if column is not None and not isinstance(column, list):
                    raise WeatherError(
                        "INVALID_SCHEMA", "Air-quality columns must be arrays.",
                        f"air_quality.{name}",
                    )
                pm_columns[name] = column if isinstance(column, list) else []
            pm_times = air_hourly.get("time")
            pm_times = pm_times if isinstance(pm_times, list) else []
            pm_index = {
                parse_local_time(value, tz): position
                for position, value in enumerate(pm_times)
            }
        else:
            pm_index = {}
    else:
        pm_index = {}

    def _at(name, position):
        column = columns.get(name) or ()
        return column[position] if 0 <= position < len(column) else None

    def _pm(name, when):
        column = pm_columns.get(name)
        if not column:
            return None
        position = pm_index.get(when)
        if position is None:
            return None
        return _finite(column[position]) if position < len(column) else None

    by_time = {when: position for when, position in rows}
    hours, dropped = [], []
    fallbacks = 0
    for when, position in rows:
        if when == rows[0][0]:
            continue  # the first row has no preceding hour to close an interval
        previous_position = by_time.get(when - HOUR)
        if previous_position is None:
            dropped.append(format_rfc3339(when, tz))
            continue
        gti = _finite(_at("global_tilted_irradiance", position))
        temp, temp_approx = _average_endpoints(
            _at("temperature_2m", previous_position), _at("temperature_2m", position)
        )
        wind, wind_approx = _average_endpoints(
            _at("wind_speed_10m", previous_position), _at("wind_speed_10m", position)
        )
        visible, visible_approx = _average_endpoints(
            _at("visibility", previous_position), _at("visibility", position)
        )
        if gti is None or temp is None or wind is None:
            dropped.append(format_rfc3339(when, tz))
            continue
        fallbacks += int(temp_approx) + int(wind_approx) + int(visible_approx)
        hours.append(
            WeatherHour(
                end=when,
                gti_w_m2=max(0.0, gti),
                temp_c=temp,
                wind_m_s=max(0.0, wind),
                rain_mm=_optional_float(_at("rain", position)),
                rain_pct=_optional_float(_at("precipitation_probability", position)),
                visible_m=None if visible is None else max(0.0, visible),
                wmo_code=_optional_int(_at("weather_code", position)),
                pm10_ug_m3=_pm("pm10", when),
                pm25_ug_m3=_pm("pm2_5", when),
                temp_approx=temp_approx,
                wind_approx=wind_approx,
                visible_approx=visible_approx,
            )
        )
    if not hours and not keep_gaps:
        raise WeatherError("UNAVAILABLE", "No usable weather hours in payload.")
    return NormalizedWeather(
        hours=tuple(hours),
        dropped_hours=tuple(dropped),
        endpoint_fallbacks=fallbacks,
    )


def join_air_quality(weather: NormalizedWeather, air_quality) -> NormalizedWeather:
    """Attach PM10/PM2.5 by exact right-edge timestamp; a miss stays null."""
    if not isinstance(air_quality, dict):
        raise WeatherError("UNAVAILABLE", "Air-quality payload was not an object.")
    hourly = air_quality.get("hourly")
    if not isinstance(hourly, dict):
        raise WeatherError("UNAVAILABLE", "Air-quality payload has no hourly block.")
    times = hourly.get("time")
    times = times if isinstance(times, list) else []
    position = {parse_local_time(value): index for index, value in enumerate(times)}
    pm10 = hourly.get("pm10") if isinstance(hourly.get("pm10"), list) else []
    pm25 = hourly.get("pm2_5") if isinstance(hourly.get("pm2_5"), list) else []

    def _lookup(column, when):
        index = position.get(when)
        if index is None or index >= len(column):
            return None
        return _finite(column[index])

    joined = []
    for hour in weather.hours:
        joined.append(
            replace(
                hour,
                pm10_ug_m3=_lookup(pm10, hour.end),
                pm25_ug_m3=_lookup(pm25, hour.end),
            )
        )
    return replace(weather, hours=tuple(joined))


def forecast_from_hours(hours, healthy_ref_residual=()) -> NormalizedWeather:
    """Wrap an already-aligned hour sequence into the normalized object."""
    return NormalizedWeather(
        hours=tuple(hours),
        healthy_ref_residual=tuple(float(value) for value in healthy_ref_residual),
    )


# --------------------------------------------------------------------------- #
# Windows, days and completeness
# --------------------------------------------------------------------------- #


def select_whole_intervals(hours, clock: datetime, count: int = 72, tz=IST) -> tuple:
    """``count`` whole intervals starting at the next local hour boundary.

    At 23:45 the first usable interval starts at 00:00 and ends at 01:00; the
    partial hour that is already running is excluded and never zero-filled. When the
    clock sits exactly on a boundary that boundary is the first interval's start.
    """
    if count <= 0:
        raise ValueError("count must be positive")
    local = clock.astimezone(tz) if clock.tzinfo else clock.replace(tzinfo=tz)
    floored = local.replace(minute=0, second=0, microsecond=0)
    if local == floored:
        # Exactly on a boundary: that boundary is the first interval's start.
        first_end = local + HOUR
    else:
        # Mid-hour: the running hour is partial, so the first whole interval starts
        # at the next boundary and ends one hour later.
        first_end = floored + 2 * HOUR
    wanted = [first_end + HOUR * index for index in range(count)]
    index = {hour.end: hour for hour in hours}
    return tuple(index[when] for when in wanted if when in index)


def hours_for_local_day(hours, day: date, tz=IST) -> tuple:
    """Every hour whose interval belongs to ``day``; midnight belongs to yesterday."""
    return tuple(hour for hour in hours if local_day_of(hour.end, tz) == day)


def complete_local_days(hours, tz=IST) -> dict:
    """Local day -> number of present hours, for days with at least one hour."""
    counts: dict = {}
    for hour in hours:
        key = local_day_of(hour.end, tz)
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def is_complete_day(hours, day: date, tz=IST) -> bool:
    """True when all 24 right edges for the local day are present and contiguous."""
    day_hours = hours_for_local_day(hours, day, tz)
    if len(day_hours) != 24:
        return False
    midnight = datetime(day.year, day.month, day.day, tzinfo=tz)
    expected = midnight + HOUR
    for hour in day_hours:
        if hour.end != expected:
            return False
        expected = expected + HOUR
    return True


# --------------------------------------------------------------------------- #
# Transport: bounded timeout, one safe retry, short TTL cache
# --------------------------------------------------------------------------- #


def clear_cache() -> None:
    """Drop the in-memory TTL cache (tests and manual refreshes)."""
    _CACHE.clear()


def _cache_get(url: str, now: float):
    entry = _CACHE.get(url)
    if not entry:
        return None
    expires_at, payload = entry
    if now >= expires_at:
        _CACHE.pop(url, None)
        return None
    return payload


def _cache_put(url: str, payload, now: float, ttl_s: float) -> None:
    _CACHE[url] = (now + max(0.0, ttl_s), payload)


def fetch_json(
    url: str,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    attempts: int = MAX_ATTEMPTS,
    ttl_s: float = CACHE_TTL_S,
    opener=None,
    clock=None,
):
    """GET a JSON document with a bounded timeout, one safe retry and a TTL cache.

    Only transport failures and 5xx responses are retried; a 4xx is a request
    defect and is reported at once. The cache is keyed by the full URL so a repeated
    run inside the TTL does not spend another provider call.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    now = (clock or _CACHE_CLOCK)()
    cached = _cache_get(url, now)
    if cached is not None:
        return cached
    open_url = opener or urllib.request.urlopen
    last_error = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(RETRY_BACKOFF_S)
        request = urllib.request.Request(
            url, headers={"Accept": "application/json", "User-Agent": "solar-clerk/1"}
        )
        try:
            with open_url(request, timeout=timeout_s) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            if 400 <= error.code < 500:
                raise WeatherError(
                    "UNAVAILABLE", "Weather provider refused the request."
                ) from None
            last_error = error
            continue
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = error
            continue
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise WeatherError(
                "UNAVAILABLE", "Weather provider returned non-JSON content."
            ) from None
        if not isinstance(payload, dict):
            raise WeatherError("UNAVAILABLE", "Weather provider returned no object.")
        if payload.get("error"):
            raise WeatherError(
                "UNAVAILABLE", "Weather provider reported a request error."
            )
        _cache_put(url, payload, now, ttl_s)
        return payload
    if isinstance(last_error, TimeoutError) or (
        last_error is not None and "timed out" in str(last_error)
    ):
        raise WeatherError("TIMEOUT", "Weather provider timed out.")
    raise WeatherError("UNAVAILABLE", "Weather provider is unavailable.")


def build_request_url(base: str, site, hourly, *, start_date=None, end_date=None, days=None,
               air_quality=False) -> str:
    """Provider query for one geometry; the site's own azimuth is converted here."""
    tilt = float(getattr(site, "tilt_deg"))
    azimuth = float(getattr(site, "az_north_deg"))
    params = {
        "latitude": f"{float(site.lat_deg):.4f}",
        "longitude": f"{float(site.lon_deg):.4f}",
        "hourly": ",".join(hourly),
        "timezone": "Asia/Kolkata",
    }
    if not air_quality:
        params["wind_speed_unit"] = "ms"
        params["tilt"] = f"{tilt:g}"
        params["azimuth"] = f"{to_open_meteo_azimuth(azimuth):g}"
    if days is not None:
        params["forecast_days"] = str(int(days))
    if start_date is not None:
        params["start_date"] = start_date.isoformat()
    if end_date is not None:
        params["end_date"] = end_date.isoformat()
    return base + "?" + urllib.parse.urlencode(params)


def fetch_forecast(site, *, days: int = FORECAST_DAYS, timeout_s=DEFAULT_TIMEOUT_S,
                   opener=None, clock=None, ttl_s=CACHE_TTL_S) -> NormalizedWeather:
    """Live forecast for the site geometry, normalized to right-edge intervals."""
    url = build_request_url(FORECAST_URL, site, FORECAST_HOURLY, days=days)
    payload = fetch_json(url, timeout_s=timeout_s, opener=opener, clock=clock, ttl_s=ttl_s)
    return normalize_open_meteo(payload)


def fetch_archive(site, start_date: date, end_date: date, *,
                  timeout_s=DEFAULT_TIMEOUT_S, opener=None, clock=None,
                  ttl_s=CACHE_TTL_S) -> NormalizedWeather:
    """Historical archive for the site geometry, normalized the same way."""
    url = build_request_url(ARCHIVE_URL, site, ARCHIVE_HOURLY,
                     start_date=start_date, end_date=end_date)
    payload = fetch_json(url, timeout_s=timeout_s, opener=opener, clock=clock, ttl_s=ttl_s)
    return normalize_open_meteo(payload)


def fetch_air_quality(site, start_date: date, end_date: date, *,
                      timeout_s=DEFAULT_TIMEOUT_S, opener=None, clock=None,
                      ttl_s=CACHE_TTL_S):
    """CAMS PM10/PM2.5 series (modelled, not a roof sensor); returns the payload."""
    url = build_request_url(AIR_QUALITY_URL, site, AIR_QUALITY_HOURLY,
                     start_date=start_date, end_date=end_date, air_quality=True)
    return fetch_json(url, timeout_s=timeout_s, opener=opener, clock=clock, ttl_s=ttl_s)


# --------------------------------------------------------------------------- #
# Replay: pinned fixtures under data/
# --------------------------------------------------------------------------- #


def load_manifest(data_dir=None) -> dict:
    """Read ``data/manifest.json`` when present; an absent manifest is empty."""
    path = Path(data_dir or DATA_DIR) / "manifest.json"
    if not path.is_file():
        return {}
    try:
        with path.open("r", encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, ValueError):
        raise WeatherError("UNAVAILABLE", "Replay manifest is unreadable.") from None
    return manifest if isinstance(manifest, dict) else {}


def _read_json(path: Path):
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise WeatherError("NOT_FOUND", f"Replay fixture missing: {path.name}") from None
    except (OSError, ValueError):
        raise WeatherError("UNAVAILABLE", f"Replay fixture unreadable: {path.name}") from None


def load_replay(name: str, *, data_dir=None, tz=IST) -> ReplaySnapshot:
    """Load a pinned fixture from ``data/`` and normalize it exactly like live data.

    A fixture is either a raw provider payload (``hourly`` at the top level) or a
    joined object with ``weather`` and ``air_quality`` members. Replay runs through
    the same adapter as the live path so the golden wire shape is shared; nothing
    here reads the clock or the network.
    """
    directory = Path(data_dir or DATA_DIR)
    payload = _read_json(directory / f"{name}.json")
    air_quality = None
    if isinstance(payload, dict) and "weather" in payload:
        air_quality = payload.get("air_quality")
        payload = payload["weather"]
    manifest = load_manifest(directory)
    entry = manifest.get(name)
    entry = entry if isinstance(entry, dict) else {}
    if air_quality is None and entry.get("air_quality"):
        air_quality = _read_json(directory / str(entry["air_quality"]))
    weather = normalize_open_meteo(payload, air_quality=air_quality, tz=tz)
    residuals = entry.get("healthy_ref_residual") or ()
    if residuals:
        weather = weather.with_residual(residuals)

    clock = entry.get("clock")
    fetched_at = entry.get("weather_fetched_at")
    hashes = entry.get("source_hashes") or entry.get("sha256") or ()
    if isinstance(hashes, str):
        hashes = (hashes,)
    return ReplaySnapshot(
        name=name,
        weather=weather,
        clock=parse_local_time(clock, tz) if isinstance(clock, str) else None,
        fetched_at=parse_local_time(fetched_at, tz) if isinstance(fetched_at, str) else None,
        provenance=str(entry.get("provenance") or "modeled_weather"),
        source_hashes=tuple(str(value) for value in hashes),
        notes=tuple(str(value) for value in (entry.get("notes") or ())),
    )
