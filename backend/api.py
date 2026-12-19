# Solar_Clerk/backend/api.py
# python -m backend.api --serve --port 8000        (local Plan B server, no AWS)
# python -m backend.api --emit-replay web/public/replay.json
# python -m backend.api --selfcheck                (offline checks, no AWS, no network)
"""Solar Clerk HTTP API v2 adapter: routes, orchestration and status mapping.

Spec: ROADMAP.md section 4 ("HTTP API"), section 5 ("Frontend <-> HTTP API",
"API <-> Lambda / Step Functions", "API <-> DynamoDB evidence") and section 8
("end to end"). This is the only module that touches ``requestContext``, the base64
flag, headers or ``routeKey``; the pure physics, validation and planning modules
never see a request.

Routes, exactly the five in section 4:
    GET  /v1/health
    POST /v1/runs
    POST /v1/imports
    GET  /v1/imports/{import_id}
    GET  /v1/evidence

Two inputs, one engine. A preset run reads the locked preset and its pinned replay
fixture and passes the *preset* clock explicitly (three presets share the January
archive at two clocks, so the fixture default is never trusted). A CSV or reviewed
import run uses the caller's own site/battery/load/soil blocks and archive weather.
A live run uses the caller's own site block and today's Open-Meteo forecast for that
geometry, with no measured rows yet, so its history is empty and its labels say live
weather over no readings. Either way the same attribution, forecast, backup, shift
and wash functions run, so a preset and a CSV reach the same ledger.

Import paths. With ``WORKFLOW_ENABLED`` on, ``POST /v1/imports`` stages the image,
creates the job and starts the Step Functions execution, returning 202 immediately.
With it off (Plan B) the identical job envelope runs ``import_worker.run_job`` in
process, so both the REVIEW_REQUIRED and REFUSED branches work with no state
machine. ``import_worker`` still owns claiming, the AI budget and the gate.

Privacy: the ``X-Solar-Session`` UUID is a bearer capability. It is read from the
header, used directly as ``SESSION#<uuid>``, and never logged, echoed, put in a job
payload or written into evidence. Logs carry an opaque import id, a status and a
duration, never readings, image text or headers.

Wire shape. The Lambda reads a payload format 2.0 event: ``rawPath`` for the route,
``requestContext.http.method`` for the verb, and a base64 body when ``isBase64Encoded``
is true, which is how a screenshot or CSV POST arrives. ``handler`` is the single exit
for every response, so the three known origins get CORS on the preflight, on success
and on each error, and an unknown origin gets no allow header at all. The same exit
stamps the three fixed security headers on every answer, whatever its status.

Cost. A public URL that asks for no credential is an open tap, so the two work-doing
routes spend a per-caller allowance (a burst of 30, then two a second) and the address
behind them spends a second, larger one; a spent allowance is a 429 in the v1 LIMIT
shape.
Cheap reads are never counted and a refusal is refunded, so the limit tracks work
done, not requests sent, and a page that is polling or a client fixing a bad body is
never throttled.

Standard library only. boto3 is imported inside the Step Functions branch.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import threading
import time
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend import ai_gate, attribution, import_worker, planner, solar_pv, weather
from backend.contract import (
    CONTRACT_VERSION,
    ContractError,
    check_rows_not_future,
    validate_import_request,
    validate_run_request,
)
from backend.store import StoreError, get_store, require_uuid

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
PRESETS_FILE = "presets.json"
DEFAULT_BUILD = "git-commit"
TRUTHY = ("1", "true", "yes", "on")
LOCAL_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
PUBLIC_ORIGINS = ("https://anjney-lawaniya.github.io",)   # the Pages frontend
ALLOWED_ORIGINS = LOCAL_ORIGINS + PUBLIC_ORIGINS
ALLOW_HEADERS = "Content-Type, X-Solar-Session, Idempotency-Key"
ALLOW_METHODS = "GET, POST, OPTIONS"
# A body above this is refused before it is parsed. API Gateway answers a body in the
# 2 to 10 MB range with its own bare message and no CORS headers, so a browser sees an
# opaque failure; refusing here keeps the v1 envelope, the field path and the allow
# header. The 10 MB ceiling above it is an API Gateway limit and cannot be moved here.
MAX_BODY_BYTES = 2 * 1024 * 1024
STATUS_BY_CODE = {"BAD_REQUEST": 400, "NOT_FOUND": 404, "TOO_LARGE": 413,
                  "LIMIT": 429, "UNAVAILABLE": 503}
# Every answer carries these, the preflight and each error included: the API is JSON,
# so a browser may not sniff it into something else, the caller's path may not follow
# the link out, and no page may frame it. Set once in ``handler`` so a new route
# cannot be added without them.
SECURITY_HEADERS = (("X-Content-Type-Options", "nosniff"),
                    ("Referrer-Policy", "no-referrer"),
                    ("X-Frame-Options", "DENY"))
# A caller's allowance, spent by the two routes that do real work: "runs" computes the
# whole ledger and "imports" reads an image. Health, a job's status and the receipt
# list cost nothing to answer, so they are never counted and a page that is polling is
# never throttled. The allowance is a burst of 30 back-to-back requests and then two a
# second, which is far above a person clicking and far below a loop; the address behind
# the caller gets its own, larger allowance so that inventing sessions cannot multiply
# a caller's share. Both are per process: nothing here is written to the store, because
# a refused request must not cost a DynamoDB write, and on the deployed stack the
# container plus the gateway's own stage throttle are the outer bounds.
RATE_LIMIT_BURST = 30
RATE_LIMIT_REFILL = 2.0
RATE_LIMIT_ADDRESS_BURST = 60
RATE_LIMIT_ADDRESS_REFILL = 4.0
RATE_LIMIT_TRACKED = 4096          # callers remembered at once, oldest evicted
RATE_LIMIT_MESSAGE = ("Too many requests from this caller. A run or an import may "
                      "burst " + str(RATE_LIMIT_BURST) + " at a time and sustain "
                      + str(int(RATE_LIMIT_REFILL)) + " a second; try again shortly.")
RESULT_KEYS = ("v", "run_id", "model_rev", "as_of", "source", "history_days",
               "forecast", "backup", "wash", "shift", "action", "brief", "evidence",
               "warnings")
WARNING_ORDER = ("REPLAY", "SIMULATED_TELEMETRY", "ASSUMED_MOUNT", "SOILING_UNKNOWN",
                 "SOILING_STATIC", "PM_FORECAST_HELD", "PARTIAL_HOUR_EXCLUDED",
                 "MISSING_WEATHER", "UNMATCHED_REFERENCE", "DEPOSIT_SENSITIVITY",
                 "INITIAL_SOC_BELOW_FLOOR", "NO_CHARGE_WINDOW")
LAUNCH_FAILED = "AI_UNAVAILABLE"   # section 5 handled-failure reason for a bad launch
IST = weather.IST


class ApiError(Exception):
    """A failure that maps to one section 5 error code with a safe message."""

    def __init__(self, code, message, field=None):
        if code not in STATUS_BY_CODE:
            raise ValueError(f"unknown error code: {code!r}")
        super().__init__(message)
        self.code, self.message, self.field = code, message, field

    def to_envelope(self):
        return {"v": CONTRACT_VERSION,
                "error": {"code": self.code, "field": self.field,
                          "message": self.message}}


# --------------------------------------------------------------------------- #
# Environment
# --------------------------------------------------------------------------- #


def _flag(name, default):
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in TRUTHY


def build_id() -> str:
    return str(os.environ.get("SOLAR_BUILD") or DEFAULT_BUILD)


def region_name():
    """The Lambda runtime sets AWS_REGION; a laptop may export either name.

    Never a hardcoded region: the deployed function and the local server both reach
    the region they were configured for, and an unset region stays unset so boto3
    applies its own chain instead of a guess from this file.
    """
    return (os.environ.get("STORE_REGION") or os.environ.get("AWS_REGION")
            or os.environ.get("AWS_DEFAULT_REGION") or None)


def ai_enabled() -> bool:
    return ai_gate.ai_enabled()


def workflow_enabled() -> bool:
    return _flag("WORKFLOW_ENABLED", False)


def evidence_enabled() -> bool:
    return _flag("EVIDENCE_ENABLED", True)


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone(IST)


def _today() -> date:
    return _now().date()


def _rfc(when) -> str | None:
    return None if when is None else weather.format_rfc3339(when)


# --------------------------------------------------------------------------- #
# Request and response plumbing (the only place that knows the v2 envelope)
# --------------------------------------------------------------------------- #


def _json(status: int, payload, headers=None) -> dict:
    merged = {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}
    merged.update(headers or {})
    return {"statusCode": int(status), "headers": merged,
            "body": json.dumps(payload, ensure_ascii=False, allow_nan=False)}


def _headers(event) -> dict:
    """Lower-cased request headers; v2 already lower-cases them, a hand test may not."""
    if not isinstance(event, dict):
        return {}
    headers = {}
    for name, value in (event.get("headers") or {}).items():
        if isinstance(value, str):
            headers[str(name).lower()] = value
    return headers


def _with_cors(response, headers) -> dict:
    """Attach CORS to every response, the preflight and each error included.

    API Gateway answers a preflight itself only on a route it knows; the $default
    route sends OPTIONS here, so this function is the one place the browser's three
    origins are allowed. An unknown origin gets no allow header, only Vary.
    """
    origin = headers.get("origin") or ""
    merged = dict(response.get("headers") or {})
    merged["Vary"] = "Origin"
    if origin in ALLOWED_ORIGINS:
        merged.update({"Access-Control-Allow-Origin": origin,
                       "Access-Control-Allow-Methods": ALLOW_METHODS,
                       "Access-Control-Allow-Headers": ALLOW_HEADERS,
                       "Access-Control-Max-Age": "600"})
    response["headers"] = merged
    return response


def _request(event) -> tuple:
    """Method, path, lower-cased headers and the decoded body of a v2 proxy event."""
    if not isinstance(event, dict):
        raise ApiError("BAD_REQUEST", "Expected an HTTP request.")
    context = event.get("requestContext") or {}
    http = context.get("http") or {}
    method = str(http.get("method") or event.get("httpMethod") or "GET").upper()
    path = str(event.get("rawPath") or event.get("path") or http.get("path") or "/")
    headers = _headers(event)
    body = event.get("body")
    if body is not None and event.get("isBase64Encoded"):
        try:
            body = base64.b64decode(body).decode("utf-8")
        except (ValueError, TypeError):
            raise ApiError("BAD_REQUEST", "Request body is not valid base64 text.") from None
    return method, path, headers, body


def _body_size(body) -> int:
    """The size of a body in bytes, whether it arrived as text or as bytes."""
    if body is None:
        return 0
    if isinstance(body, (bytes, bytearray)):
        return len(body)
    return len(str(body).encode("utf-8", "replace"))


def _refuse_oversize(body) -> None:
    """A body over the cap is refused before it is parsed and before any allowance."""
    if _body_size(body) > MAX_BODY_BYTES:
        raise ContractError("TOO_LARGE", "body", "Request body is larger than 2 MiB.")


def _body_json(body) -> dict:
    _refuse_oversize(body)
    if body is None or (isinstance(body, str) and not body.strip()):
        raise ApiError("BAD_REQUEST", "Expected a JSON body.", "body")
    if isinstance(body, (bytes, bytearray)):
        try:
            body = bytes(body).decode("utf-8")
        except UnicodeDecodeError:
            raise ApiError("BAD_REQUEST", "Body must be UTF-8 JSON.", "body") from None
    try:
        parsed = json.loads(body, parse_float=Decimal, parse_int=Decimal)
    except ValueError:
        raise ApiError("BAD_REQUEST", "Body must be JSON.", "body") from None
    return _plain(parsed)


def _plain(value):
    """JSON numbers arrive as Decimal; the contract wants int/float, never a bool."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _session(headers, required_field="X-Solar-Session"):
    """The bearer capability: present, a UUID, and never echoed back."""
    value = headers.get("x-solar-session")
    if value is None:
        raise ApiError("BAD_REQUEST", f"{required_field} header is required.",
                       required_field)
    try:
        return require_uuid(value, required_field)
    except StoreError as error:
        raise ApiError(error.code, error.message, required_field) from None


