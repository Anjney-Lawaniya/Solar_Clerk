"""Is the deployment the one in main, and does it have room to answer?

Two questions a judge's reload asks without meaning to. First, does the deployed
function behave like the code in this working tree? The preset run is the probe: its
clock is pinned, its weather is a replay fixture, and its run_id is a digest of the
inputs, so a stale Lambda would show up as a differing leaf, a different model_rev or a
different contract version. Second, how long does it take, against the 30 s budget the
deploy script sets on both the function and the integration? A function that needs its
whole budget loses to the gateway, and the gateway's refusal has no CORS header.

`health.build` is where a deploy normally identifies itself. Here it is the constant
`DEFAULT_BUILD`, because the deploy script never sets SOLAR_BUILD, so the wire cannot
say which commit is live. That is recorded as FLAWED, not hidden: the field exists and
answers, it just cannot identify anything.
"""

from __future__ import annotations

import re
import statistics
from pathlib import Path

from qa.harness.probe import Skip

from . import bodies, net
from .helpers import check, flaw, one_line

DEPLOY_SCRIPT = Path("scripts") / "deploy_live_aws.py"
ROUNDS = 5


def _deploy_text(ctx) -> str:
    path = Path(ctx.repo) / DEPLOY_SCRIPT
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise Skip("scripts/deploy_live_aws.py could not be read: " + str(error))


