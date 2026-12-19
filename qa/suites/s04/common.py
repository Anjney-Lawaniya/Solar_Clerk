"""Fixtures and helpers for Suite 4: failure honesty.

The suite's whole claim is about what a failure says, so the two things worth
centralising are the request bodies and the scanner that reads a response for
something it should never contain. Every response this suite receives is passed
through ``record``, and the last probe scans the whole set again: a leak anywhere is
a leak, even if the probe that produced it was looking at something else.
"""

from __future__ import annotations

import base64
import json

#: Bodies that must never appear in a response to a client.
FORBIDDEN = ("Traceback", "traceback", "File \"", "botocore", "boto3",
             "Exception", "PROCESSING", "aws_request_id", "KeyError", "TypeError",
             "AttributeError", "ValueError", "FileNotFoundError", "NotADirectoryError")

#: The five error codes the contract defines, and nothing else.
ERROR_CODES = ("BAD_REQUEST", "NOT_FOUND", "TOO_LARGE", "LIMIT", "UNAVAILABLE")

#: Every response body this suite saw, so one probe can scan them all at the end.
RECORDED = []

#: What this suite observed, for the coverage meta probe.
SEEN_CODES = set()

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(48))
PNG_B64 = base64.b64encode(PNG).decode("ascii")

SITE = {"lat": 28.61, "lon": 77.21, "alt_m": 217.0, "tilt_deg": 25.0,
        "az_north_deg": 180.0, "dc_kwp": 3.0, "ac_kw": 3.0,
        "mount": "open_rack_glass_polymer", "gamma_c": -0.0047, "inverter_eff": 0.96}
BATTERY = {"capacity_kwh": 7.0, "soc_pct": 60.0, "floor_pct": 20.0, "warn_pct": 30.0,
           "charge_kw": 2.0, "discharge_kw": 2.0, "eta_charge": 0.95,
           "eta_discharge": 0.95, "grid_charge_allowed": True}
LOAD = {"base_hour_kwh": [0.2] * 6 + [0.3, 0.5, 0.4, 0.3, 0.3, 0.4, 0.5, 0.5, 0.4, 0.4,
                                     0.5, 0.6, 0.7, 0.8, 0.7, 0.5, 0.4, 0.3],
        "flex": {"kw": 1.5, "duration_h": 1, "earliest_start_hour": 8,
                 "end_by_hour": 17, "baseline_start_hour": 19}}
SOIL = {"mode": "static", "known_clean_at": "2024-01-09T08:00:00+05:30",
        "rate_per_day": 0.002, "cap": 0.1, "rain_mm": 3.0,
        "rain_probability_pct": 60.0}
ROWS_INSIDE = [{"date": "2024-01-11", "energy_kwh": 10.5},
               {"date": "2024-01-12", "energy_kwh": 11.6}]
ROWS_OUTSIDE = [{"date": "2023-06-01", "energy_kwh": 10.5},
                {"date": "2023-06-02", "energy_kwh": 11.6}]


def check(label, ok, got=None) -> dict:
    entry = {"label": label, "ok": bool(ok)}
    if got is not None:
        entry["got"] = got
    return entry


def flaw(label, found) -> dict:
    return {"label": label, "found": bool(found)}


def clone(value):
    return json.loads(json.dumps(value))


def headers(session=None, key=None) -> dict:
    found = {}
    if session is not None:
        found["X-Solar-Session"] = session
    if key is not None:
        found["Idempotency-Key"] = key
    return found


def preset_body(preset_id="delhi-fog", **extra) -> dict:
    body = {"v": 1, "source": {"kind": "preset", "preset_id": preset_id},
            "save_evidence": False, "tariff_inr_kwh": None}
    body.update(extra)
    return body


def csv_body(rows=None, **extra) -> dict:
    body = {"v": 1, "source": {"kind": "csv", "rows": clone(rows or ROWS_INSIDE)},
            "site": clone(SITE), "battery": clone(BATTERY), "load": clone(LOAD),
            "soil": clone(SOIL), "tariff_inr_kwh": 8.0, "wash_cost_inr": 150.0,
            "save_evidence": False}
    body.update(extra)
    return body


def live_body(**extra) -> dict:
    body = {"v": 1, "source": {"kind": "live", "site": clone(SITE)},
            "save_evidence": False, "tariff_inr_kwh": None}
    body.update(extra)
    return body


def import_body() -> dict:
    return {"v": 1, "mime": "image/png", "data_b64": PNG_B64, "consent": True,
            "site_ratings": {"dc_kwp": 3.0, "ac_kw": 3.0}}


def scan(text) -> list:
    """Every forbidden token present in a body, with the token that matched."""
    text = str(text)
    return [token for token in FORBIDDEN if token in text]


def record(answer, label="") -> dict:
    """Keep the response so the last probe can scan everything this suite saw."""
    text = answer.get("text") or ""
    body = answer.get("json")
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        code = body["error"].get("code")
        if code in ERROR_CODES:
            SEEN_CODES.add(code)
    RECORDED.append({"label": label, "status": answer.get("status"),
                     "text": text[:4000], "error": answer.get("error")})
    return answer


def envelope(answer) -> dict:
    body = answer.get("json")
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return body["error"]
    return {}


def honesty_checks(answer, label, *, names=(), status=None, code=None) -> list:
    """The four promises, checked on one failure response.

    ``names`` are words the message must contain, because a failure that does not
    say what failed leaves the reader to guess.
    """
    body = envelope(answer)
    message = str(body.get("message") or "")
    checks = [
        check(label + ": the response is the v1 error envelope",
              bool(body) and sorted(body) == ["code", "field", "message"],
              sorted(body) if body else "no envelope"),
        check(label + ": the code is one the contract defines",
              body.get("code") in ERROR_CODES, body.get("code")),
        check(label + ": the message is a sentence, not a traceback",
              bool(message) and "\n" not in message and len(message) <= 300,
              message[:200]),
        check(label + ": the body carries no internal token", scan(answer.get("text")) == [],
              scan(answer.get("text"))),
    ]
    if status is not None:
        checks.append(check(label + ": the status is " + str(status),
                            answer.get("status") == status, answer.get("status")))
    if code is not None:
        checks.append(check(label + ": the code is " + code, body.get("code") == code,
                            body.get("code")))
    if names:
        lowered = message.lower()
        checks.append(check(label + ": the message names what failed (" +
                            ", ".join(names) + ")",
                            any(word in lowered for word in names), message))
    return checks
