"""Suite 10, part B: the AWS statements, checked against the deployed stack.

The README used to say, twice, that nothing was deployed. It now says the stack is
live in ap-southeast-2 and publishes the health document it expects. Both are claims,
and a claim about a deployment is only worth something if it is compared with the
deployment: these probes read the sentence out of README.md at run time and then ask
the host the Pages workflow builds with.

Three requests, no session, no key, nothing that costs more than a Lambda invocation.
A machine with no network gets a SKIPPED probe with the reason, never a green one.
"""

from __future__ import annotations

import re

from qa.harness.probe import Skip

from . import readme as readme_doc
from .common import check, http_json, read_text

HEALTH_PATH = "/v1/health"


def _api_base(ctx):
    workflow = read_text(ctx.repo / ".github" / "workflows" / "pages.yml")
    found = re.search(r"VITE_API_BASE_URL:\s*(\S+)", workflow)
    if not found:
        return "", workflow
    return found.group(1).strip(), workflow


def run(ctx, rec):
    doc = readme_doc.load(ctx.repo)
    stated_status = doc["aws_status"]["deployed"]
    stated_health = (doc["aws_status"]["health"] or {})
    stated_host = None
    if stated_health.get("url"):
        stated_host = stated_health["url"].split("/v1/")[0]

    def deployed_stack():
        base, workflow = _api_base(ctx)
        if not base:
            raise Skip("the Pages workflow names no API host, so there is nothing to ask")
        answer = http_json(base + HEALTH_PATH, timeout=12)
        if answer.get("status") is None:
            raise Skip("the deployed API could not be reached from this machine: "
                       + str(answer.get("error"))[:120])
        live_ok = (answer.get("status") == 200
                   and (answer.get("json") or {}).get("ok") is True)
        return {"actual": {"host": base, "status": answer.get("status"),
                           "body": answer.get("json"),
                           "readme_says_deployed": stated_status},
                "checks": [
                    check("the live API answers the way the README's status says",
                          live_ok == bool(stated_status),
                          {"readme_says_deployed": stated_status,
                           "live_answers": live_ok, "status": answer.get("status")}),
                ]}

    rec.probe("claims/live_aws_status_matches_readme",
              claim=doc["aws_status"]["sentence"] or "The README's AWS status paragraph.",
              request={"method": "GET", "url": "the VITE_API_BASE_URL host from "
                                               ".github/workflows/pages.yml + /v1/health",
                       "readme": "the Status paragraph"},
              expected={"readme_says_deployed": stated_status},
              pass_condition=["the live stack answers exactly as the README says it does"],
              severity="critical", run=deployed_stack,
              note="If the README says the stack is not created and the host answers, the "
                   "repository's own Pages workflow points the public page at a live AWS "
                   "stack, which costs money.")

    def path_a():
        base, _ = _api_base(ctx)
        main_ts = read_text(ctx.repo / "web" / "src" / "main.ts")
        contracts = read_text(ctx.repo / "web" / "src" / "contracts.ts")
        fallback_in_page = ("could not be reached" in main_ts
                            and "replay.json" in contracts)
        paragraph = doc["path_a"]["sentence"]
        return {"actual": {"readme_path_a": paragraph, "workflow_host": base,
                           "readme_host": stated_host,
                           "fallback_in_page": fallback_in_page},
                "checks": [
                    check("the README describes the published build calling a deployed "
                          "API", "deployed API" in paragraph, paragraph[:160]),
                    check("the Pages workflow builds with the host the README names",
                          bool(base) and base == stated_host,
                          {"workflow": base, "readme": stated_host}),
                    check("the README describes the replay fallback, and the page has one",
                          bool(doc["path_a"]["claims_fallback"]) and fallback_in_page,
                          {"readme_claims_fallback": doc["path_a"]["claims_fallback"],
                           "page_has_fallback": fallback_in_page}),
                ]}

    rec.probe("claims/path_a_matches_published_build",
              claim=doc["path_a"]["sentence"] or "The Path A paragraph.",
              request={"files": ["README.md", ".github/workflows/pages.yml",
                                 "web/src/main.ts"]},
              expected={"workflow_host": "the host the README names", "fallback": True},
              pass_condition=["the workflow builds with the host the README names",
                              "the README's fallback description matches the page"],
              severity="critical", run=path_a)

    def deployed_identity():
        base, _ = _api_base(ctx)
        if not base:
            raise Skip("the Pages workflow names no API host, so there is nothing to ask")
        answer = http_json(base + HEALTH_PATH, timeout=12)
        if answer.get("status") is None:
            raise Skip("the deployed API could not be reached from this machine: "
                       + str(answer.get("error"))[:120])
        body = answer.get("json") or {}
        stated = stated_health.get("body") or {}
        drift = {key: {"readme": value, "live": body.get(key)}
                 for key, value in stated.items() if body.get(key) != value}
        return {"actual": {"host": base, "live": body, "readme_health": stated,
                           "drift": drift},
                "checks": [
                    check("the README publishes the health document it expects",
                          bool(stated), stated),
                    check("the live health document is the one the README publishes",
                          drift == {}, drift),
                ]}

    rec.probe("claims/deployed_health_matches_readme",
              claim="The health document the README publishes is the document the "
                    "deployed API returns, field for field.",
              request={"method": "GET", "url": "<api base>/v1/health",
                       "readme": "the published health block"},
              expected={"fields": stated_health.get("body")},
              pass_condition=["every field the README publishes matches the live answer"],
              severity="medium", run=deployed_identity)


def run_part(ctx, rec):
    run(ctx, rec)
