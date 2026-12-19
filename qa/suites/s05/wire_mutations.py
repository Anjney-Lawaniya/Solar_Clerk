"""Suite 5, part B: one wire field at a time, then the body as a whole.

The baseline is the real answer to a `delhi-fog` preset run, taken from the backend
this run started (or from the frozen replay the build ships when the backend did not
answer). Every mutation is applied to a deep copy of it, so each probe's input is the
baseline plus exactly one change.

Two rules this part keeps:

* every field in `qa/fixtures/s05/wire_fields.json` gets one probe per applicable
  mutation, and the inventory is checked against both the live baseline and the
  RunResult interface in contracts.ts, so a field added to the wire without a probe
  is a FAIL here rather than a silent gap;
* every enum value the contract lists gets a probe that requires its documented
  label, so the eight action codes, three severities, three weather sources, three
  telemetry sources, two brief styles, three evidence statuses and twelve warning
  codes are all exercised rather than sampled.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from qa.harness.contracts_ts import Contracts

from .browser import (RigError, Spec, apply_mutation, check, flaw, judge, load_json)

FIELDS = Path(__file__).resolve().parents[2] / "fixtures" / "s05" / "wire_fields.json"
ENUMS = Path(__file__).resolve().parents[2] / "fixtures" / "s05" / "enums.json"

# The request the baseline answer came from. The page sends the same shape, with the
# tariff from the Start panel.
BASELINE_REQUEST = {"v": 1, "source": {"kind": "preset", "preset_id": "delhi-fog"},
                    "save_evidence": False, "tariff_inr_kwh": 8}


def slug(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", path).strip("_")


def leaf_paths(body) -> set:
    """Every leaf path in a result, with row arrays walked at their first and last row."""
    found = set()

    def walk(value, path):
        if isinstance(value, dict):
            if path and not (path.endswith("[0]") or path.endswith("[-1]")):
                found.add(path)
            for key, inner in value.items():
                walk(inner, (path + "." + key) if path else key)
        elif isinstance(value, list):
            if path in ("history_days", "forecast") and value:
                found.add(path)
                walk(value[0], path + "[0]")
                walk(value[-1], path + "[-1]")
            else:
                found.add(path)
        else:
            found.add(path)

    walk(body, "")
    return found


def baseline_body(ctx) -> tuple:
    """The real preset answer, or the frozen replay the build ships. (body, source)."""
    answer = ctx.client.request("POST", "/v1/runs", BASELINE_REQUEST)
    body = answer.get("json")
    if answer.get("status") == 200 and isinstance(body, dict) and body.get("v") == 1:
        return body, "live backend on port " + str(ctx.client.port)
    replay = Path(ctx.repo) / "web" / "public" / "replay.json"
    if replay.exists():
        return json.loads(replay.read_text(encoding="utf-8")), \
            "web/public/replay.json (the backend did not answer: HTTP " \
            + str(answer.get("status")) + ")"
    raise RigError("no baseline result: the backend did not answer and the build "
                   "carries no replay.json")


def specs(ctx, rig, baseline):
    doc = load_json(FIELDS)
    enums = load_json(ENUMS)["enums"]
    holder = {"session": None}

    def session():
        current = holder["session"]
        if current is not None:
            try:
                current.page.evaluate("() => 1")
                return current
            except Exception:
                try:
                    current.close()
                except Exception:
                    pass
                holder["session"] = None
        current = rig.page().open()
        holder["session"] = current
        return current

    def render(body, current):
        current.wire.reset(body)
        current.clear()
        return current.trigger()

    out = []

    # ------------------------------------------------------------------ #
    # the baseline itself
    # ------------------------------------------------------------------ #

    def baseline_renders():
        current = rig.page().open()
        try:
            outcome = judge(current)
            state = current.render_state()
            checks = list(outcome["checks"])
            checks += [
                check("the action label is the one the baseline action code maps to",
                      state["headline_code"] == "Pre-charge advised", state["headline_code"]),
                check("three measured days are in the ledger", state["history_rows"] == 3,
                      state["history_rows"]),
                check("the chart drew its series", state["chart_series"] >= 3,
                      state["chart_series"]),
                check("the print root holds one sheet", state["print_children"] == 1,
                      state["print_children"]),
                check("the weather badge reads Replay", state["prov_weather"] == "Replay",
                      state["prov_weather"]),
            ]
            return {"actual": {"scan": outcome["actual"]["scan"],
                               "state": outcome["actual"]["state"]},
                    "checks": checks, "flaws": outcome["flaws"]}
        finally:
            current.close()

    out.append(Spec(
        "wire/baseline_renders",
        "The untouched baseline result renders all six sections with no console "
        "error, no undefined, no NaN, and the values the wire carried.",
        {"body": "POST /v1/runs delhi-fog", "baseline_source": baseline},
        {"headline": "Pre-charge advised", "history_rows": 3, "chart_series": ">=3",
         "console_errors": 0, "undefined_hits": 0, "nan_hits": 0},
        ["no console error", "no undefined and no NaN", "all six sections render",
         "the ledger, the chart and the sheet carry the baseline values"],
        "critical", baseline_renders))

    def inventory_covers_the_wire():
        documented = {field["path"] for field in doc["fields"]}
        live = leaf_paths(baseline)
        return {
            "actual": {"documented": len(documented), "on_the_wire": len(live),
                       "undocumented": sorted(live - documented),
                       "documented_but_absent": sorted(documented - live)},
            "checks": [
                check("every key the wire carries is documented", live - documented == set(),
                      sorted(live - documented)),
                check("every documented key is on the wire", documented - live == set(),
                      sorted(documented - live)),
            ],
        }

    out.append(Spec(
        "wire/inventory_matches_the_wire",
        "The field inventory in qa/fixtures/s05/wire_fields.json is exactly the set "
        "of leaf keys the baseline result carries, so no wire field is left untested.",
        {"baseline_keys": "walked from the baseline result",
         "fixture": "qa/fixtures/s05/wire_fields.json"},
        {"undocumented": [], "documented_but_absent": []},
        ["no key on the wire is missing from the inventory",
         "no inventory path is missing from the wire"],
        "high", inventory_covers_the_wire))

    def inventory_matches_contract_ts():
        path = Path(ctx.repo) / "web" / "src" / "contracts.ts"
        contracts = Contracts(path)
        declared = contracts.fields("RunResult")
        documented = [field["path"] for field in doc["fields"] if "." not in field["path"]]
        return {
            "actual": {"contracts_ts": declared, "inventory": documented},
            "checks": [
                check("the inventory's top level is the RunResult interface",
                      sorted(documented) == sorted(declared),
                      {"only_in_contracts": sorted(set(declared) - set(documented)),
                       "only_in_inventory": sorted(set(documented) - set(declared))}),
            ],
        }

    out.append(Spec(
        "wire/inventory_matches_contract_ts",
        "The inventory's top-level fields are exactly the fields of the RunResult "
        "interface in web/src/contracts.ts.",
        {"file": "web/src/contracts.ts", "interface": "RunResult"},
        {"top_level": "identical sets"},
        ["the two field lists are the same set"],
        "high", inventory_matches_contract_ts))

    # ------------------------------------------------------------------ #
    # one field at a time
    # ------------------------------------------------------------------ #

    for field in doc["fields"]:
        path = field["path"]
        for op in field["ops"]:
            def build(path=path, op=op):
                def probe():
                    current = session()
                    body = apply_mutation(baseline, path, op)
                    if op == "nan_token":
                        current.wire.mode = "raw"
                        current.wire.raw = json.dumps(body, allow_nan=True)
                        current.clear()
                        current.trigger()
                    else:
                        render(body, current)
                    outcome = judge(current)
                    outcome["actual"]["rendered_value"] = _peek(current, path)
                    return outcome
                return probe

            out.append(Spec(
                "wire/%s__%s" % (slug(path), op),
                "A %s in %s leaves every section rendered, prints no undefined and no "
                "NaN, and raises no console error." % (op.replace("_", " "), path),
                {"mutation": {"path": path, "op": op},
                 "baseline": "POST /v1/runs delhi-fog"},
                {"sections": "all six render", "undefined_hits": 0, "nan_hits": 0,
                 "console_errors": 0},
                ["no console error and no uncaught error",
                 "no undefined and no NaN reaches the DOM or an SVG coordinate",
                 "all six sections still render"],
                field["severity"], build()))

    # ------------------------------------------------------------------ #
    # every enum value
    # ------------------------------------------------------------------ #

    for path, table in enums.items():
        for value, expected in table["values"].items():
            def build(path=path, value=value, expected=expected, table=table):
                def probe():
                    current = session()
                    body = apply_mutation(baseline, path, "unknown_enum")
                    body = _set_path(body, path, [value] if path == "warnings" else value)
                    render(body, current)
                    outcome = judge(current)
                    state = current.render_state()
                    element = table["element"]
                    if path == "warnings":
                        chips = state["warning_chips"]
                        checks = [check("one chip carries the code and its sentence",
                                        len(chips) == 1 and value in chips[0]
                                        and expected in chips[0], chips)]
                    elif element is None:
                        before = _baseline_identity(rig)
                        after = _identity(current)
                        checks = [check("the value changes nothing a reader sees",
                                        after == before,
                                        {"before": before, "after": after})]
                    else:
                        seen = state[_state_key(element)]
                        checks = [check("%s reads %r" % (element, expected),
                                        seen == expected, seen)]
                    outcome["checks"] = outcome["checks"] + checks
                    return outcome
                return probe

            out.append(Spec(
                "wire/enum_%s__%s" % (slug(path), slug(value)),
                "The enum value %s for %s renders its documented label, with every "
                "section intact." % (value, path),
                {"mutation": {"path": path, "value": value}},
                {"rendered": expected if expected is not None else "unchanged"},
                ["the documented label is shown",
                 "no console error, no undefined, no NaN",
                 "all six sections still render"],
                "high", build()))

    # ------------------------------------------------------------------ #
    # the body as a whole, and the array bounds
    # ------------------------------------------------------------------ #

    def body_case(probe_id, claim, mutation, expected, severity="high", check_fn=None,
                  mode="json", raw="", status=200):
        def probe():
            current = session()
            if mode == "raw":
                current.wire.mode = "raw"
                current.wire.raw = raw
                current.wire.status = status
                current.clear()
                current.trigger()
            else:
                render(mutation(baseline) if callable(mutation) else mutation, current)
            outcome = judge(current)
            if check_fn is not None:
                outcome["checks"] = outcome["checks"] + check_fn(current)
            return outcome

        out.append(Spec(probe_id, claim, {"body": probe_id}, expected,
                        ["the page states the problem and keeps the last good render",
                         "no console error, no undefined, no NaN",
                         "all six sections still render"], severity, probe))

    body_case("wire/body_not_json",
              "A body that is not JSON is refused in the status line and the previous "
              "result stays on the screen.",
              None, {"run_status": "contains UNAVAILABLE", "sections": "all six render"},
              "high", _status_checks, mode="raw", raw="<html>not json</html>")

    body_case("wire/body_nan_token",
              "A JSON body carrying the bare NaN token is refused, and no NaN reaches "
              "the page.",
              None, {"run_status": "contains UNAVAILABLE", "nan_hits": 0},
              "high", _status_checks, mode="raw",
              raw=json.dumps(_nan_body(baseline), allow_nan=True))

    body_case("wire/body_null",
              "A JSON null body is refused in the status line, not rendered.",
              lambda base: None, {"run_status": "contains UNAVAILABLE"}, "high",
              _status_checks)

    body_case("wire/body_array",
              "A JSON array body is refused in the status line, not rendered.",
              lambda base: [], {"run_status": "contains UNAVAILABLE"}, "high",
              _status_checks)

    body_case("wire/body_empty_object",
              "An empty object body is refused because it is not contract v1.",
              lambda base: {}, {"run_status": "contains UNAVAILABLE"}, "high",
              _status_checks)

    body_case("wire/http_500_envelope",
              "An HTTP 500 carrying the v1 error envelope is reported with the code the "
              "envelope names, and the last good result stays.",
              lambda base: base, {"run_status": "contains LIMIT"}, "high",
              _status_checks, mode="raw", status=500,
              raw=json.dumps({"v": 1, "error": {"code": "LIMIT", "field": None,
                                                "message": "daily budget exhausted"}}))

    body_case("wire/http_503_html",
              "An HTTP 503 with an HTML body is reported as an HTTP failure, not as a "
              "missing API.",
              lambda base: base, {"run_status": "contains HTTP 503"}, "medium",
              _status_checks, mode="raw", status=503, raw="<html>unavailable</html>")

    body_case("wire/http_204_empty",
              "An HTTP 204 with an empty body is refused as a non-object answer.",
              lambda base: base, {"run_status": "contains UNAVAILABLE"}, "medium",
              _status_checks, mode="raw", status=204, raw="")

    def forecast_null():
        current = session()
        body = json.loads(json.dumps(baseline))
        body["forecast"] = None
        render(body, current)
        outcome = judge(current)
        state = current.render_state()
        outcome["checks"].append(
            check("the chart says there is no forecast instead of drawing nothing",
                  any("No 72-hour forecast" in item for item in state["chart_axis_text"]),
                  state["chart_axis_text"]))
        outcome["checks"].append(
            check("the chart description says why", "no 72-hour forecast" in
                  state["chart_desc"], state["chart_desc"]))
        return outcome

    out.append(Spec(
        "wire/forecast_null",
        "A null forecast draws no series, says so in the chart and in its description, "
        "and leaves every section rendered.",
        {"mutation": {"path": "forecast", "op": "null"}},
        {"chart_axis": "No 72-hour forecast in this run.", "sections": "all six render"},
        ["the chart states there is no forecast", "no console error, no undefined, no NaN"],
        "high", forecast_null))

    def forecast_wrong_length(count):
        def probe():
            current = session()
            body = json.loads(json.dumps(baseline))
            rows = body["forecast"]
            body["forecast"] = [json.loads(json.dumps(rows[index % len(rows)]))
                                for index in range(count)]
            render(body, current)
            outcome = judge(current)
            outcome["checks"] = outcome["checks"] + _status_checks(current)
            return outcome
        return probe

    out.append(Spec(
        "wire/forecast_0_rows",
        "A forecast array with no rows is refused, because a present forecast must be "
        "exactly 72 rows.",
        {"mutation": {"path": "forecast", "length": 0}},
        {"run_status": "contains UNAVAILABLE", "sections": "all six render"},
        ["the refusal is stated", "no console error, no undefined, no NaN"],
        "high", forecast_wrong_length(0)))

    out.append(Spec(
        "wire/forecast_10000_rows",
        "A forecast of 10000 rows is refused rather than drawn, because a present "
        "forecast must be exactly 72 rows.",
        {"mutation": {"path": "forecast", "length": 10000}},
        {"run_status": "contains UNAVAILABLE", "sections": "all six render"},
        ["the refusal is stated", "no console error, no undefined, no NaN"],
        "high", forecast_wrong_length(10000)))

    def history_rows(count):
        def probe():
            current = session()
            body = json.loads(json.dumps(baseline))
            template = body["history_days"][0]
            body["history_days"] = [dict(template) for _ in range(count)]
            started = time.monotonic()
            render(body, current)
            elapsed = time.monotonic() - started
            outcome = judge(current)
            state = current.render_state()
            outcome["checks"].append(
                check("the ledger carries one row per wire row",
                      state["history_rows"] == max(count, 1), state["history_rows"]))
            outcome["actual"]["render_ms"] = int(elapsed * 1000)
            if elapsed > 5.0:
                outcome["flaws"].append(
                    flaw("the ledger took %.1fs to render %d rows" % (elapsed, count), True))
            return outcome
        return probe

    out.append(Spec(
        "wire/history_days_10000_rows",
        "A 10000-row history_days array renders one ledger row per wire row with no "
        "console error, no undefined and no NaN.",
        {"mutation": {"path": "history_days", "length": 10000}},
        {"history_rows": 10000, "console_errors": 0},
        ["the ledger has 10000 rows", "no console error, no undefined, no NaN",
         "all six sections render"],
        "high", history_rows(10000)))

    out.append(Spec(
        "wire/history_days_empty",
        "An empty history_days array renders the empty ledger and the empty waterfall "
        "sentence instead of a blank panel.",
        {"mutation": {"path": "history_days", "op": "empty_array"}},
        {"waterfall": "This run has no measured days", "ledger": "no measured days"},
        ["both panels state there are no measured days",
         "no console error, no undefined, no NaN"],
        "high", history_rows(0)))

    def warnings_case(codes):
        count = len(codes)
        def probe():
            current = session()
            body = json.loads(json.dumps(baseline))
            body["warnings"] = list(codes)
            render(body, current)
            outcome = judge(current)
            state = current.render_state()
            outcome["checks"].append(
                check("one chip per warning", len(state["warning_chips"]) == count,
                      len(state["warning_chips"])))
            return outcome
        return probe

    out.append(Spec(
        "wire/warnings_100",
        "A hundred warning codes render a hundred chips with no console error.",
        {"mutation": {"path": "warnings", "length": 100}},
        {"warning_chips": 100},
        ["one chip per warning", "no console error, no undefined, no NaN"],
        "medium", warnings_case(["REPLAY"] * 100)))

    out.append(Spec(
        "wire/warnings_unknown_code",
        "An unknown warning code is printed as a chip with an empty sentence rather "
        "than throwing, and nothing else changes.",
        {"mutation": {"path": "warnings", "value": ["NOT_A_REAL_VALUE"]}},
        {"warning_chips": 1},
        ["the page still renders every section", "no console error, no undefined, no NaN"],
        "high", warnings_case(["NOT_A_REAL_VALUE"])))

    def huge_number_formatting():
        current = session()
        body = apply_mutation(baseline, "history_days[0].obs_kwh", "huge")
        render(body, current)
        outcome = judge(current)
        cell = current.page.evaluate(
            "() => { const row = document.querySelector('#history-rows tr');"
            " return row === null ? null : row.children[1].textContent.trim(); }")
        outcome["actual"]["ledger_cell"] = cell
        outcome["checks"].append(
            check("the huge value renders as a number, not NaN or undefined",
                  cell is not None and "NaN" not in cell and "undefined" not in cell, cell))
        if cell is not None and "e+" in cell.lower():
            outcome["flaws"].append(
                flaw("a finite but huge reading is printed as " + repr(cell)
                     + ", which a reader cannot use", True))
        return outcome

    out.append(Spec(
        "wire/huge_number_formatting",
        "A finite but huge reading (1e308) is formatted by the ledger's number "
        "formatter rather than rejected, and the result is readable.",
        {"mutation": {"path": "history_days[0].obs_kwh", "op": "huge"}},
        {"ledger_cell": "a readable kWh figure"},
        ["the value renders without NaN or undefined", "the figure is readable"],
        "medium", huge_number_formatting))

    return out


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

_STATE_KEYS = {"prov-weather": "prov_weather", "prov-telemetry": "prov_telemetry",
               "headline-code": "headline_code", "headline-severity": "headline_severity"}


def _state_key(element):
    return _STATE_KEYS[element]


def _set_path(body, path, value):
    document = json.loads(json.dumps(body))
    parts = path.replace("[", ".[").split(".")
    target = document
    for part in parts[:-1]:
        target = target[int(part[1:-1])] if part.startswith("[") else target[part]
    last = parts[-1]
    if last.startswith("["):
        target[int(last[1:-1])] = value
    else:
        target[last] = value
    return document


def _peek(session, path):
    """What the page shows for a mutated field, for the evidence line."""
    state = session.render_state()
    mapping = {"brief.en": "brief_en", "brief.hi": "brief_hi",
               "action.code": "headline_code", "action.severity": "headline_severity",
               "source.weather": "prov_weather", "source.telemetry": "prov_telemetry",
               "backup.from": "backup_window", "backup.until": "backup_window",
               "wash.wash_at": "wash_at", "shift.start": "shift_window",
               "shift.end": "shift_window", "as_of": "run_caption",
               "run_id": "run_caption"}
    key = mapping.get(path)
    if key is None:
        return None
    return state.get(key)


def _status_checks(session):
    state = session.render_state()
    status = state["run_status"] or ""
    return [check("the status line states what went wrong",
                  status != "" and status != "No run loaded yet.", status)]


def _nan_body(body):
    document = json.loads(json.dumps(body))
    document["history_days"][0]["obs_kwh"] = float("nan")
    return document


IDENTITY_KEYS = ("headline_code", "headline_severity", "brief_en", "brief_hi",
                 "sheet_action", "backup_window", "prov_weather", "prov_telemetry",
                 "run_caption", "chart_series")


def _identity(session) -> dict:
    """The rendered facts a value with no label must leave exactly as they were."""
    state = session.render_state()
    return {key: state.get(key) for key in IDENTITY_KEYS}


def _baseline_identity(rig) -> dict:
    cached = getattr(rig, "_baseline_identity", None)
    if cached is not None:
        return cached
    session = rig.page().open()
    try:
        identity = _identity(session)
    finally:
        session.close()
    rig._baseline_identity = identity
    return identity