def _idempotency_key(headers):
    value = headers.get("idempotency-key")
    if value is None:
        raise ApiError("BAD_REQUEST", "Idempotency-Key header is required.",
                       "Idempotency-Key")
    try:
        return require_uuid(value, "Idempotency-Key")
    except StoreError as error:
        raise ApiError(error.code, error.message, "Idempotency-Key") from None


def health_payload() -> dict:
    return {"v": CONTRACT_VERSION, "ok": True, "build": build_id(),
            "ai_enabled": ai_enabled(), "workflow_enabled": workflow_enabled(),
            "evidence_enabled": evidence_enabled()}


def _with_security_headers(response) -> dict:
    """Attach the fixed security headers to one response, whatever its status."""
    merged = dict(response.get("headers") or {})
    for name, value in SECURITY_HEADERS:
        merged[name] = value
    response["headers"] = merged
    return response


def handler(event, context=None):
    """HTTP API v2 Lambda entry point.

    Every path returns through ``_with_cors`` and then ``_with_security_headers``: one
    exit, so a 200, a 400, a 404, a 413, a 429, a 503, the OPTIONS preflight and the
    unknown-route answer all carry the same CORS behaviour, the same envelope and the
    same security headers.
    """
    headers = _headers(event)
    try:
        response = _with_cors(_dispatch(event, context), headers)
    except ApiError as error:
        response = _with_cors(_json(STATUS_BY_CODE[error.code], error.to_envelope()),
                              headers)
    except ContractError as error:
        response = _with_cors(_json(STATUS_BY_CODE[error.code], error.to_envelope()),
                              headers)
    except StoreError as error:
        response = _with_cors(_json(STATUS_BY_CODE[error.code], error.to_envelope()),
                              headers)
    except weather.WeatherError as error:
        response = _with_cors(
            _json(STATUS_BY_CODE.get(error.code, 503), error.to_envelope()), headers)
    except Exception:  # never let provider text or a traceback reach the client
        response = _with_cors(_json(503, ApiError(
            "UNAVAILABLE", "The request could not be completed.").to_envelope()), headers)
    return _with_security_headers(response)


