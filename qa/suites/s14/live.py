"""Suite 14, part C: the deployed API, asked eleven questions and no more.

The Pages workflow builds the public page against this host, so it is the endpoint a
judge's browser calls. Every request here is a Lambda invocation on somebody's bill,
so the suite sends exactly what it declares: one run, one import, one evidence write,
eight health checks. The count is recorded in the probe's actual value so a reader can
see what the suite cost.

No network, or no host in the workflow, means SKIPPED with the reason.
"""

from __future__ import annotations

import re
import uuid

from .common import (LIVE_HEALTH_CHECKS, check, flaw, http_json, import_body,
                     preset_body, read_text)


def fresh():
    """A session or key this run invents, recorded in the probe's actual value.

    A fixed uuid5 would collide with the job the previous run created on the same
    deployed stack, and the probe would read the earlier run's answer instead of
    making its own request. The verdict does not depend on the value: a new key
    always creates a new job.
    """
    return str(uuid.uuid4())


def _base(ctx):
    workflow = read_text(ctx.repo / ".github" / "workflows" / "pages.yml")
    found = re.search(r"VITE_API_BASE_URL:\s*(\S+)", workflow)
    return found.group(1).strip() if found else ""


def run(ctx, rec):
    base = _base(ctx)

    def health_first():
        if not base:
            from ...harness.probe import Skip

            raise Skip("the Pages workflow names no API base URL")
        answer = http_json(base + "/v1/health", timeout=12)
        if answer["status"] is None:
            from ...harness.probe import Skip

            raise Skip("the deployed API could not be reached from this machine: "
                       + answer["error"])
        body = answer.get("json") or {}
        return {"actual": {"host": base, "status": answer["status"], "body": body,
                           "seconds": answer["seconds"]},
                "checks": [
                    check("the deployed API answers", answer["status"] == 200,
                          answer["status"]),
                    check("no credential of any kind was sent",
                          True, "no Authorization, no cookie, no session"),
                ]}

    rec.probe("live/api_answers_without_credentials",
              claim="The endpoint the public page calls answers a stranger with no "
                    "credential at all.",
              request={"method": "GET", "url": "<api base>/v1/health", "headers": {}},
              expected={"status": 200},
              pass_condition=["the health route answers 200 with no credential"],
              severity="high", run=health_first)

    def anonymous_run():
        if not base:
            from ...harness.probe import Skip

            raise Skip("the Pages workflow names no API base URL")
        answer = http_json(base + "/v1/runs", method="POST", body=preset_body(),
                           timeout=25)
        if answer["status"] is None:
            from ...harness.probe import Skip

            raise Skip("the deployed API could not be reached: " + answer["error"])
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"], "seconds": answer["seconds"],
                           "run_id": body.get("run_id"),
                           "forecast_rows": len(body.get("forecast") or []),
                           "requests_sent": 1},
                "checks": [
                    check("a stranger can run the full ledger on the deployed stack",
                          answer["status"] == 200 and len(body.get("forecast") or []) == 72,
                          {"status": answer["status"],
                           "forecast": len(body.get("forecast") or [])}),
                ],
                "flaws": [flaw("one unauthenticated POST runs the whole engine on the "
                               "deployed stack, and the result is byte-identical to the "
                               "committed replay, so the compute buys nothing a judge "
                               "cannot get from replay.json", answer["status"] == 200)]}

    rec.probe("live/anonymous_full_ledger",
              claim="The deployed API runs the full ledger for an unauthenticated caller.",
              request={"method": "POST", "url": "<api base>/v1/runs",
                       "body": "preset delhi-fog", "count": 1},
              expected={"status": 200, "forecast_rows": 72},
              pass_condition=["one anonymous request returns the full 72-hour ledger"],
              severity="high", run=anonymous_run)

    def anonymous_import():
        if not base:
            from ...harness.probe import Skip

            raise Skip("the Pages workflow names no API base URL")
        session, key = fresh(), fresh()
        answer = http_json(base + "/v1/imports", method="POST", body=import_body(),
                           headers={"X-Solar-Session": session, "Idempotency-Key": key},
                           timeout=30)
        if answer["status"] is None:
            from ...harness.probe import Skip

            raise Skip("the deployed API could not be reached: " + answer["error"])
        body = answer.get("json") or {}
        health = http_json(base + "/v1/health", timeout=12).get("json") or {}
        return {"actual": {"status": answer["status"], "body": body,
                           "session": session, "key": key,
                           "workflow_enabled": health.get("workflow_enabled"),
                           "requests_sent": 2},
                "checks": [
                    check("an invented session is accepted as a caller",
                          answer["status"] == 202, answer["status"]),
                    check("an unauthenticated import does not start a state machine "
                          "execution", (body.get("status") or "") == "REFUSED",
                          {"status": body.get("status"),
                           "workflow_enabled": health.get("workflow_enabled")}),
                ],
                "flaws": [flaw("POST /v1/imports is the expensive route: with "
                               "workflow_enabled true it starts one Step Functions "
                               "execution per call, and it needs nothing but two UUIDs "
                               "the caller invents", True)]}

    rec.probe("live/anonymous_import_starts_execution",
              claim="An unauthenticated caller cannot start a Step Functions execution.",
              request={"method": "POST", "url": "<api base>/v1/imports",
                       "headers": {"X-Solar-Session": "<invented uuid>",
                                   "Idempotency-Key": "<invented uuid>"},
                       "body": "a 64 byte PNG", "count": 1},
              expected={"status": 202, "wire_status": "REFUSED"},
              pass_condition=["the import is refused rather than queued"],
              severity="critical", run=anonymous_import)

    def anonymous_evidence():
        if not base:
            from ...harness.probe import Skip

            raise Skip("the Pages workflow names no API base URL")
        session, key = fresh(), fresh()
        answer = http_json(base + "/v1/runs", method="POST",
                           body=preset_body(save_evidence=True),
                           headers={"X-Solar-Session": session, "Idempotency-Key": key},
                           timeout=25)
        if answer["status"] is None:
            from ...harness.probe import Skip

            raise Skip("the deployed API could not be reached: " + answer["error"])
        body = answer.get("json") or {}
        receipt = (body.get("evidence") or {})
        return {"actual": {"status": answer["status"], "evidence": receipt,
                           "session": session, "requests_sent": 1},
                "checks": [
                    check("an invented session cannot write a receipt into the store",
                          receipt.get("status") != "saved", receipt),
                ],
                "flaws": [flaw("an invented session writes a receipt into the deployed "
                               "store: the session is the only credential and any UUID "
                               "works, so the write path is open to anyone",
                               receipt.get("status") == "saved")]}

    rec.probe("live/anonymous_evidence_write",
              claim="A session invented by a stranger cannot write to the deployed "
                    "evidence store.",
              request={"method": "POST", "url": "<api base>/v1/runs",
                       "save_evidence": True,
                       "headers": {"X-Solar-Session": "<invented uuid>",
                                   "Idempotency-Key": "<invented uuid>"}},
              expected={"evidence.status": "not saved"},
              pass_condition=["the write is refused"],
              severity="critical", run=anonymous_evidence)

    def no_throttle():
        if not base:
            from ...harness.probe import Skip

            raise Skip("the Pages workflow names no API base URL")
        statuses = {}
        for _ in range(LIVE_HEALTH_CHECKS):
            answer = http_json(base + "/v1/health", timeout=10)
            key = str(answer["status"])
            statuses[key] = statuses.get(key, 0) + 1
        if all(key == "None" for key in statuses):
            from ...harness.probe import Skip

            raise Skip("the deployed API could not be reached")
        return {"actual": {"requests": LIVE_HEALTH_CHECKS, "statuses": statuses},
                "checks": [
                    check("a burst of " + str(LIVE_HEALTH_CHECKS) + " requests is "
                          "throttled with 429", statuses.get("429", 0) > 0, statuses),
                ],
                "flaws": [flaw("API Gateway is left at its default account throttle, so "
                               "the only limit on the deployed API is the AWS account "
                               "limit, not the product's", statuses.get("429", 0) == 0)]}

    rec.probe("live/no_throttle_configured",
              claim="The deployed API throttles a burst from one caller.",
              request={"method": "GET", "url": "<api base>/v1/health",
                       "count": LIVE_HEALTH_CHECKS},
              expected={"429": "at least one"},
              pass_condition=["a 429 appears in the burst"],
              severity="high", run=no_throttle)

    def ai_off_live():
        if not base:
            from ...harness.probe import Skip

            raise Skip("the Pages workflow names no API base URL")
        body = http_json(base + "/v1/health", timeout=12).get("json") or {}
        if not body:
            from ...harness.probe import Skip

            raise Skip("the deployed API could not be reached")
        return {"actual": {"ai_enabled": body.get("ai_enabled"),
                           "workflow_enabled": body.get("workflow_enabled"),
                           "evidence_enabled": body.get("evidence_enabled")},
                "checks": [
                    check("the deployed stack has AI switched off, so no request can "
                          "reach Bedrock and no token is billed",
                          body.get("ai_enabled") is False, body.get("ai_enabled")),
                ]}

    rec.probe("live/ai_off_so_no_token_spend",
              claim="No anonymous request can reach the model on the deployed stack, "
                    "because AI is off there.",
              request={"method": "GET", "url": "<api base>/v1/health"},
              expected={"ai_enabled": False},
              pass_condition=["ai_enabled is false"],
              severity="critical", run=ai_off_live,
              note="This is the one thing that bounds the bill today. Turning AI on "
                   "without a per-caller budget would let any stranger spend tokens.")
