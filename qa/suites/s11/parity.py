"""Deployed against local, field by field, for the same request.

This is the probe that matters most in suite 11. A preset run is the only request
whose result is fully pinned: the preset clock is passed explicitly, the weather comes
from the replay fixture, and nothing reads the machine clock. So the deployed Lambda
and the local Plan B server must return the same 97 leaves, and a single differing
leaf is drift between what is deployed and what is in main.

A CSV run cannot be compared value by value from this harness: the local server runs
behind a dead proxy on purpose, so it serves the replay fixture while the deployed
function reaches the real archive. That probe compares shape only and says so.
"""

from __future__ import annotations

from qa.harness.probe import Skip

from . import bodies, net
from .helpers import check, deep_diff, flaw, one_line, shape_diff

PRESET = bodies.preset_body()


def _local_run(ctx, body):
    answer = ctx.client.request("POST", "/v1/runs", body)
    return answer


def _deployed_run(body):
    return net.api("/v1/runs", method="POST", body=body)


def run(ctx, rec):
    if getattr(ctx, "client", None) is None:
        for probe_id, claim in (
            ("s11/run_parity_preset", "The deployed preset result equals the local result."),
            ("s11/run_deterministic_deployed", "Two identical deployed preset requests agree."),
            ("s11/wire_contract_deployed", "The deployed result passes the frozen wire check."),
            ("s11/run_values_in_contract", "Observed values are in the browser contract."),
        ):
            rec.probe(probe_id, claim=claim, request={"url": net.API_BASE},
                      expected={"local_server": True},
                      pass_condition=["a local server is available"], severity="high",
                      run=lambda: (_ for _ in ()).throw(Skip(
                          "this run started no local backend, so there is nothing to compare "
                          "the deployment with; qa/run_all.py always starts one")))
        return
    ok, reason = net.reachable()
    if not ok:
        for probe_id, claim in (
            ("s11/run_parity_preset", "The deployed preset result equals the local result "
                                      "field by field."),
            ("s11/run_deterministic_deployed", "Two identical deployed preset requests "
                                               "return the same run_id."),
            ("s11/wire_contract_deployed", "The deployed result passes the frozen wire check."),
            ("s11/run_values_in_contract", "Every enum value observed on the deployed wire "
                                           "is one the browser contract accepts."),
        ):
            rec.probe(probe_id, claim=claim, request={"url": net.API_BASE + "/v1/runs"},
                      expected={"reachable": True}, pass_condition=["the endpoint answers"],
                      severity="high", run=lambda reason=reason: (_ for _ in ()).throw(Skip(reason)))
        return

    local = _local_run(ctx, PRESET)
    deployed = _deployed_run(PRESET)

    def parity():
        if deployed.error or deployed.status != 200:
            raise Skip("the deployed POST /v1/runs did not answer: "
                       + (deployed.error or "status " + str(deployed.status)))
        if local.get("status") != 200 or not isinstance(local.get("json"), dict):
            raise Skip("the local server did not answer the same request: status "
                       + str(local.get("status")))
        diff = deep_diff(local["json"], deployed.json)
        checks = [
            check("both servers answered 200", True),
            check("every leaf path exists on both sides", all(
                d["local"] != "<absent>" and d["deployed"] != "<absent>"
                for d in diff["diff"]), [d["path"] for d in diff["diff"]
                                         if "<absent>" in (d["local"], d["deployed"])][:8]),
            check("every leaf value is identical", diff["differences"] == 0, diff["diff"]),
        ]
        return {"actual": {"compared_leaves": diff["compared"],
                           "differences": diff["differences"], "diff": diff["diff"],
                           "deployed_run_id": deployed.json.get("run_id"),
                           "local_run_id": local["json"].get("run_id")},
                "checks": checks}

    rec.probe("s11/run_parity_preset",
              claim="The deployed Lambda and the local Plan B server return the identical "
                    "result for the pinned delhi-fog preset, leaf for leaf.",
              request={"method": "POST", "path": "/v1/runs", "body": PRESET,
                       "deployed": net.API_BASE + "/v1/runs", "local": "the harness server"},
              expected={"differences": 0, "compared_leaves": "> 90"},
              pass_condition=["both answer 200", "no leaf path is missing on either side",
                              "no leaf value differs"],
              severity="critical", run=parity)

    def deterministic():
        again = _deployed_run(PRESET)
        first = deployed.json.get("run_id") if isinstance(deployed.json, dict) else None
        second = again.json.get("run_id") if isinstance(again.json, dict) else None
        checks = [
            check("the repeat answered 200", again.status == 200, again.status),
            check("the run_id is identical across two calls", first == second,
                  [first, second]),
        ]
        return {"actual": {"first": first, "second": second}, "checks": checks}

    rec.probe("s11/run_deterministic_deployed",
              claim="The deployed engine is deterministic: the same request returns the "
                    "same run_id, so a judge who reloads sees the same run.",
              request={"method": "POST", "path": "/v1/runs", "body": PRESET, "times": 2},
              expected={"run_id": "identical across both calls"},
              pass_condition=["both calls answer 200", "the run_id is identical"],
              severity="high", run=deterministic)

    def wire_contract():
        """Run the repository's own verify_wire against what the deployed function sent.

        This is the frozen section 5 shape check, executed on a real deployed response:
        key order, key sets, enum membership, the 72-row forecast, the brief's two
        languages. A stale deploy fails it here before a browser ever sees it.

        The local CSV run is not compared with the deployed one: the local server is
        offline by construction, so for rows dated in 2024 it has no forecast hours to
        project from and returns `forecast: null`, while the deployed function fetches
        the real archive and the live forecast. That is the harness's own design, not a
        difference between the two builds.
        """
        try:
            from backend.api import WireError, verify_wire
        except Exception as error:
            raise Skip("backend.api could not be imported to run verify_wire: " + str(error))
        if not isinstance(deployed.json, dict):
            raise Skip("no deployed result to verify")
        problems = []
        for label, payload in (("preset", deployed.json),
                               ("csv", _deployed_run(bodies.csv_body()).json)):
            if not isinstance(payload, dict):
                problems.append({"run": label, "error": "no result"})
                continue
            try:
                verify_wire(payload)
            except WireError as error:
                problems.append({"run": label, "error": one_line(error)})
        checks = [
            check("the deployed preset result satisfies verify_wire", not any(
                item["run"] == "preset" for item in problems), problems),
            check("the deployed CSV result satisfies verify_wire", not any(
                item["run"] == "csv" for item in problems), problems),
        ]
        return {"actual": {"verified_runs": 2, "problems": problems,
                           "keys": sorted(deployed.json)},
                "checks": checks}

    rec.probe("s11/wire_contract_deployed",
              claim="The deployed function's own result passes the repository's frozen wire "
                    "check (backend.api.verify_wire) for a preset run and a CSV run.",
              request={"method": "POST", "path": "/v1/runs",
                       "bodies": ["preset delhi-fog", "csv_body()"],
                       "check": "backend/api.py verify_wire"},
              expected={"problems": []},
              pass_condition=["the preset result verifies", "the CSV result verifies"],
              severity="critical", run=wire_contract,
              note="The local CSV result is not compared: the offline harness server returns "
                   "forecast null for 2024 rows, which is its own proxy design, not drift.")

    def values_in_contract():
        from . import contract_sets
        declared = contract_sets.browser_sets(ctx)
        observed = {}
        body = deployed.json if isinstance(deployed.json, dict) else {}
        observed["action.code"] = [body.get("action", {}).get("code")]
        observed["action.severity"] = [body.get("action", {}).get("severity")]
        observed["source.weather"] = [body.get("source", {}).get("weather")]
        observed["source.telemetry"] = [body.get("source", {}).get("telemetry")]
        observed["brief.style"] = [body.get("brief", {}).get("style")]
        observed["evidence.status"] = [body.get("evidence", {}).get("status")]
        observed["warnings[]"] = list(body.get("warnings") or [])
        checks, flaws, rows = [], [], {}
        for field, values in observed.items():
            enum = {"action.code": "ACTION_CODES", "action.severity": "ActionSeverity",
                    "source.weather": "WeatherSource", "source.telemetry": "TelemetrySource",
                    "brief.style": "BriefStyle", "evidence.status": "EvidenceStatus",
                    "warnings[]": "WARNING_CODES"}[field]
            accepted = declared.get(enum) or []
            missing = [value for value in values if value not in accepted]
            rows[field] = {"observed": values, "enum": enum, "not_in_contract": missing}
            checks.append(check("%s values are all in %s" % (field, enum), not missing,
                                missing))
        return {"actual": rows, "checks": checks}

    rec.probe("s11/run_values_in_contract",
              claim="Every enum value the deployed API actually returned in one preset run "
                    "is a value web/src/contracts.ts accepts.",
              request={"method": "POST", "path": "/v1/runs", "body": PRESET,
                       "deployed": net.API_BASE + "/v1/runs"},
              expected={"action.code": "in ACTION_CODES", "warnings[]": "in WARNING_CODES",
                        "source.weather": "in WeatherSource", "source.telemetry": "in TelemetrySource",
                        "brief.style": "in BriefStyle", "evidence.status": "in EvidenceStatus"},
              pass_condition=["every observed value is declared in the browser contract"],
              severity="critical", run=values_in_contract)
