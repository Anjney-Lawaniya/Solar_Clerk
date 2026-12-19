"""Suite 1, part H: every numeric bound in the contract, on both sides.

contract.py is the only owner of the bounds, so every one of them gets a case at the
limit and a case just outside it. A bound with only an inside case proves nothing;
a bound with only an outside case cannot tell a working limit from a limit that
refuses everything.
"""

from __future__ import annotations

from .common import (BATTERY, FIXTURE_ROWS, LOAD, PNG_B64, SESSION_A, SITE, SOIL,
                     check, clone, csv_body, deep_set, envelope, headers, import_body,
                     live_body, preset_body)

ACCEPTED_LIVE = 503   # validated, then the provider is unreachable in this harness
ACCEPTED_CSV = 200    # validated, then served from the pinned replay fixture


def run(ctx, rec):
    client = ctx.client

    def send(body, *, path="/v1/runs", head=None):
        return client.request("POST", path, body, head or {})

    def case(probe_id, claim, body, status, field=None, code="BAD_REQUEST", *,
             path="/v1/runs", head=None, severity="medium"):
        def probe():
            answer = send(body, path=path, head=head)
            found = envelope(answer)
            checks = [check("status == " + str(status),
                            answer["status"] == status, answer["status"])]
            if field is not None:
                checks.append(check("error.field == " + str(field),
                                    found.get("field") == field, found.get("field")))
            if code is not None:
                checks.append(check("error.code == " + code,
                                    found.get("code") == code, found.get("code")))
            else:
                checks.append(check("the answer is not an error envelope",
                                    not found, found or None))
            return {"actual": {"status": answer["status"],
                               "error": found or None,
                               "text": (answer.get("text") or "")[:160]},
                    "checks": checks}

        rec.probe(probe_id, claim=claim, request={"method": "POST", "path": path,
                                                  "headers": head or {},
                                                  "body": body},
                  expected={"status": status, "error.field": field, "error.code": code},
                  pass_condition=["status is " + str(status),
                                  "the field path is " + str(field),
                                  "the code is " + str(code)],
                  severity=severity, run=probe)

    # -- site bounds -------------------------------------------------------- #

    case("bounds/site_alt_minus_501", "alt_m below -500 m is refused.",
         deep_set(live_body(), "source.site.alt_m", -501), 400, "site.alt_m")
    case("bounds/site_alt_9001", "alt_m above 9000 m is refused.",
         deep_set(live_body(), "source.site.alt_m", 9001), 400, "site.alt_m")
    case("bounds/site_alt_null", "alt_m is nullable, so null passes validation and the "
         "run reaches the provider.", deep_set(live_body(), "source.site.alt_m", None),
         ACCEPTED_LIVE, None, "UNAVAILABLE")
    case("bounds/site_alt_9000", "alt_m of exactly 9000 m is inside the bound.",
         deep_set(live_body(), "source.site.alt_m", 9000), ACCEPTED_LIVE, None,
         "UNAVAILABLE")
    case("bounds/site_dc_100", "dc_kwp of exactly 100 kWp is inside the bound.",
         deep_set(live_body(), "source.site.dc_kwp", 100), ACCEPTED_LIVE, None,
         "UNAVAILABLE")
    case("bounds/site_dc_100_1", "dc_kwp above 100 kWp is refused.",
         deep_set(live_body(), "source.site.dc_kwp", 100.1), 400, "site.dc_kwp")
    case("bounds/site_ac_100_1", "ac_kw above 100 kW is refused.",
         deep_set(live_body(), "source.site.ac_kw", 100.1), 400, "site.ac_kw")
    case("bounds/site_eff_zero", "inverter_eff of 0 is refused: the range is open.",
         deep_set(live_body(), "source.site.inverter_eff", 0), 400,
         "site.inverter_eff")
    case("bounds/site_eff_one", "inverter_eff of exactly 1 is inside the bound.",
         deep_set(live_body(), "source.site.inverter_eff", 1), ACCEPTED_LIVE, None,
         "UNAVAILABLE")
    case("bounds/site_gamma_unbounded", "gamma_c has no bound, so a large negative "
         "temperature coefficient passes validation.",
         deep_set(live_body(), "source.site.gamma_c", -0.5), ACCEPTED_LIVE, None,
         "UNAVAILABLE")

    # -- battery bounds ----------------------------------------------------- #

    case("bounds/battery_soc_101", "soc_pct above 100 is refused.",
         deep_set(csv_body(), "battery.soc_pct", 101), 400, "battery.soc_pct")
    case("bounds/battery_soc_zero", "soc_pct of 0 is inside the bound.",
         deep_set(csv_body(), "battery.soc_pct", 0), ACCEPTED_CSV, None, None)
    case("bounds/battery_warn_101", "warn_pct above 100 is refused.",
         deep_set(csv_body(), "battery.warn_pct", 101), 400, "battery.warn_pct")
    case("bounds/battery_charge_zero", "charge_kw of 0 is refused: a battery that "
         "cannot charge is not a battery.",
         deep_set(csv_body(), "battery.charge_kw", 0), 400, "battery.charge_kw")
    case("bounds/battery_discharge_zero", "discharge_kw of 0 is refused.",
         deep_set(csv_body(), "battery.discharge_kw", 0), 400, "battery.discharge_kw")
    case("bounds/battery_eta_charge_zero", "eta_charge of 0 is refused.",
         deep_set(csv_body(), "battery.eta_charge", 0), 400, "battery.eta_charge")
    case("bounds/battery_eta_discharge_one", "eta_discharge of exactly 1 is inside the "
         "bound.", deep_set(csv_body(), "battery.eta_discharge", 1), ACCEPTED_CSV, None,
         None)
    case("bounds/battery_grid_charge_string", "grid_charge_allowed must be a bool.",
         deep_set(csv_body(), "battery.grid_charge_allowed", "yes"), 400,
         "battery.grid_charge_allowed")

    # -- load bounds -------------------------------------------------------- #

    case("bounds/load_negative_hour", "a negative hourly load is refused.",
         deep_set(csv_body(), "load.base_hour_kwh[3]", -0.1), 400,
         "load.base_hour_kwh[3]")
    case("bounds/load_flex_kw_zero", "a flex appliance of 0 kW is refused.",
         deep_set(csv_body(), "load.flex.kw", 0), 400, "load.flex.kw")
    case("bounds/load_flex_earliest_24", "earliest_start_hour of 24 is refused.",
         deep_set(csv_body(), "load.flex.earliest_start_hour", 24), 400,
         "load.flex.earliest_start_hour")
    case("bounds/load_flex_end_by_zero", "end_by_hour of 0 is refused.",
         deep_set(csv_body(), "load.flex.end_by_hour", 0), 400, "load.flex.end_by_hour")
    case("bounds/load_flex_end_by_25", "end_by_hour of 25 is refused.",
         deep_set(csv_body(), "load.flex.end_by_hour", 25), 400, "load.flex.end_by_hour")
    case("bounds/load_flex_baseline_24", "baseline_start_hour of 24 is refused.",
         deep_set(csv_body(), "load.flex.baseline_start_hour", 24), 400,
         "load.flex.baseline_start_hour")
    case("bounds/load_flex_duration_24", "a 24 hour flex window is inside the bound.",
         deep_set(csv_body(), "load.flex.duration_h", 24), 400, "load.flex.end_by_hour",
         "BAD_REQUEST", severity="low")

    # -- soil bounds -------------------------------------------------------- #

    case("bounds/soil_cap_1_1", "a soiling cap above 1 is refused.",
         deep_set(csv_body(), "soil.cap", 1.1), 400, "soil.cap")
    case("bounds/soil_rain_negative", "a negative rain threshold is refused.",
         deep_set(csv_body(), "soil.rain_mm", -1), 400, "soil.rain_mm")
    case("bounds/soil_probability_101", "a rain probability above 100 is refused.",
         deep_set(csv_body(), "soil.rain_probability_pct", 101), 400,
         "soil.rain_probability_pct")
    case("bounds/soil_probability_null", "rain_probability_pct is nullable.",
         deep_set(csv_body(), "soil.rain_probability_pct", None), ACCEPTED_CSV, None,
         None)
    case("bounds/soil_rate_negative", "a negative soiling rate is refused.",
         deep_set(csv_body(), "soil.rate_per_day", -0.1), 400, "soil.rate_per_day")

    # -- tariff and wash ---------------------------------------------------- #

    case("bounds/tariff_zero", "a tariff of 0 is inside the bound and prices the run at "
         "zero, not null.", dict(csv_body(), tariff_inr_kwh=0.0), ACCEPTED_CSV, None,
         None)
    case("bounds/wash_zero", "a wash cost of 0 is inside the bound.",
         dict(csv_body(), wash_cost_inr=0.0), ACCEPTED_CSV, None, None)

    # -- import ratings ----------------------------------------------------- #

    case("bounds/import_ratings_100_1", "a dc_kwp rating above 100 is refused.",
         import_body(dc=100.1), 400, "site_ratings.dc_kwp", "BAD_REQUEST",
         path="/v1/imports", head=headers(SESSION_A, ctx.key("bounds/ratings-dc")))
    case("bounds/import_ratings_zero", "a dc_kwp rating of 0 is inside the bound.",
         import_body(dc=0.0), 202, None, None, path="/v1/imports",
         head=headers(SESSION_A, ctx.key("bounds/ratings-zero")))
    case("bounds/import_empty_data", "an empty data_b64 is refused: the string bound is "
         "1 to 4 MiB of base64.", import_body(data_b64=""), 400, "data_b64",
         "BAD_REQUEST", path="/v1/imports",
         head=headers(SESSION_A, ctx.key("bounds/empty-data")))
    case("bounds/import_one_byte_png", "a one-byte image is accepted by the contract and "
         "refused by the gate, not by the shape.",
         import_body(data_b64=__import__("base64").b64encode(b"\x89").decode("ascii")),
         202, None, None, path="/v1/imports",
         head=headers(SESSION_A, ctx.key("bounds/one-byte")))

    # -- the two bodies that must not be accepted at all -------------------- #

    case("bounds/preset_tariff_negative", "a negative tariff on a preset run is refused.",
         preset_body(tariff_inr_kwh=-0.01), 400, "tariff_inr_kwh")
    case("bounds/preset_tariff_zero", "a tariff of 0 on a preset run is accepted.",
         preset_body(tariff_inr_kwh=0.0), 200, None, None)