def run(ctx, rec):
    ok, reason = net.reachable()
    if not ok:
        for probe_id, claim in (
            ("s11/latency_under_budget", "A preset run answers well inside the timeout budget."),
            ("s11/budget_margin", "The function has headroom before the gateway gives up."),
            ("s11/build_identifies_commit", "health.build identifies the deployed commit."),
            ("s11/deployed_matches_main", "The deployed function behaves like the working tree."),
        ):
            rec.probe(probe_id, claim=claim, request={"url": net.API_BASE},
                      expected={"reachable": True}, pass_condition=["the endpoint answers"],
                      severity="high", run=lambda reason=reason: (_ for _ in ()).throw(Skip(reason)))
        return

    text = _deploy_text(ctx)
    match = re.search(r"TIMEOUT_S,\s*MEMORY_MB\s*=\s*(\d+),\s*(\d+)", text)
    timeout_s = int(match.group(1)) if match else None
    memory = re.search(r"MEMORY_MB\s*=\s*(\d+)", text)
    memory_mb = int(memory.group(1)) if memory else None
    function_match = re.search(r"^FUNCTION_TIMEOUT_S\s*=\s*(\d+)", text, re.M)
    integration_match = re.search(r"^INTEGRATION_TIMEOUT_MS\s*=\s*([\d_]+)", text, re.M)
    function_s = int(function_match.group(1)) if function_match else timeout_s
    timeout_s = function_s if function_s is not None else timeout_s
    integration_ms = (int(integration_match.group(1).replace("_", ""))
                      if integration_match else None)

    timings, results = [], []
    for _ in range(ROUNDS):
        answer = net.api("/v1/runs", method="POST", body=bodies.preset_body())
        timings.append(answer.elapsed_ms)
        if isinstance(answer.json, dict):
            results.append(answer.json)
    timings.sort()
    median = statistics.median(timings)
    worst = timings[-1]

    def latency():
        checks = [
            check("every round answered 200", len(results) == ROUNDS, len(results)),
            check("the slowest round is under the function timeout",
                  timeout_s is not None and worst < timeout_s * 1000,
                  {"worst_ms": worst, "timeout_ms": (timeout_s or 0) * 1000}),
            check("the slowest round is under a third of the budget, so a slow day still "
                  "answers", timeout_s is not None and worst < timeout_s * 1000 / 3,
                  {"worst_ms": worst, "third_of_budget_ms": int((timeout_s or 0) * 1000 / 3)}),
        ]
        return {"actual": {"rounds_ms": timings, "median_ms": median, "worst_ms": worst,
                           "timeout_s": timeout_s, "memory_mb": memory_mb},
                "checks": checks}

    rec.probe("s11/latency_under_budget",
              claim="A deployed preset run answers with time to spare inside the function's "
                    "own timeout, measured over five calls.",
              request={"method": "POST", "url": net.API_BASE + "/v1/runs",
                       "body": "preset delhi-fog", "rounds": ROUNDS},
              expected={"worst_ms": "< %d" % ((timeout_s or 30) * 1000 // 3)},
              pass_condition=["all five rounds answer 200",
                              "the slowest round is under a third of the budget"],
              severity="high", run=latency)

    def budget_margin():
        # The arithmetic is the observation: the integration timeout is set from the same
        # constant as the function timeout, so the gateway gives up at the instant the
        # function does and its own 504 replaces the v1 envelope.
        margin_ms = (integration_ms - function_s * 1000
                     if integration_ms is not None and function_s is not None else None)
        checks = [
            check("the deploy script states the function timeout", function_s is not None,
                  function_s),
            check("the deploy script states the integration timeout", integration_ms is not None,
                  integration_ms),
            check("the gateway outlives the function, so a ceiling is reported through the v1 "
                  "envelope", margin_ms is not None and margin_ms > 0,
                  {"function_s": function_s, "integration_ms": integration_ms,
                   "margin_ms": margin_ms}),
        ]
        return {"actual": {"function_timeout_s": function_s,
                           "integration_timeout_ms": integration_ms,
                           "margin_ms": margin_ms,
                           "source": "scripts/deploy_live_aws.py",
                           "line": "FUNCTION_TIMEOUT_S / INTEGRATION_TIMEOUT_MS"},
                "checks": checks}

    rec.probe("s11/budget_margin",
              claim="A run that takes its whole time budget still returns the v1 envelope, "
                    "because the function finishes before the integration gives up.",
              request={"file": "scripts/deploy_live_aws.py",
                       "fields": ["TIMEOUT_S", "TimeoutInMillis"]},
              expected={"function_timeout_s": "< integration_timeout_ms / 1000"},
              pass_condition=["the function timeout is strictly below the integration timeout"],
              severity="medium", run=budget_margin)

    def build_identifies():
        answer = net.api("/v1/health")
        body = answer.json if isinstance(answer.json, dict) else {}
        try:
            from backend import api as backend_api
            default_build = getattr(backend_api, "DEFAULT_BUILD", "<missing>")
        except Exception as error:
            raise Skip("backend.api could not be imported to read DEFAULT_BUILD: " + str(error))
        sets_build = "SOLAR_BUILD" in text
        checks = [
            check("health answers with a build field", isinstance(body.get("build"), str),
                  body.get("build")),
            check("the build id is not the placeholder constant",
                  body.get("build") != default_build, {"build": body.get("build"),
                                                       "DEFAULT_BUILD": default_build}),
            check("the deploy script sets SOLAR_BUILD", sets_build, sets_build),
        ]
        return {"actual": {"build": body.get("build"), "DEFAULT_BUILD": default_build,
                           "deploy_script_sets_SOLAR_BUILD": sets_build},
                "checks": checks,
                "flaws": [flaw("the deployed build id is the source constant '%s', so nothing on "
                               "the wire says which commit is live" % body.get("build"),
                               body.get("build") == default_build)]}

    rec.probe("s11/build_identifies_commit",
              claim="The deployed health document identifies the commit that is live, so a "
                    "stale deploy can be seen without reading CloudWatch.",
              request={"method": "GET", "url": net.API_BASE + "/v1/health",
                       "compare": "backend/api.py DEFAULT_BUILD and scripts/deploy_live_aws.py"},
              expected={"build": "<a commit, not DEFAULT_BUILD>"},
              pass_condition=["build differs from the placeholder constant",
                              "the deploy script sets SOLAR_BUILD"],
              severity="medium", run=build_identifies)

    def matches_main():
        from backend.contract import CONTRACT_VERSION
        try:
            from backend.solar_pv import MODEL_REV
        except Exception as error:
            raise Skip("backend.solar_pv could not be imported: " + str(error))
        if getattr(ctx, "client", None) is None:
            raise Skip("this run started no local backend, so there is no local result to "
                       "compare the deployment with")
        local = ctx.client.request("POST", "/v1/runs", bodies.preset_body())
        remote = results[0] if results else {}
        local_body = local.get("json") if isinstance(local.get("json"), dict) else {}
        checks = [
            check("the deployed model_rev equals the working tree's",
                  remote.get("model_rev") == MODEL_REV,
                  {"deployed": remote.get("model_rev"), "main": MODEL_REV}),
            check("the deployed contract version equals the working tree's",
                  remote.get("v") == CONTRACT_VERSION,
                  {"deployed": remote.get("v"), "main": CONTRACT_VERSION}),
            check("the deployed action equals the local action",
                  (remote.get("action") or {}) == (local_body.get("action") or {}),
                  {"deployed": remote.get("action"), "local": local_body.get("action")}),
            check("the deployed warnings equal the local warnings",
                  (remote.get("warnings") or []) == (local_body.get("warnings") or []),
                  {"deployed": remote.get("warnings"), "local": local_body.get("warnings")}),
        ]
        return {"actual": {"deployed_model_rev": remote.get("model_rev"),
                           "main_model_rev": MODEL_REV,
                           "deployed_v": remote.get("v"), "main_v": CONTRACT_VERSION,
                           "deployed_action": remote.get("action"),
                           "local_action": local_body.get("action"),
                           "deployed_warnings": remote.get("warnings"),
                           "local_warnings": local_body.get("warnings")},
                "checks": checks}

    rec.probe("s11/deployed_matches_main",
              claim="The deployed function runs the engine in this working tree: same model_rev, "
                    "same contract version, same action and same warnings for the pinned preset.",
              request={"method": "POST", "url": net.API_BASE + "/v1/runs", "body": "preset delhi-fog",
                       "compare": "local POST /v1/runs with the same body"},
              expected={"model_rev": "solar_pv.MODEL_REV", "v": "CONTRACT_VERSION",
                        "action": "equal", "warnings": "equal"},
              pass_condition=["model_rev matches", "v matches", "action matches",
                              "warnings match"],
              severity="critical", run=matches_main,
              note="Equality is only proven for the paths this suite exercises (the preset run "
                   "and the error routes); it is not a proof about every route.")
