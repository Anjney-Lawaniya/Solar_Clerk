"""Suite 1, part B: the status matrix and malformed bodies.

Every case below is one request whose expected status and expected error field are
declared in the table before the request is sent. A body the contract refuses must
come back as the v1 envelope with a field path a client can act on, never as a 500,
never as a partial success.
"""

from __future__ import annotations

from .common import (BATTERY, FIXTURE_ROWS, LOAD, PNG_B64, SESSION_A, SITE, SOIL,
                     check, clone, csv_body, deep_set, envelope, flaw, headers,
                     import_body, live_body, preset_body, reviewed_body)

RAW = object()  # sentinel: the body is bytes, not JSON


def _send(client, case):
    body = case.get("body")
    head = dict(case.get("headers") or {})
    if body is RAW:
        return client.request(case.get("method", "POST"), case["path"],
                              case.get("raw"), head)
    return client.request(case.get("method", "POST"), case["path"], body, head)


def run(ctx, rec):
    client = ctx.client

    cases = []

    def case(probe_id, claim, *, path="/v1/runs", body=None, headers=None, raw=None,
             method="POST", status=400, field=None, code="BAD_REQUEST", severity="medium",
             note="", flaw_note=None):
        cases.append(dict(probe_id=probe_id, claim=claim, path=path, body=body,
                          headers=headers or {}, raw=raw, method=method, status=status,
                          field=field, code=code, severity=severity, note=note,
                          flaw_note=flaw_note))

    # -- the envelope itself ------------------------------------------------ #

    case("api/body_empty", "An empty body is a 400 with the field set to body.",
         body=RAW, raw=b"")
    case("api/body_not_json", "A truncated JSON body is a 400, not a crash.",
         body=RAW, raw=b'{"v": 1, "source":')
    case("api/body_null", "A JSON null body is refused with the field set to body.",
         body=None)
    case("api/body_array", "A JSON array body is refused with the field set to body.",
         body=[])
    case("api/body_string", "A JSON string body is refused with the field set to body.",
         body="preset")
    case("api/body_number", "A JSON number body is refused with the field set to body.",
         body=7)
    case("api/body_nan", "A NaN latitude is refused as a non-finite number, not "
         "serialised into the answer.", body=RAW,
         raw=b'{"v":1,"source":{"kind":"live","site":{"lat":NaN,"lon":77.2,'
             b'"alt_m":null,"tilt_deg":25,"az_north_deg":180,"dc_kwp":3,"ac_kw":3,'
             b'"mount":"open_rack_glass_polymer","gamma_c":-0.0047,"inverter_eff":0.96}},'
             b'"save_evidence":false,"tariff_inr_kwh":null}',
         field="site.lat")
    case("api/body_infinity", "An infinite dc_kwp is refused as a non-finite number.",
         body=RAW,
         raw=b'{"v":1,"source":{"kind":"live","site":{"lat":28.6,"lon":77.2,'
             b'"alt_m":null,"tilt_deg":25,"az_north_deg":180,"dc_kwp":Infinity,'
             b'"ac_kw":3,"mount":"open_rack_glass_polymer","gamma_c":-0.0047,'
             b'"inverter_eff":0.96}},"save_evidence":false,"tariff_inr_kwh":null}',
         field="site.dc_kwp")

    # -- version and envelope keys ------------------------------------------ #

    case("api/v_two", "Contract version 2 is refused.", body=preset_body(v=2),
         field="v", severity="high")
    case("api/v_missing", "A missing v is refused.", body={"source": {"kind": "preset",
         "preset_id": "delhi-fog"}, "save_evidence": False}, field="v")
    case("api/v_float", "v as 1.0 is accepted because JSON numbers normalise to an "
         "integer, which is tolerant and harmless.", body=preset_body(v=1.0),
         status=200, code=None, severity="low")
    case("api/v_string", "v as the string 1 is refused.", body=preset_body(v="1"),
         field="v")
    case("api/v_bool", "v as true is refused: a bool is not an integer here.",
         body=preset_body(v=True), field="v")
    case("api/save_evidence_missing", "A missing save_evidence is refused.",
         body={"v": 1, "source": {"kind": "preset", "preset_id": "delhi-fog"}},
         field="save_evidence")
    case("api/save_evidence_string", "save_evidence as the string false is refused.",
         body=preset_body(save_evidence="false"), field="save_evidence")
    case("api/extra_top_key", "An unknown top level key is refused with its own path.",
         body=dict(preset_body(), extra={"a": 1}), field="body.extra")
    case("api/deep_junk", "Deeply nested junk under an unknown key is refused before "
         "it is walked.", body=dict(preset_body(), x={"y": {"z": [1, [2, [3]]]}}),
         field="body.x")

    # -- source and preset -------------------------------------------------- #

    case("api/source_missing", "A missing source block is refused.",
         body={"v": 1, "save_evidence": False}, field="source")
    case("api/source_kind_unknown", "An unknown source kind is refused.",
         body=preset_body(source={"kind": "guess"}), field="source.kind")
    case("api/preset_unknown", "An unknown preset id is a 400 with the field path, not "
         "a 404: the id is a bad value, not a missing resource.",
         body=preset_body("delhi-snow"), field="source.preset_id", severity="high")
    case("api/preset_extra_key", "A preset body carrying a site block is refused: a "
         "preset owns its own site.", body=dict(preset_body(), site=dict(SITE)),
         field="body.site")
    case("api/preset_extra_source_key", "A preset source carrying rows is refused.",
         body=preset_body(source={"kind": "preset", "preset_id": "delhi-fog",
                                  "rows": FIXTURE_ROWS}), field="source.rows")

    # -- live ---------------------------------------------------------------- #

    case("api/live_stray_site", "A live run with a top level site block is refused: "
         "the geometry travels inside source.",
         body=dict(live_body(), site=dict(SITE)), field="body.site")
    case("api/live_site_missing", "A live run without source.site is refused.",
         body={"v": 1, "source": {"kind": "live"}, "save_evidence": False,
               "tariff_inr_kwh": None}, field="source.site")
    case("api/live_battery_refused", "A live run carrying a battery is refused.",
         body=dict(live_body(), battery=dict(BATTERY)), field="body.battery")
    case("api/live_lat_91", "A latitude of 91 is refused.",
         body=deep_set(live_body(), "source.site.lat", 91), field="site.lat")
    case("api/live_lon_181", "A longitude of 181 is refused.",
         body=deep_set(live_body(), "source.site.lon", 181), field="site.lon")
    case("api/live_tilt_91", "A tilt of 91 degrees is refused.",
         body=deep_set(live_body(), "source.site.tilt_deg", 91), field="site.tilt_deg")
    case("api/live_az_360", "An azimuth of exactly 360 is refused: the range is open "
         "at the top.", body=deep_set(live_body(), "source.site.az_north_deg", 360),
         field="site.az_north_deg")
    case("api/live_dc_zero", "A dc_kwp of 0 is refused: the range is open at the "
         "bottom.", body=deep_set(live_body(), "source.site.dc_kwp", 0),
         field="site.dc_kwp")
    case("api/live_ac_negative", "A negative ac_kw is refused.",
         body=deep_set(live_body(), "source.site.ac_kw", -1), field="site.ac_kw")
    case("api/live_mount_unknown", "An unknown mount case is refused.",
         body=deep_set(live_body(), "source.site.mount", "bolted_to_a_tree"),
         field="site.mount")
    case("api/live_eff_over_one", "An inverter efficiency above 1 is refused.",
         body=deep_set(live_body(), "source.site.inverter_eff", 1.2),
         field="site.inverter_eff")
    case("api/live_site_extra", "An unknown site key is refused with its path.",
         body=deep_set(live_body(), "source.site.owner", "anjney"),
         field="site.owner")

    # -- custom run blocks --------------------------------------------------- #

    case("api/csv_site_missing", "A CSV run without a site block is refused.",
         body={k: v for k, v in csv_body().items() if k != "site"}, field="body.site")
    case("api/csv_battery_floor_over_warn", "A battery floor above the warning reserve "
         "is refused.", body=deep_set(csv_body(), "battery.floor_pct", 40),
         field="battery.floor_pct")
    case("api/csv_battery_negative_capacity", "A zero capacity battery is refused.",
         body=deep_set(csv_body(), "battery.capacity_kwh", 0),
         field="battery.capacity_kwh")
    case("api/csv_load_23_hours", "A load with 23 hours is refused.",
         body=deep_set(csv_body(), "load.base_hour_kwh", [0.2] * 23),
         field="load.base_hour_kwh")
    case("api/csv_load_bool_hour", "A bool inside the hourly load is refused.",
         body=deep_set(csv_body(), "load.base_hour_kwh[0]", True),
         field="load.base_hour_kwh[0]")
    case("api/csv_flex_window_too_wide", "A flex window that does not fit one day is "
         "refused.", body=deep_set(csv_body(), "load.flex.end_by_hour", 8),
         field="load.flex.end_by_hour")
    case("api/csv_flex_duration_zero", "A zero duration flex window is refused.",
         body=deep_set(csv_body(), "load.flex.duration_h", 0),
         field="load.flex.duration_h")
    case("api/csv_soil_unknown_with_date", "An unknown soiling mode carrying a clean "
         "date is refused.", body=deep_set(csv_body(), "soil.mode", "unknown"),
         field="soil.known_clean_at")
    case("api/csv_soil_bad_timestamp", "A clean date without an offset is refused.",
         body=deep_set(csv_body(), "soil.known_clean_at", "2024-01-09 08:00"),
         field="soil.known_clean_at")
    case("api/csv_soil_mode_unknown_value", "An unknown soiling mode value is refused.",
         body=deep_set(csv_body(), "soil.mode", "dusty"), field="soil.mode")
    case("api/csv_tariff_negative", "A negative tariff is refused.",
         body=dict(csv_body(), tariff_inr_kwh=-1.0), field="tariff_inr_kwh")
    case("api/csv_tariff_string", "A string tariff is refused.",
         body=dict(csv_body(), tariff_inr_kwh="8"), field="tariff_inr_kwh")
    case("api/csv_wash_negative", "A negative wash cost is refused.",
         body=dict(csv_body(), wash_cost_inr=-150.0), field="wash_cost_inr")

    # -- rows ---------------------------------------------------------------- #

    case("api/rows_empty", "An empty row list is refused.",
         body=deep_set(csv_body(), "source.rows", []), field="source.rows")
    case("api/rows_32", "32 rows exceed the 31 row cap.",
         body=deep_set(csv_body(), "source.rows",
                       [{"date": "2024-01-%02d" % (day + 1), "energy_kwh": 1.0}
                        for day in range(32)]), field="source.rows")
    case("api/rows_not_increasing", "Rows out of date order are refused with the index.",
         body=deep_set(csv_body(), "source.rows",
                       [{"date": "2024-01-12", "energy_kwh": 1.0},
                        {"date": "2024-01-11", "energy_kwh": 1.0}]),
         field="source.rows[1].date")
    case("api/rows_duplicate_date", "A duplicated date is refused with the index.",
         body=deep_set(csv_body(), "source.rows",
                       [{"date": "2024-01-11", "energy_kwh": 1.0},
                        {"date": "2024-01-11", "energy_kwh": 2.0}]),
         field="source.rows[1].date")
    case("api/rows_negative_energy", "Negative energy is refused.",
         body=deep_set(csv_body(), "source.rows",
                       [{"date": "2024-01-11", "energy_kwh": -1.0}]),
         field="source.rows[0].value")
    case("api/rows_above_physical_cap", "A day above 24 x AC kW is refused as "
         "physically impossible.", body=deep_set(csv_body(), "source.rows",
                                                [{"date": "2024-01-11",
                                                  "energy_kwh": 100.0}]),
         field="source.rows[0].value")
    case("api/rows_bad_month", "Month 13 is refused as not a calendar date.",
         body=deep_set(csv_body(), "source.rows",
                       [{"date": "2024-13-01", "energy_kwh": 1.0}]),
         field="source.rows[0].date")
    case("api/rows_unpadded_date", "An unpadded date is refused: the format is literal.",
         body=deep_set(csv_body(), "source.rows",
                       [{"date": "2024-1-5", "energy_kwh": 1.0}]),
         field="source.rows[0].date")
    case("api/rows_missing_energy", "A row without energy is refused with its path.",
         body=deep_set(csv_body(), "source.rows", [{"date": "2024-01-11"}]),
         field="source.rows[0].energy_kwh")
    case("api/rows_extra_key", "A row with an extra key is refused.",
         body=deep_set(csv_body(), "source.rows",
                       [{"date": "2024-01-11", "energy_kwh": 1.0, "note": "x"}]),
         field="source.rows[0].note")
    case("api/rows_future", "A future date is refused: only complete past days count.",
         body=deep_set(csv_body(), "source.rows",
                       [{"date": "2999-01-01", "energy_kwh": 1.0}]),
         field="source.rows[0].date", severity="high")
    case("api/rows_outside_fixture_offline", "Rows outside the pinned fixture window "
         "are refused when the archive is unreachable, instead of being labelled with "
         "an estimate nobody can name.", body=deep_set(csv_body(), "source.rows",
                                                      [{"date": "2024-03-05",
                                                        "energy_kwh": 9.0}]),
         status=503, code="UNAVAILABLE", severity="critical")

    # -- session and idempotency headers ------------------------------------ #

    case("api/evidence_no_session", "GET /v1/evidence without a session is refused.",
         method="GET", path="/v1/evidence", field="X-Solar-Session")
    case("api/evidence_bad_session", "A session that is not a UUID is refused.",
         method="GET", path="/v1/evidence", headers=headers("abc"),
         field="X-Solar-Session")
    case("api/evidence_short_session", "A session of the wrong length is refused.",
         method="GET", path="/v1/evidence", headers=headers("1234"),
         field="X-Solar-Session")
    case("api/evidence_session_traversal", "A session carrying a path traversal is "
         "refused.", method="GET", path="/v1/evidence",
         headers=headers("../../etc/passwd"), field="X-Solar-Session")
    case("api/imports_no_session", "An upload without a session is refused.",
         path="/v1/imports", body=import_body(), field="X-Solar-Session")
    case("api/imports_no_key", "An upload without an idempotency key is refused.",
         path="/v1/imports", body=import_body(), headers=headers(SESSION_A),
         field="Idempotency-Key")
    case("api/imports_bad_key", "An idempotency key that is not a UUID is refused.",
         path="/v1/imports", body=import_body(),
         headers=headers(SESSION_A, "not-a-uuid"), field="Idempotency-Key")
    case("api/imports_no_consent", "An upload without consent is refused.",
         path="/v1/imports", body=import_body(consent=False),
         headers=headers(SESSION_A, ctx.key("imports_no_consent")), field="consent",
         severity="high")
    case("api/imports_bad_mime", "A GIF is refused: only PNG and JPEG are accepted.",
         path="/v1/imports", body=import_body(mime="image/gif"),
         headers=headers(SESSION_A, ctx.key("imports_bad_mime")), field="mime")
    case("api/imports_bad_base64", "Base64 that does not decode is refused.",
         path="/v1/imports", body=import_body(data_b64="not base64 at all!"),
         headers=headers(SESSION_A, ctx.key("imports_bad_base64")), field="data_b64")
    case("api/imports_ratings_missing", "site_ratings without ac_kw is refused.",
         path="/v1/imports",
         body={"v": 1, "mime": "image/png", "data_b64": PNG_B64, "consent": True,
               "site_ratings": {"dc_kwp": 3}},
         headers=headers(SESSION_A, ctx.key("imports_ratings_missing")),
         field="site_ratings.ac_kw")
    case("api/imports_extra_key", "An unknown key in the upload body is refused.",
         path="/v1/imports", body=dict(import_body(), note="hello"),
         headers=headers(SESSION_A, ctx.key("imports_extra_key")), field="body.note")

    # -- size ---------------------------------------------------------------- #

    case("api/imports_too_large", "An image that decodes to more than 1 MiB is a 413.",
         path="/v1/imports",
         body=import_body(data_b64=__import__("base64").b64encode(
             b"\x89PNG\r\n\x1a\n" + b"\x00" * (1024 * 1024)).decode("ascii")),
         headers=headers(SESSION_A, ctx.key("imports_too_large")), status=413,
         code="TOO_LARGE", field="data_b64", severity="high")
    case("api/imports_huge_string", "A base64 string over the 4 MiB string bound is "
         "refused before decoding.",
         path="/v1/imports", body=import_body(data_b64="A" * (4 * 1024 * 1024 + 16)),
         headers=headers(SESSION_A, ctx.key("imports_huge_string")), status=400,
         code="BAD_REQUEST", field="data_b64", severity="low",
         flaw_note="the same oversize upload is a 413 when the decoded bytes are big "
                   "but a 400 when the encoded string is long, so a client cannot "
                   "tell which bound it hit")

    # -- reviewed import ----------------------------------------------------- #

    case("api/reviewed_no_session", "A reviewed import run without a session is "
         "refused.", body=reviewed_body("imp_" + ctx.key("reviewed_no_session")),
         field="X-Solar-Session", severity="high")
    case("api/reviewed_unknown_id", "A reviewed import naming an id nobody created is "
         "a 404.", body=reviewed_body("imp_" + ctx.key("reviewed_unknown_id")),
         headers=headers(SESSION_A), status=404, code="NOT_FOUND", severity="high")

    # -- send every case ----------------------------------------------------- #

    for item in cases:
        def probe(item=item):
            answer = _send(client, item)
            body = answer.get("json") or {}
            found = envelope(answer)
            actual = {"status": answer["status"], "error": found or None,
                      "body_keys": sorted(body) if isinstance(body, dict) else None,
                      "text": None if found else (answer.get("text") or "")[:200],
                      "transport_error": answer.get("error")}
            checks = [check("status == " + str(item["status"]),
                            answer["status"] == item["status"], answer["status"])]
            if item["code"] is not None:
                checks.append(check("error.code == " + item["code"],
                                    found.get("code") == item["code"], found.get("code")))
            if item["field"] is not None:
                checks.append(check("error.field == " + item["field"],
                                    found.get("field") == item["field"],
                                    found.get("field")))
            if item["status"] == 200:
                checks.append(check("the answer is a result, not an envelope",
                                    isinstance(body, dict) and "error" not in body,
                                    sorted(body)[:6]))
            else:
                checks.append(check("the answer is the v1 envelope",
                                    isinstance(body, dict) and "error" in body,
                                    sorted(body) if isinstance(body, dict) else body))
                checks.append(check("no raw exception text leaks",
                                    "Traceback" not in json_text(answer),
                                    json_text(answer)[:160]))
            flaws = [flaw(item["flaw_note"], True)] if item["flaw_note"] else []
            return {"actual": actual, "checks": checks, "flaws": flaws}

        rec.probe(item["probe_id"], claim=item["claim"], request={
            "method": item.get("method", "POST"), "path": item["path"],
            "headers": item["headers"] or {},
            "body": "<bytes, %d bytes>" % len(item.get("raw") or b"")
            if item["body"] is RAW else item["body"]},
            expected={"status": item["status"], "error.code": item["code"],
                      "error.field": item["field"]},
            pass_condition=["status is " + str(item["status"]),
                            "the error code and field are the documented ones",
                            "no raw exception text reaches the client"],
            severity=item["severity"], run=probe, note=item["note"])


def json_text(answer) -> str:
    import json as _json

    try:
        return _json.dumps(answer.get("json"), ensure_ascii=False)
    except Exception:
        return str(answer.get("text") or "")