class _Allowance:
    """A token bucket: a burst of ``burst``, then ``refill`` units a second.

    One bucket per caller, held in this process. A bucket is created on the caller's
    first request and evicted oldest-first once ``RATE_LIMIT_TRACKED`` callers are
    remembered, so a caller inventing a million keys cannot grow this dictionary into
    a memory problem. Nothing is written to the store: a refusal costs no write, and
    the numbers are per process by design (one container on the deployed function,
    one process on the local server).
    """

    def __init__(self, burst, refill):
        self.burst, self.refill = float(burst), float(refill)
        self._lock = threading.Lock()
        self._tokens = {}

    def _prune(self, now):
        if len(self._tokens) <= RATE_LIMIT_TRACKED:
            return
        ordered = sorted(self._tokens.items(), key=lambda item: item[1][1])
        for key, _ in ordered[:len(ordered) - RATE_LIMIT_TRACKED // 2]:
            self._tokens.pop(key, None)

    def acquire(self, key):
        """Take one unit for ``key``, or return False when its allowance is spent."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            tokens, stamp = self._tokens.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - stamp) * self.refill)
            if tokens < 1.0:
                self._tokens[key] = (tokens, now)
                return False
            self._tokens[key] = (tokens - 1.0, now)
            return True

    def refund(self, key):
        """Give one unit back: a refused request did no work and costs nothing."""
        now = time.monotonic()
        with self._lock:
            tokens, stamp = self._tokens.get(key, (self.burst, now))
            self._tokens[key] = (min(self.burst, tokens + 1.0), now)


_CALLER_ALLOWANCE = _Allowance(RATE_LIMIT_BURST, RATE_LIMIT_REFILL)
_ADDRESS_ALLOWANCE = _Allowance(RATE_LIMIT_ADDRESS_BURST, RATE_LIMIT_ADDRESS_REFILL)


def _address(event) -> str:
    """The caller's address as the platform reports it, never from a client header."""
    context = event.get("requestContext") if isinstance(event, dict) else None
    http = (context or {}).get("http") or {}
    return str(http.get("sourceIp") or "unknown")


def _charge(event, headers) -> list:
    """Charge the caller's allowance and the address's, or charge nothing.

    The session is the caller when there is one, so one browser cannot use up
    another's share; the address is charged as well, so inventing sessions does not
    multiply the allowance. Both must have a unit, and a failure to get the second
    gives the first back.
    """
    address = _address(event)
    session = headers.get("x-solar-session")
    caller_key = ("session:" + str(session)) if session else ("address:" + address)
    taken = []
    if not _CALLER_ALLOWANCE.acquire(caller_key):
        return []
    taken.append((_CALLER_ALLOWANCE, caller_key))
    if not _ADDRESS_ALLOWANCE.acquire("address:" + address):
        _release(taken)
        return []
    taken.append((_ADDRESS_ALLOWANCE, "address:" + address))
    return taken


def _release(taken) -> None:
    for allowance, key in taken or ():
        allowance.refund(key)


def _within_allowance(event, headers, body, route) -> dict:
    """Run one work-doing route inside the caller's allowance.

    Order matters twice. The size refusal comes first, so a body over the cap is
    refused 413 without being parsed and without spending a unit, which is why the
    size probes keep their answer when the allowance is spent. The unit is given back
    whenever the answer is not a success, so the limit measures work done rather than
    requests sent: a caller fixing a malformed body is never locked out by their own
    mistakes.
    """
    _refuse_oversize(body)
    taken = _charge(event, headers)
    if not taken:
        raise ApiError("LIMIT", RATE_LIMIT_MESSAGE)
    try:
        if route == "runs":
            response = _runs(_body_json(body), headers)
        else:
            response = _imports(_body_json(body), headers)
    except BaseException:
        _release(taken)
        raise
    if int(response.get("statusCode") or 500) >= 300:
        _release(taken)
    return response


def _dispatch(event, context=None) -> dict:
    method, path, headers, body = _request(event)
    parts = [part for part in path.split("/") if part]
    if not parts or parts[0] != "v1":
        raise ApiError("NOT_FOUND", "Unknown route.")
    route = parts[1] if len(parts) > 1 else ""
    if method == "OPTIONS":
        return {"statusCode": 204, "headers": {"Cache-Control": "no-store"}, "body": ""}
    if method == "GET" and route == "health" and len(parts) == 2:
        return _json(200, health_payload())
    if method == "POST" and route == "runs" and len(parts) == 2:
        return _within_allowance(event, headers, body, "runs")
    if method == "POST" and route == "imports" and len(parts) == 2:
        return _within_allowance(event, headers, body, "imports")
    if method == "GET" and route == "imports" and len(parts) == 3:
        return _import_status(parts[2], headers)
    if method == "GET" and route == "evidence" and len(parts) == 2:
        return _evidence(headers)
    raise ApiError("NOT_FOUND", "Unknown route.")


# --------------------------------------------------------------------------- #
# Presets and assembled inputs
# --------------------------------------------------------------------------- #


class _Inputs:
    """Everything the engine needs for one run, already validated and labelled."""

    __slots__ = ("clock", "site", "battery", "load", "soil", "rows", "reference",
                 "hours", "weather_label", "telemetry_label", "fetched_at", "urls",
                 "tariff", "wash_cost", "warnings")

    def __init__(self, **values):
        for name in self.__slots__:
            setattr(self, name, values.get(name))


def load_presets() -> dict:
    """The locked preset document; a missing or broken file is an outage, not a guess."""
    path = Path(DATA_DIR) / PRESETS_FILE
    try:
        with path.open("r", encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError):
        raise ApiError("UNAVAILABLE", "Preset data is unavailable.") from None
    presets = document.get("presets") if isinstance(document, dict) else None
    if not isinstance(presets, dict) or not presets:
        raise ApiError("UNAVAILABLE", "Preset data is unreadable.")
    return presets


def fixture_urls(fixture: str) -> tuple:
    """Approved source URLs pinned for a replay fixture, from the data manifest."""
    manifest = weather.load_manifest(DATA_DIR)
    wanted = {fixture, fixture.replace("-weather", "-air-quality")}
    urls = []
    for source in manifest.get("sources") or ():
        if isinstance(source, dict) and str(source.get("role") or "") in wanted:
            if isinstance(source.get("url"), str) and source["url"]:
                urls.append(source["url"])
    return tuple(urls)


def _preset_request(preset_id: str, tariff_override):
    """Re-validate a locked preset through the same contract a CSV run uses.

    The preset's own blocks are the input; running them through contract.py means a
    preset can never reach the engine with a shape a user's body could not.
    """
    preset = load_presets().get(preset_id)
    if not isinstance(preset, dict):
        raise ApiError("NOT_FOUND", "Unknown preset.")
    rows = [{"date": row["date"], "energy_kwh": row["energy_kwh"]}
            for row in (preset.get("telemetry") or {}).get("rows") or ()]
    body = {
        "v": CONTRACT_VERSION,
        "source": {"kind": "csv", "rows": rows},
        "site": preset["site"],
        "battery": preset.get("battery"),
        "load": preset.get("load"),
        "soil": preset.get("soil"),
        "tariff_inr_kwh": (preset.get("tariff_inr_kwh") if tariff_override is None
                           else tariff_override),
        "wash_cost_inr": preset.get("wash_cost_inr"),
        "save_evidence": False,
    }
    validated = validate_run_request(body)
    reference = tuple((preset.get("healthy_reference") or {}).get("grid") or ())
    return preset, validated, reference


def _preset_inputs(request) -> _Inputs:
    preset, validated, reference = _preset_request(request.source.preset_id,
                                                   request.tariff_inr_kwh)
    clock = weather.parse_local_time(preset["clock"])
    # The preset clock is passed explicitly: three presets share one archive at two
    # clocks, so the fixture's manifest clock is never the authority here.
    snapshot = weather.load_replay(str(preset["replay_fixture"]), data_dir=DATA_DIR)
    rows = tuple(row for row in validated.source.rows
                 if date.fromisoformat(row.date) < clock.date())
    return _Inputs(
        clock=clock, site=validated.site, battery=validated.battery,
        load=validated.load, soil=validated.soil, rows=rows, reference=reference,
        hours=snapshot.weather.hours, weather_label="replay",
        telemetry_label="simulated", fetched_at=snapshot.fetched_at,
        urls=fixture_urls(str(preset["replay_fixture"])),
        tariff=validated.tariff_inr_kwh, wash_cost=validated.wash_cost_inr,
        warnings=[],
    )


def _merge_hours(*series) -> tuple:
    """One strictly increasing series from archive and live hours, no duplicates."""
    merged = {}
    for hours in series:
        for hour in hours:
            merged.setdefault(hour.end, hour)
    return tuple(merged[end] for end in sorted(merged))


def _archive_or_replay(site_block, rows) -> tuple:
    """Archive weather for the caller's own dates plus the live forecast, else replay.

    A CSV run must never be blocked by a weather outage: when the archive cannot be
    reached and every requested day sits inside the pinned January fixture, the run
    is served from that fixture and labelled ``replay``. Outside the window there is
    no honest label for the estimate, so the run is refused instead of mislabelled.
    """
    geometry = attribution.geometry_from_site(site_block)
    days = sorted(date.fromisoformat(row.date) for row in rows)
    try:
        archive = weather.fetch_archive(geometry, days[0], days[-1])
    except weather.WeatherError:
        archive = None
    if archive is not None:
        hours = archive.hours
        try:
            hours = _merge_hours(hours, weather.fetch_forecast(geometry).hours)
        except weather.WeatherError:
            pass  # the history still stands; the 72-hour path reports itself missing
        return hours, "archive", _now(), ()
    snapshot = weather.load_replay("fog-weather", data_dir=DATA_DIR)
    counts = weather.complete_local_days(snapshot.weather.hours)
    if days and all(counts.get(day) == 24 for day in days):
        return (snapshot.weather.hours, "replay", snapshot.fetched_at,
                fixture_urls("fog-weather"))
    raise ApiError("UNAVAILABLE",
                   "Live weather is unavailable for these dates; use a preset or retry.")


def _live_inputs(request) -> _Inputs:
    """Today's forecast for the caller's own geometry, with no meter data behind it.

    A live run has no measured day yet: ``rows`` and ``reference`` are empty, so the
    ledger carries the forecast and the plan but no attribution history. The labels
    say live weather over no readings, which is what it is; it is never labelled
    ``replay`` and never carries the REPLAY warning.
    """
    geometry = attribution.geometry_from_site(request.site)
    clock = _now()
    try:
        snapshot = weather.fetch_forecast(geometry)
    except weather.WeatherError as error:
        raise ApiError(error.code, "Live weather is unavailable for this site.") from None
    url = weather.build_request_url(weather.FORECAST_URL, geometry,
                                    weather.FORECAST_HOURLY,
                                    days=weather.FORECAST_DAYS)
    return _Inputs(
        clock=clock, site=request.site, battery=request.battery, load=request.load,
        soil=request.soil, rows=(), reference=(), hours=snapshot.hours,
        weather_label="live", telemetry_label="none", fetched_at=_now(), urls=(url,),
        tariff=request.tariff_inr_kwh, wash_cost=request.wash_cost_inr,
        warnings=[],
    )


def _custom_inputs(request, store, session) -> _Inputs:
    rows = tuple(request.source.rows)
    if request.source.kind == "reviewed_import":
        stored = store.get_import(session, request.source.import_id)
        if stored.get("status") != "REVIEW_REQUIRED":
            raise ApiError("BAD_REQUEST", "That import is not ready for review.",
                           "source.import_id")
        reviewed = [(str(row.get("date")), round(float(row.get("energy_kwh") or 0.0), 3))
                    for row in stored.get("rows") or ()]
        supplied = [(row.date, round(float(row.energy_kwh), 3)) for row in rows]
        if reviewed != supplied:
            raise ApiError("BAD_REQUEST",
                           "Reviewed rows must match the confirmed import rows.",
                           "source.rows")
    check_rows_not_future(rows, _today())
    hours, label, fetched_at, urls = _archive_or_replay(request.site, rows)
    return _Inputs(
        clock=_now(), site=request.site, battery=request.battery, load=request.load,
        soil=request.soil, rows=rows, reference=(), hours=hours,
        weather_label=label, telemetry_label="observed" if rows else "none",
        fetched_at=fetched_at, urls=urls, tariff=request.tariff_inr_kwh,
        wash_cost=request.wash_cost_inr,
        warnings=["REPLAY"] if label == "replay" else [],
    )


# --------------------------------------------------------------------------- #
# Ledger assembly
# --------------------------------------------------------------------------- #


def hsu_states(hours, site_block, soil) -> tuple:
    """The full hourly HSU series for a run; a single point cannot carry the mass."""
    return attribution.hsu_series(
        hours,
        float(site_block["tilt_deg"]),
        known_clean_at=(soil or {}).get("known_clean_at"),
        rain_threshold_mm=float((soil or {}).get("rain_mm")
                                or attribution.HSU_RAIN_THRESHOLD_MM),
    )


def _hsu_history(hours, site_block, soil, observed, reference, states) -> tuple:
    """Per-day waterfall with each day's own HSU state, not one point per day."""
    latest = {}
    for hour, state in zip(hours, states):
        latest[weather.local_day_of(hour.end)] = state
    geometry = attribution.geometry_from_site(site_block)
    plant = attribution.plant_from_site(site_block)
    readings = {date.fromisoformat(row["date"]): float(row["energy_kwh"])
                for row in observed}
    days = []
    for day in sorted(readings):
        day_hours = weather.hours_for_local_day(hours, day)
        if not day_hours:
            continue
        state = latest.get(day)
        known = state is not None and state.mode == attribution.MODE_HSU
        days.append(attribution.daily_waterfall(
            day_hours, plant, geometry, readings[day], day=day,
            soiling_ratio=state.ratio if known else 1.0,
            soiling_mode=attribution.MODE_HSU if known else attribution.MODE_UNKNOWN,
            complete=weather.is_complete_day(hours, day),
            reference=reference,
        ))
    return tuple(days)


def history_days(inputs, states=None) -> tuple:
    """The ordered ``history_days`` ledger for one run."""
    observed = [{"date": row.date, "energy_kwh": row.energy_kwh} for row in inputs.rows]
    mode = (inputs.soil or {}).get("mode")
    if mode == attribution.MODE_HSU and states is not None:
        return _hsu_history(inputs.hours, inputs.site, inputs.soil, observed,
                            inputs.reference, states)
    return attribution.attribute_history(inputs.hours, inputs.site, observed,
                                         inputs.soil, reference=inputs.reference)


def soiling_at_clock(inputs, states=None) -> attribution.SoilingState:
    """The declared ratio in force at the run's clock, from the series when HSU."""
    mode = (inputs.soil or {}).get("mode")
    if mode == attribution.MODE_HSU and states is not None:
        chosen = None
        for hour, state in zip(inputs.hours, states):
            if hour.end <= inputs.clock:
                chosen = state
        return chosen or attribution.SoilingState(attribution.MODE_UNKNOWN, 1.0)
    return attribution.soiling_ratio_at(inputs.soil, inputs.clock)


def plan_actions(inputs, soiling_ratio: float) -> tuple:
    """Forecast, tonight, shift and wash from one plant and one declared ratio."""
    plant = attribution.plant_from_site(inputs.site)
    geometry = attribution.geometry_from_site(inputs.site)
    spec = planner.BatterySpec.from_contract(inputs.battery) if inputs.battery else None
    load = tuple(inputs.load["base_hour_kwh"]) if inputs.load else None
    rows = planner.build_forecast(inputs.hours, plant, geometry, clock=inputs.clock,
                                  battery=spec, load_hourly=load,
                                  soiling_ratio=soiling_ratio)
    outage = None
    if spec is not None and len(rows) == planner.FORECAST_HOURS:
        outage = planner.plan_outage_pair(rows, spec, load, clock=inputs.clock,
                                          tariff_inr_kwh=inputs.tariff)
    shift = None
    if outage is not None and inputs.load and inputs.load.get("flex"):
        shift = planner.plan_load_shift(rows, spec, load, inputs.load["flex"],
                                        clock=inputs.clock,
                                        tariff_inr_kwh=inputs.tariff,
                                        outage=(outage.from_ts, outage.until_ts))
    wash = planner.plan_wash_roi(inputs.hours, plant, clock=inputs.clock,
                                 soil=inputs.soil, load_hourly=load,
                                 tariff_inr_kwh=inputs.tariff,
                                 wash_cost_inr=inputs.wash_cost)
    return rows, spec, outage, shift, wash


def _deposit_sensitivity(inputs, ratio, action, spec) -> bool:
    """Does the same run at SR=1 change the advice? A declared scenario, shown as such."""
    try:
        if (inputs.soil or {}).get("mode") != attribution.MODE_STATIC or ratio >= 1.0:
            return False
        _, _, outage, shift, wash = plan_actions(inputs, 1.0)
        other = planner.decide_action(outage=outage, wash=wash, shift=shift,
                                      current_soc_pct=spec.soc_pct if spec else None)
        return other.code != action.code
    except (ValueError, TypeError, ZeroDivisionError):
        return False


def _warnings(inputs, history, forecast_rows, spec, outage, action, ratio) -> list:
    found = set(inputs.warnings)
    if inputs.weather_label == "replay":
        found.add("REPLAY")
    soil_mode = (inputs.soil or {}).get("mode")
    if inputs.telemetry_label == "simulated":
        found.add("SIMULATED_TELEMETRY")
    if soil_mode == attribution.MODE_UNKNOWN or (inputs.soil or {}).get("mode") is None:
        found.add("SOILING_UNKNOWN")
    elif soil_mode == attribution.MODE_STATIC:
        found.add("SOILING_STATIC" if ratio < 1.0 else "SOILING_UNKNOWN")
    elif soil_mode == attribution.MODE_HSU:
        missing = any(getattr(hour, "pm10_ug_m3", None) is None for hour in inputs.hours)
        if missing:
            found.add("PM_FORECAST_HELD")
    if inputs.clock.minute or inputs.clock.second:
        found.add("PARTIAL_HOUR_EXCLUDED")
    observed = {row.date for row in inputs.rows}
    covered = {row.date for row in history}
    if observed - covered or not forecast_rows:
        found.add("MISSING_WEATHER")
    if len(tuple(inputs.reference)) < attribution.MIN_REFERENCE_DAYS:
        found.add("UNMATCHED_REFERENCE")
    if spec is not None and spec.below_floor_at_start:
        found.add("INITIAL_SOC_BELOW_FLOOR")
    if spec is not None and forecast_rows:
        onset, _ = planner.outage_window(inputs.clock)
        if not any(row.end <= onset for row in forecast_rows):
            found.add("NO_CHARGE_WINDOW")   # no whole hour is left before the outage
    if _deposit_sensitivity(inputs, ratio, action, spec):
        found.add("DEPOSIT_SENSITIVITY")
    return [code for code in WARNING_ORDER if code in found]


def _provenance_digest(request, inputs) -> str:
    """A stable digest of the validated input; evidence provenance only, never matching."""
    material = {
        "source": {"kind": request.source.kind, "preset_id": request.source.preset_id,
                   "import_id": request.source.import_id},
        "site": inputs.site, "battery": inputs.battery, "load": inputs.load,
        "soil": {key: (value.isoformat() if isinstance(value, datetime) else value)
                 for key, value in (inputs.soil or {}).items()},
        "rows": [[row.date, row.energy_kwh] for row in inputs.rows],
        "tariff_inr_kwh": inputs.tariff, "wash_cost_inr": inputs.wash_cost,
        "clock": _rfc(inputs.clock),
    }
    text = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def execute(request, *, store=None, session=None, idempotency_key=None) -> dict:
    """Run one validated request and return the section 5 result object."""
    needs_store = request.source.kind == "reviewed_import" or request.save_evidence
    if store is None and needs_store:
        store = get_store()
    if request.source.kind == "preset":
        inputs = _preset_inputs(request)
    elif request.source.kind == "live":
        inputs = _live_inputs(request)
    else:
        inputs = _custom_inputs(request, store, session)

    states = (hsu_states(inputs.hours, inputs.site, inputs.soil)
              if (inputs.soil or {}).get("mode") == attribution.MODE_HSU else None)
    history = history_days(inputs, states)
    ratio = soiling_at_clock(inputs, states).ratio
    forecast_rows, spec, outage, shift, wash = plan_actions(inputs, ratio)
    escalation = attribution.escalation_check(history)
    action = planner.decide_action(outage=outage, wash=wash, shift=shift,
                                   escalation=escalation,
                                   current_soc_pct=spec.soc_pct if spec else None)
    complete = len(forecast_rows) == planner.FORECAST_HOURS
    warnings = _warnings(inputs, history, forecast_rows, spec, outage, action, ratio)
    digest = _provenance_digest(request, inputs)

    result = {
        "v": CONTRACT_VERSION,
        "run_id": "run_" + digest[:12],
        "model_rev": solar_pv.MODEL_REV,
        "as_of": _rfc(inputs.clock),
        "source": {"weather": inputs.weather_label,
                   "telemetry": inputs.telemetry_label,
                   "weather_fetched_at": _rfc(inputs.fetched_at),
                   "urls": list(inputs.urls),
                   "clock": _rfc(inputs.clock)},
        "history_days": [row.to_wire() for row in history],
        "forecast": ([row.to_wire() for row in forecast_rows] if complete else None),
        "backup": outage.to_wire() if outage is not None else None,
        "wash": wash.to_wire() if wash is not None else None,
        "shift": shift.to_wire() if shift is not None else None,
        "action": action.to_wire(),
        "brief": None,
        "evidence": {"status": "disabled", "record_id": None},
        "warnings": warnings,
    }
    result["brief"] = ai_gate.build_brief(result).to_wire()
    result["evidence"] = _save_evidence(result, request, digest, store, session,
                                        idempotency_key)
    return result


def _save_evidence(result, request, digest, store, session, key) -> dict:
    """Opt-in append-once receipt; never blocks the run and never stores raw input."""
    if not request.save_evidence or not evidence_enabled():
        return {"status": "disabled", "record_id": None}
    history = result["history_days"]
    latest = next((row for row in reversed(history)
                   if row.get("residual_fraction") is not None), None)
    backup = result["backup"] or {}
    wash = result["wash"] or {}
    record = {
        "run_id": result["run_id"],
        "model_rev": result["model_rev"],
        "weather": result["source"]["weather"],
        "telemetry": result["source"]["telemetry"],
        "action_code": result["action"]["code"],
        "input_provenance_sha256": digest,
        "summary": {"window_date": (latest or {}).get("date"),
                    "residual_kwh": (latest or {}).get("residual_kwh"),
                    "target_pct": backup.get("target_pct"),
                    "net_wash_inr": wash.get("net_inr")},
    }
    try:
        written = store.append_evidence(session, key, record)
    except StoreError as error:
        if error.code == "LIMIT":
            # The session has saved all the receipts it may; that is the caller's
            # answer to hear, in the contract's own LIMIT shape, not a silent
            # "unavailable" that reads like a store outage.
            raise ApiError("LIMIT", error.message) from None
        return {"status": "unavailable", "record_id": None}
    if not written.get("created") and written.get("run_id") != result["run_id"]:
        # A repeated key with different input: keep the first receipt, attach nothing.
        return {"status": "unavailable", "record_id": None}
    return {"status": "saved", "record_id": written.get("record_id")}


def _runs(body, headers) -> dict:
    request = validate_run_request(body)
    needs_session = request.save_evidence or request.source.kind == "reviewed_import"
    session = _session(headers) if needs_session else None
    key = _idempotency_key(headers) if request.save_evidence else None
    return _json(200, execute(request, session=session, idempotency_key=key))


# --------------------------------------------------------------------------- #
# Imports: Plan B in process, or Step Functions when the workflow is enabled
# --------------------------------------------------------------------------- #


def _start_execution(job: dict) -> None:
    """Start the Standard state machine with IDs and status only, never the session."""
    arn = os.environ.get("IMPORT_STATE_MACHINE_ARN") or ""
    if not arn:
        raise ApiError("UNAVAILABLE", "The import workflow is not configured.")
    try:
        import boto3  # lazy: only this branch imports the SDK
    except ImportError:
        raise ApiError("UNAVAILABLE", "The import workflow is unavailable.") from None
    client = boto3.client("stepfunctions", region_name=region_name())
    try:
        client.start_execution(stateMachineArn=arn, name=job["import_id"],
                               input=json.dumps(job, separators=(",", ":")))
    except Exception:  # botocore text never reaches the client
        raise ApiError("UNAVAILABLE", "The import workflow could not be started.") from None


def launch_job(job: dict, store, session: str) -> str:
    """Start the job on the configured path and return the status to report.

    A spent AI budget is reported as LIMIT, which section 5 already maps to HTTP
    429, instead of being folded into the AI_UNAVAILABLE refusal. The job row still
    holds REFUSED/LIMIT, so a client that polls instead of reading the upload answer
    sees the same reason.
    """
    if workflow_enabled():
        _start_execution(job)
        return "PENDING"
    try:
        import_worker.run_job(job, store=store)
    except import_worker.BudgetExhausted:
        raise ApiError("LIMIT",
                       "The daily limit for reading screenshots has been reached. "
                       "Try again after midnight India time.") from None
    except (import_worker.GateRefused, import_worker.ImportFailed):
        pass  # the stored status already carries REFUSED and its reason code
    return str(store.get_import(session, job["import_id"]).get("status") or "PENDING")


def _discard(store, import_id, object_key, session) -> None:
    """A launch or staging failure leaves a safe refusal and no staged image."""
    try:
        store.finish_import(import_id, "REFUSED", reason=LAUNCH_FAILED)
    except StoreError:
        pass
    if object_key:
        store.delete_image(object_key)


def _imports(body, headers) -> dict:
    session = _session(headers)
    key = _idempotency_key(headers)
    request = validate_import_request(body)
    store = get_store()
    import_id = "imp_" + key      # the browser's fresh key is the opaque job suffix
    created = store.create_import(session, import_id, object_key="", mime=request.mime,
                                  byte_size=len(request.data))
    if not created.get("created"):
        # Same key, same session: the frozen 202 body, no second upload or execution.
        # PROCESSING is the worker's internal claim, so it never reaches the wire here
        # either: the 202 body carries only the documented v1 values.
        status = str(created.get("status") or "PENDING")
        if status == "PROCESSING":
            status = "PENDING"
        return _json(202, {"v": CONTRACT_VERSION, "import_id": import_id,
                           "status": status})
    object_key = ""
    try:
        object_key = store.stage_image(import_id, request.data, request.mime)
        job = {"import_id": import_id, "object_key": object_key,
               "dc_kwp": float(request.site_ratings_dc_kwp),
               "ac_kw": float(request.site_ratings_ac_kw)}
        status = launch_job(job, store, session)
    except ApiError as error:
        _discard(store, import_id, object_key, session)
        if error.code == "LIMIT":
            raise  # the budget answer is the honest one; do not flatten it to 503
        raise ApiError("UNAVAILABLE", "Import could not be started.") from None
    except StoreError:
        _discard(store, import_id, object_key, session)
        raise ApiError("UNAVAILABLE", "Import could not be started.") from None
    return _json(202, {"v": CONTRACT_VERSION, "import_id": import_id, "status": status})


def _import_status(import_id: str, headers) -> dict:
    session = _session(headers)
    body = get_store().get_import(session, import_id)
    # PROCESSING is internal: it means a worker holds the claim. The v1 wire carries
    # only PENDING, REVIEW_REQUIRED and REFUSED, so a claimed job reads as PENDING
    # until it finishes. The stored row keeps PROCESSING untouched.
    if body.get("status") == "PROCESSING":
        body = dict(body, status="PENDING")
    return _json(200, body)


def _evidence(headers) -> dict:
    session = _session(headers)
    if not evidence_enabled():
        raise ApiError("UNAVAILABLE", "Evidence storage is disabled in this deployment.")
    return _json(200, {"v": CONTRACT_VERSION,
                       "items": get_store().list_evidence(session)})


# --------------------------------------------------------------------------- #
# Wire verification and the frozen replay file
# --------------------------------------------------------------------------- #

SOURCE_KEYS = {"weather", "telemetry", "weather_fetched_at", "urls", "clock"}
HISTORY_KEYS = {"date", "obs_kwh", "clear_kwh", "wx25_kwh", "wx_temp_kwh",
                "expected_kwh", "residual_kwh", "residual_fraction", "healthy_tail",
                "reference_n"}
FORECAST_KEYS = {"end", "nominal_kwh", "low_kwh", "soc_pct", "low_soc_pct",
                 "visibility_m", "rain_mm", "rain_probability_pct"}
BLOCK_KEYS = {"backup": {"from", "until", "target_pct", "reachable", "grid_kwh",
                         "grid_inr", "unmet_low_kwh", "reserve_cross_at"},
              "wash": {"wash_at", "effective_rain_at", "gain_kwh", "valued_kwh",
                       "net_inr", "no_rain_net_inr", "break_even_inr"},
              "shift": {"start", "end", "direct_kwh", "grid_savings_inr",
                        "upper_bound_inr"}}


class WireError(Exception):
    """A result that does not satisfy the frozen section 5 wire contract."""


def _expect(condition, detail):
    if not condition:
        raise WireError(detail)


def verify_wire(result) -> dict:
    """Assert the frozen v1 result shape before anything is frozen or served."""
    _expect(isinstance(result, dict), "result is not an object")
    _expect(tuple(result) == RESULT_KEYS, "result keys are not the section 5 set")
    _expect(result["v"] == CONTRACT_VERSION, "v is not 1")
    _expect(isinstance(result["run_id"], str) and result["run_id"].startswith("run_"),
            "run_id is not opaque")
    _expect(result["model_rev"] == solar_pv.MODEL_REV, "model_rev is not the engine tag")
    _expect(isinstance(result["as_of"], str) and "+" in result["as_of"],
            "as_of has no offset")
    source = result["source"]
    _expect(isinstance(source, dict) and set(source) == SOURCE_KEYS, "source keys")
    _expect(source["weather"] in ("live", "archive", "replay"), "source.weather enum")
    _expect(source["telemetry"] in ("observed", "simulated", "none"),
            "source.telemetry enum")
    _expect(isinstance(source["urls"], list), "source.urls is not a list")
    for row in result["history_days"]:
        _expect(set(row) == HISTORY_KEYS, "history row keys")
    if result["forecast"] is not None:
        _expect(len(result["forecast"]) == planner.FORECAST_HOURS,
                "forecast is not exactly 72 rows")
        for row in result["forecast"]:
            _expect(set(row) == FORECAST_KEYS, "forecast row keys")
    for name, keys in BLOCK_KEYS.items():
        _expect(result[name] is None or set(result[name]) == keys, f"{name} keys")
    _expect(result["action"]["code"] in planner.ACTION_CODES, "action code enum")
    _expect(result["action"]["severity"] in planner.ACTION_SEVERITIES,
            "action severity enum")
    _expect(set(result["brief"]) == {"en", "hi", "style"}, "brief keys")
    _expect(result["brief"]["style"] in ("fixed", "nova_ids"), "brief style enum")
    _expect(bool(result["brief"]["en"]) and bool(result["brief"]["hi"]),
            "brief is missing a language")
    _expect(set(result["evidence"]) == {"status", "record_id"}, "evidence keys")
    _expect(result["evidence"]["status"] in ("saved", "disabled", "unavailable"),
            "evidence status enum")
    _expect(all(code in WARNING_ORDER for code in result["warnings"]),
            "warning code outside the allowlist")
    return result


def emit_replay(path) -> dict:
    """Run the locked delhi-fog preset and freeze its verified v1 result for the UI."""
    request = validate_run_request({"v": CONTRACT_VERSION,
                                    "source": {"kind": "preset", "preset_id": "delhi-fog"},
                                    "save_evidence": False, "tariff_inr_kwh": None})
    result = verify_wire(execute(request))
    target = Path(path)
    if not target.is_absolute():
        target = ROOT / target
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    target.write_text(text, encoding="utf-8")
    print(f"wrote {target} ({len(text.encode('utf-8'))} bytes) "
          f"run_id={result['run_id']} action={result['action']['code']} "
          f"forecast={len(result['forecast'] or [])} "
          f"history={len(result['history_days'])} warnings={','.join(result['warnings'])}")
    return result


# --------------------------------------------------------------------------- #
# Local Plan B server: the identical /v1/* routes over http.server
# --------------------------------------------------------------------------- #


class LocalHandler(BaseHTTPRequestHandler):
    """Translate one HTTP request into a v2 proxy event and back."""

    server_version = "SolarClerk/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def do_OPTIONS(self):
        self._serve("OPTIONS")

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")

    # Every verb reaches the same dispatch, so a verb the API does not route is a 404
    # in the v1 envelope here exactly as it is on the Lambda. Without these,
    # http.server answers 501 with an HTML page and no CORS headers, which is a
    # different contract on the server the local demo runs on.
    def do_PUT(self):
        self._serve("PUT")

    def do_DELETE(self):
        self._serve("DELETE")

    def do_PATCH(self):
        self._serve("PATCH")

    def do_HEAD(self):
        self._serve("HEAD", send_body=False)

    def _event(self, method: str, path: str) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b""
        headers = {name: value for name, value in self.headers.items()}
        return {
            "version": "2.0",
            "routeKey": f"{method} {path}",
            "rawPath": path,
            "rawQueryString": "",
            "headers": headers,
            "requestContext": {"http": {"method": method, "path": path,
                                        "protocol": "HTTP/1.1",
                                        "sourceIp": self.client_address[0]}},
            "body": raw.decode("utf-8") if raw else None,
            "isBase64Encoded": False,
        }

    def _serve(self, method: str, send_body: bool = True) -> None:
        # CORS is already on the response: handler() applies it for the Lambda and
        # this server alike, so there is one allowlist and no duplicated header.
        started = time.monotonic()
        path = self.path.split("?", 1)[0]
        response = handler(self._event(method, path), None)
        status = int(response.get("statusCode") or 500)
        body = str(response.get("body") or "").encode("utf-8")
        self.send_response(status)
        for name, value in (response.get("headers") or {}).items():
            self.send_header(str(name), str(value))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and send_body:
            self.wfile.write(body)
        elapsed = int((time.monotonic() - started) * 1000)
        self.log_message("%s %s -> %s in %d ms", method, path, status, elapsed)

    def log_request(self, code="-", size="-"):
        return  # the compact line below already carries the status and duration

    def log_message(self, fmt, *args):
        # No headers and no bodies: the session capability never reaches a log line.
        sys.stderr.write("solar-clerk " + (fmt % args) + "\n")
        sys.stderr.flush()


def serve(host: str = "127.0.0.1", port: int = 8000) -> int:
    httpd = ThreadingHTTPServer((host, int(port)), LocalHandler)
    print(f"Solar Clerk API on http://{host}:{int(port)} build={build_id()} "
          f"ai={ai_enabled()} workflow={workflow_enabled()} "
          f"evidence={evidence_enabled()}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("stopped", flush=True)
    finally:
        httpd.server_close()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Solar Clerk HTTP API adapter.")
    parser.add_argument("--serve", action="store_true", help="run the local server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--emit-replay", metavar="PATH",
                        help="write the frozen delhi-fog v1 result, e.g. web/public/replay.json")
    parser.add_argument("--selfcheck", action="store_true", help="run the offline checks")
    args = parser.parse_args(argv)
    if args.selfcheck:
        return _selfcheck()
    if args.emit_replay:
        emit_replay(args.emit_replay)
        return 0
    if args.serve:
        return serve(args.host, args.port)
    parser.print_help()
    return 0


# --------------------------------------------------------------------------- #
# Offline self-check: local file store, pinned presets, no AWS and no network
# --------------------------------------------------------------------------- #


def _call(method, path, body=None, session=None, key=None) -> dict:
    headers = {}
    if session:
        headers["X-Solar-Session"] = session
    if key:
        headers["Idempotency-Key"] = key
    event = {"requestContext": {"http": {"method": method, "path": path}},
             "rawPath": path, "headers": headers,
             "body": None if body is None else json.dumps(body)}
    return handler(event, None)


def _selfcheck() -> int:
    import tempfile

    checks = 0

    def ok(label, condition):
        nonlocal checks
        if not condition:
            raise AssertionError(label)
        checks += 1
        print(f"PASS {label}")

    session, other, key = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode("ascii")
    saved = {name: os.environ.get(name) for name in
             ("STORE_LOCAL_DIR", "STORE_BACKEND", "WORKFLOW_ENABLED", "AI_ENABLED")}
    with tempfile.TemporaryDirectory() as directory:
        os.environ.update({"STORE_LOCAL_DIR": directory, "STORE_BACKEND": "file"})
        os.environ.pop("WORKFLOW_ENABLED", None)
        os.environ.pop("AI_ENABLED", None)
        try:
            health = _call("GET", "/v1/health")
            body = json.loads(health["body"])
            ok("health answers", health["statusCode"] == 200 and body["ok"] is True)
            ok("health flags", body["ai_enabled"] is False
               and body["workflow_enabled"] is False and body["evidence_enabled"] is True)
            ok("unknown route is 404", _call("GET", "/v1/nope")["statusCode"] == 404)
            ok("wrong method is 404", _call("GET", "/v1/runs")["statusCode"] == 404)

            preset = {"v": 1, "source": {"kind": "preset", "preset_id": "delhi-fog"},
                      "save_evidence": False, "tariff_inr_kwh": None}
            run = _call("POST", "/v1/runs", preset)
            result = json.loads(run["body"])
            ok("preset run answers", run["statusCode"] == 200)
            ok("preset is labelled replay", result["source"]["weather"] == "replay")
            ok("preset clock is passed explicitly",
               result["source"]["clock"].startswith("2024-01-14T13:00"))
            ok("forecast is 72 rows", len(result["forecast"]) == 72)
            ok("history stops at the clock", len(result["history_days"]) == 3)
            ok("wire contract holds", verify_wire(result) is result)
            ok("run id is deterministic",
               json.loads(_call("POST", "/v1/runs", preset)["body"])["run_id"]
               == result["run_id"])

            live = {"v": 1,
                    "source": {"kind": "live",
                               "site": {"lat": 25.59, "lon": 85.14, "alt_m": 53.0,
                                        "tilt_deg": 25, "az_north_deg": 180,
                                        "dc_kwp": 3, "ac_kw": 3,
                                        "mount": "open_rack_glass_polymer",
                                        "gamma_c": -0.0047, "inverter_eff": 0.96}},
                    "save_evidence": False, "tariff_inr_kwh": None}
            live_request = validate_run_request(live)
            ok("live source validates",
               live_request.source.kind == "live"
               and live_request.site["lat"] == 25.59
               and live_request.battery is None and live_request.source.rows == ())
            refused = False
            try:
                validate_run_request(dict(live, site={"lat": 25.59, "lon": 85.14}))
            except ContractError:
                refused = True
            ok("live source refuses a stray top-level site", refused)

            dust = json.loads(_call("POST", "/v1/runs", dict(
                preset, source={"kind": "preset", "preset_id": "delhi-dust"}))["body"])
            last = dust["history_days"][-1]
            ok("hsu reaches attribution", dust["source"]["weather"] == "replay"
               and last["expected_kwh"] < last["wx_temp_kwh"])

            clean = json.loads(_call("POST", "/v1/runs", dict(
                preset, source={"kind": "preset", "preset_id": "clear-control"}))["body"])
            ok("clear-control clock", clean["source"]["clock"].startswith("2024-01-15T13:00"))
            ok("future clean date is unknown soiling",
               "SOILING_UNKNOWN" in clean["warnings"])

            saved_run = _call("POST", "/v1/runs", dict(preset, save_evidence=True),
                              session=session, key=key)
            first = json.loads(saved_run["body"])
            ok("evidence saved", first["evidence"]["status"] == "saved"
               and first["evidence"]["record_id"])
            again = json.loads(_call("POST", "/v1/runs", dict(preset, save_evidence=True),
                                     session=session, key=key)["body"])
            ok("evidence appends once",
               again["evidence"]["record_id"] == first["evidence"]["record_id"])
            listed = json.loads(_call("GET", "/v1/evidence", session=session)["body"])
            ok("evidence lists once", len(listed["items"]) == 1
               and listed["items"][0]["run_id"] == first["run_id"])
            ok("other session sees nothing",
               json.loads(_call("GET", "/v1/evidence", session=other)["body"])["items"] == [])
            ok("evidence needs a session",
               _call("GET", "/v1/evidence")["statusCode"] == 400)
            ok("bad session refused",
               _call("GET", "/v1/evidence", session="not-a-uuid")["statusCode"] == 400)

            upload = {"v": 1, "mime": "image/png", "data_b64": png, "consent": True,
                      "site_ratings": {"dc_kwp": 3, "ac_kw": 3}}
            ok("import needs a session",
               _call("POST", "/v1/imports", upload)["statusCode"] == 400)
            ok("import needs an idempotency key",
               _call("POST", "/v1/imports", upload, session=session)["statusCode"] == 400)
            job = json.loads(_call("POST", "/v1/imports", upload, session=session,
                                   key=key)["body"])
            ok("plan B refuses without AI", job["status"] == "REFUSED")
            status = json.loads(_call("GET", f"/v1/imports/{job['import_id']}",
                                      session=session)["body"])
            ok("refusal reason persisted", status["reason"] == "AI_UNAVAILABLE"
               and status["rows"] == [])
            ok("cross-session import is hidden",
               _call("GET", f"/v1/imports/{job['import_id']}",
                     session=other)["statusCode"] == 404)
            ok("same key returns the same job",
               json.loads(_call("POST", "/v1/imports", upload, session=session,
                                key=key)["body"])["import_id"] == job["import_id"])

            # A claimed job is PROCESSING inside the store; the wire must still say
            # PENDING, so a client that knows only the documented values polls on.
            claimed_id = "imp_" + other
            get_store().create_import(session, claimed_id, object_key="",
                                      mime="image/png", byte_size=len(png))
            claim = get_store().claim_import(claimed_id, "")
            ok("worker claim sets PROCESSING in the store",
               claim.claimed and claim.status == "PROCESSING"
               and get_store().get_import(session, claimed_id)["status"] == "PROCESSING")
            claimed_wire = json.loads(_call("GET", f"/v1/imports/{claimed_id}",
                                           session=session)["body"])
            ok("a PROCESSING job reads as PENDING over the wire",
               claimed_wire["status"] == "PENDING" and claimed_wire["reason"] is None
               and claimed_wire["rows"] == [])
            ok("the wire read leaves the claim in place",
               get_store().get_import(session, claimed_id)["status"] == "PROCESSING")
            repeat = json.loads(_call("POST", "/v1/imports", upload, session=session,
                                     key=other)["body"])
            ok("a claimed job's repeat key also reads PENDING",
               repeat["import_id"] == claimed_id and repeat["status"] == "PENDING")

            target = Path(directory) / "replay.json"
            emit_replay(target)
            text = target.read_text(encoding="utf-8")
            frozen = json.loads(text)
            ok("replay file verifies", verify_wire(frozen)["run_id"] == frozen["run_id"])
            emit_replay(target)
            ok("replay file is reproducible",
               target.read_text(encoding="utf-8") == text)
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    print(f"{checks} api checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
