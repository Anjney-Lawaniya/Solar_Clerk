"""Fixtures and helpers for Suite 7: hostile input.

The suite sends one hostile thing at a time and asks two questions: did the app
survive (a bounded, documented refusal, no crash, no 500 with a generic body), and did
anything execute (no payload echoed back into a page or a body). ``PAYLOADS`` holds the
strings used for both, and ``HOSTILE_CLASSES`` is the checklist the meta probe measures
coverage against, so a class nobody attacked is a FAIL and not an omission.
"""

from __future__ import annotations

import base64
import json
import time

from backend.contract import ContractError, parse_csv

#: XSS and CSV-injection payloads. Each is inert here; what matters is where it lands.
XSS = "<img src=x onerror=alert(1)>"
XSS_SCRIPT = "<script>alert(document.cookie)</script>"
CSV_FORMULA = "=cmd|'/c calc'!A0"
CSV_PLUS = "+1+1"
CSV_AT = "@SUM(A1:A2)"
PAYLOADS = (XSS, XSS_SCRIPT, CSV_FORMULA, CSV_PLUS, CSV_AT)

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

#: The classes the assignment names. Every one needs a probe that really ran.
HOSTILE_CLASSES = {
    "csv_injection": ["csv/formula_injection"],
    "csv_quoting": ["csv/quoted_cells", "csv/quoted_newline"],
    "csv_100k_rows": ["csv/hundred_thousand_rows"],
    "csv_crlf": ["csv/crlf_and_bom"],
    "csv_mixed_delimiters": ["csv/semicolon_delimiter", "csv/tab_delimiter"],
    "csv_above_the_bound": ["csv/above_the_bound", "csv/at_the_bound"],
    "json_100k_rows": ["json/rows_100k"],
    "xss_payloads": ["json/xss_in_every_string", "dom/no_html_sink"],
    "xss_location_name": ["dom/place_name_is_text"],
    "xss_installer_name": ["dom/installer_sheet_is_text"],
    "xss_saved_receipt": ["dom/receipt_rows_are_text"],
    "prototype_pollution": ["json/prototype_pollution"],
    "infinity": ["json/infinity_literal"],
    "negative_zero": ["json/negative_zero"],
    "exponent_notation": ["json/exponent_accepted", "json/exponent_overflow"],
    "ten_k_strings": ["json/ten_thousand_char_strings"],
    "devanagari": ["json/devanagari_and_hindi_round_trip"],
    "rtl": ["json/rtl_and_zero_width"],
    "zero_width": ["json/rtl_and_zero_width"],
    "emoji": ["json/emoji_in_fields"],
}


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


def run_body(rows=None, site=None, **extra) -> dict:
    body = {"v": 1,
            "source": {"kind": "csv", "rows": clone(rows or [
                {"date": "2024-01-11", "energy_kwh": 10.5}])},
            "site": clone(site or SITE), "battery": clone(BATTERY),
            "load": clone(LOAD), "soil": clone(SOIL), "tariff_inr_kwh": 8.0,
            "wash_cost_inr": 150.0, "save_evidence": False}
    body.update(extra)
    return body


def preset_body(preset_id="delhi-fog", **extra) -> dict:
    body = {"v": 1, "source": {"kind": "preset", "preset_id": preset_id},
            "save_evidence": False, "tariff_inr_kwh": None}
    body.update(extra)
    return body


def envelope(answer) -> dict:
    body = answer.get("json")
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return body["error"]
    return {}


def refused(answer, *, status=400, code="BAD_REQUEST") -> list:
    """The four checks a refusal must satisfy, whoever sent the hostile input."""
    body = envelope(answer)
    text = str(answer.get("text") or "")
    return [
        check("the request is refused with " + str(status),
              answer.get("status") == status, answer.get("status")),
        check("the code is " + code, body.get("code") == code, body.get("code")),
        check("the message is bounded and single line",
              bool(body.get("message")) and len(str(body["message"])) <= 300
              and "\n" not in str(body["message"]), str(body.get("message"))[:160]),
        check("no payload is echoed into the response",
              not any(payload in text for payload in PAYLOADS), text[:160]),
        check("the response is JSON, not markup",
              "application/json" in str((answer.get("headers") or {})
                                        .get("content-type", "")),
              (answer.get("headers") or {}).get("content-type")),
    ]


def parse(data, *, ac=3.0, dc=3.0):
    """Run the shipped CSV parser and report the outcome in one shape."""
    started = time.monotonic()
    try:
        rows = parse_csv(data, ac_kw=ac, dc_kwp=dc)
        return {"ok": True, "rows": [{"date": r.date, "energy_kwh": r.energy_kwh}
                                     for r in rows.rows],
                "mode": rows.mode, "error": None,
                "elapsed_ms": int((time.monotonic() - started) * 1000)}
    except ContractError as error:
        return {"ok": False, "rows": [], "mode": None,
                "error": {"code": error.code, "field": error.field,
                          "message": error.message, "reason": error.reason},
                "elapsed_ms": int((time.monotonic() - started) * 1000)}
    except Exception as error:  # a parser that raises is a finding, not a crash
        return {"ok": False, "rows": [], "mode": None,
                "error": {"code": "RAISED", "field": None,
                          "message": type(error).__name__ + ": " + str(error)[:120],
                          "reason": None},
                "elapsed_ms": int((time.monotonic() - started) * 1000)}


def csv_refused(outcome, *, field_contains=None) -> list:
    error = outcome.get("error") or {}
    checks = [
        check("the CSV is refused, not parsed into rows",
              outcome.get("ok") is False, outcome.get("ok")),
        check("no rows are produced from a refused file", outcome.get("rows") == [],
              outcome.get("rows")),
        check("the refusal carries a documented code",
              error.get("code") in ("BAD_REQUEST", "TOO_LARGE", "INVALID_SCHEMA"),
              error.get("code")),
        check("the refusal names where it happened",
              bool(error.get("field")), error.get("field")),
    ]
    if field_contains:
        checks.append(check("the refusal points at " + field_contains,
                            field_contains in str(error.get("field")),
                            error.get("field")))
    return checks
