"""Reachability first, then the health document the judge page reads on load.

`GET /v1/health` is the one route the browser calls before anything else, and its
flags decide what the page offers: with `workflow_enabled` true the import path is a
Step Functions execution, with `ai_enabled` false the screenshot path can only refuse
with AI_UNAVAILABLE. Every later part of this suite reads those flags rather than
assuming them.
"""

from __future__ import annotations

from qa.harness.probe import Skip

from . import net
from .helpers import check, flaw, one_line

HEALTH_KEYS = ["v", "ok", "build", "ai_enabled", "workflow_enabled", "evidence_enabled"]


def run(ctx, rec):
    ok, reason = net.reachable()
    if not ok:
        for probe_id, claim in (
            ("s11/health_200", "The deployed API answers GET /v1/health with 200 and the "
                               "six documented fields."),
            ("s11/health_flags_boolean", "The three health flags are JSON booleans, not "
                                         "strings or numbers."),
            ("s11/health_build_present", "The health document carries a non-empty build id."),
        ):
            rec.probe(probe_id, claim=claim, request={"method": "GET", "url": net.API_BASE + "/v1/health"},
                      expected={"reachable": True}, pass_condition=["the endpoint answers"],
                      severity="high", run=lambda reason=reason: (_ for _ in ()).throw(Skip(reason)))
        return

    answer = net.api("/v1/health")

    def health_200():
        body = answer.json if isinstance(answer.json, dict) else {}
        checks = [
            check("status is 200", answer.status == 200, answer.status),
            check("content-type is JSON", "application/json" in answer.header("content-type"),
                  answer.header("content-type")),
            check("cache-control is no-store", "no-store" in answer.header("cache-control"),
                  answer.header("cache-control")),
            check("body keys are exactly the HealthResponse set",
                  sorted(body) == sorted(HEALTH_KEYS), sorted(body)),
            check("v is the integer 1", body.get("v") == 1 and isinstance(body.get("v"), int),
                  body.get("v")),
            check("ok is true", body.get("ok") is True, body.get("ok")),
        ]
        return {"actual": {"status": answer.status, "headers": answer.summary(), "body": body},
                "checks": checks}

    rec.probe("s11/health_200",
              claim="The deployed API answers GET /v1/health with 200 and exactly the six "
                    "fields web/src/contracts.ts declares for HealthResponse.",
              request={"method": "GET", "url": net.API_BASE + "/v1/health"},
              expected={"status": 200, "body_keys": HEALTH_KEYS, "v": 1, "ok": True,
                        "cache_control": "no-store"},
              pass_condition=["status is 200", "the body keys are exactly the six declared",
                              "v is 1", "ok is true", "cache-control says no-store"],
              severity="critical", run=health_200)

    def flags_boolean():
        body = answer.json if isinstance(answer.json, dict) else {}
        names = ("ai_enabled", "workflow_enabled", "evidence_enabled")
        checks = [check("%s is a JSON boolean" % name, isinstance(body.get(name), bool),
                        body.get(name)) for name in names]
        return {"actual": {name: body.get(name) for name in names}, "checks": checks}

    rec.probe("s11/health_flags_boolean",
              claim="The three deployment flags are JSON booleans, so the page's `if "
                    "(status.evidence_enabled)` reads a boolean and not a string.",
              request={"method": "GET", "url": net.API_BASE + "/v1/health"},
              expected={"ai_enabled": "bool", "workflow_enabled": "bool",
                        "evidence_enabled": "bool"},
              pass_condition=["each of the three flags is a JSON boolean"],
              severity="high", run=flags_boolean)

    def build_present():
        body = answer.json if isinstance(answer.json, dict) else {}
        build = body.get("build")
        checks = [check("build is a non-empty string", isinstance(build, str) and bool(build.strip()),
                        build)]
        return {"actual": {"build": build}, "checks": checks}

    rec.probe("s11/health_build_present",
              claim="The health document carries a non-empty build id.",
              request={"method": "GET", "url": net.API_BASE + "/v1/health"},
              expected={"build": "non-empty string"},
              pass_condition=["build is a non-empty string"],
              severity="medium", run=build_present)
