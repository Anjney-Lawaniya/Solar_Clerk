"""Suite 1, part F: the same routes under a different environment.

Three states cannot be reached with the default environment: the AI budget being
exhausted, evidence storage being switched off, and the capability flags that
describe both. They are served by one extra backend instance with AI_ENABLED on, a
zero daily budget and evidence off. No model is ever called: the budget refusal
happens before inference, which is the point of the probe.
"""

from __future__ import annotations

from .common import SESSION_A, check, flaw, headers, import_body, preset_body


def run(ctx, rec):
    variant = ctx.variant()
    if variant is None:
        from ...harness.probe import Skip

        raise Skip("the variant backend did not start; see _server/variant.log")
    client = variant.client()

    def flags():
        body = client.request("GET", "/v1/health").get("json") or {}
        return {"actual": body,
                "checks": [
                    check("ai_enabled reflects AI_ENABLED=1",
                          body.get("ai_enabled") is True, body.get("ai_enabled")),
                    check("evidence_enabled reflects EVIDENCE_ENABLED=0",
                          body.get("evidence_enabled") is False,
                          body.get("evidence_enabled")),
                    check("workflow_enabled is still false",
                          body.get("workflow_enabled") is False,
                          body.get("workflow_enabled")),
                ]}

    rec.probe("variant/health_flags", claim="The health flags follow the environment "
              "instead of being hardcoded, so a deployment can be inspected before it "
              "is trusted.", request={"method": "GET", "path": "/v1/health",
                                      "server": "variant (AI_ENABLED=1, "
                                                "EVIDENCE_ENABLED=0)"},
              expected={"ai_enabled": True, "evidence_enabled": False},
              pass_condition=["both flags follow their environment variable"],
              severity="high", run=flags)

    def budget_exhausted():
        key = ctx.key("variant/budget")
        answer = client.request("POST", "/v1/imports", import_body(),
                                headers(SESSION_A, key))
        body = answer.get("json") or {}
        envelope = body.get("error") or {}
        import_id = "imp_" + key
        status_body = client.request("GET", "/v1/imports/" + import_id,
                                     headers(SESSION_A)).get("json") or {}
        return {"actual": {"upload_status": answer["status"], "upload_body": body,
                           "job_status": status_body},
                "checks": [
                    check("the upload answers 429, not 202", answer["status"] == 429,
                          answer["status"]),
                    check("the error code is LIMIT", envelope.get("code") == "LIMIT",
                          envelope.get("code")),
                    check("the message says the daily limit was reached",
                          "limit" in str(envelope.get("message", "")).lower(),
                          envelope.get("message")),
                    check("the job row still holds REFUSED/LIMIT, so a poll is honest",
                          status_body.get("status") == "REFUSED"
                          and status_body.get("reason") == "LIMIT",
                          {"status": status_body.get("status"),
                           "reason": status_body.get("reason")}),
                    check("the reason is not the provider outage code",
                          status_body.get("reason") != "AI_UNAVAILABLE",
                          status_body.get("reason")),
                    check("no rows are invented", status_body.get("rows") == [],
                          status_body.get("rows")),
                ]}

    rec.probe("variant/ai_budget_exhausted", claim="With the AI budget at zero, an "
              "upload answers 429 LIMIT and the stored job carries REFUSED/LIMIT, so a "
              "spent budget is never reported as a provider outage.", request={
                  "method": "POST", "path": "/v1/imports",
                  "headers": headers(SESSION_A, "<key: variant/budget>"),
                  "body": import_body(), "server": "variant (AI_DAILY_LIMIT=0)"},
              expected={"status": 429, "error.code": "LIMIT",
                        "job status": "REFUSED", "reason": "LIMIT"},
              pass_condition=["the upload answers 429 with code LIMIT",
                              "the message names the daily limit",
                              "the job row holds REFUSED/LIMIT",
                              "no rows reach the review table"],
              severity="high", run=budget_exhausted)

    def evidence_off():
        answer = client.request("GET", "/v1/evidence", headers(SESSION_A))
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"], "body": body},
                "checks": [
                    check("status == 503", answer["status"] == 503, answer["status"]),
                    check("the code is UNAVAILABLE",
                          (body.get("error") or {}).get("code") == "UNAVAILABLE",
                          body.get("error")),
                    check("the message says storage is disabled",
                          "disabled" in str((body.get("error") or {}).get("message", ""))
                          .lower(), (body.get("error") or {}).get("message")),
                ]}

    rec.probe("variant/evidence_disabled_route", claim="With evidence storage off, the "
              "route says so instead of answering an empty list that looks like an "
              "empty history.", request={"method": "GET", "path": "/v1/evidence",
                                         "headers": headers(SESSION_A),
                                         "server": "variant (EVIDENCE_ENABLED=0)"},
              expected={"status": 503, "error.code": "UNAVAILABLE"},
              pass_condition=["status is 503", "the message names the disabled feature"],
              severity="high", run=evidence_off)

    def evidence_off_run():
        answer = client.request("POST", "/v1/runs", preset_body(save_evidence=True),
                                 headers(SESSION_A, ctx.key("variant/evidence-off")))
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"],
                           "evidence": body.get("evidence"),
                           "error": body.get("error")},
                "checks": [
                    check("the run itself still answers 200",
                          answer["status"] == 200, answer["status"]),
                    check("the evidence block says disabled, not saved",
                          (body.get("evidence") or {}).get("status") == "disabled",
                          body.get("evidence")),
                    check("no receipt id is invented",
                          (body.get("evidence") or {}).get("record_id") is None,
                          body.get("evidence")),
                ]}

    rec.probe("variant/evidence_disabled_run", claim="A run asking to save evidence "
              "while storage is off still returns its result and reports evidence as "
              "disabled.", request={
                  "method": "POST", "path": "/v1/runs",
                  "headers": headers(SESSION_A, "<key: variant/evidence-off>"),
                  "body": preset_body(save_evidence=True),
                  "server": "variant (EVIDENCE_ENABLED=0)"},
              expected={"status": 200, "evidence.status": "disabled"},
              pass_condition=["the run is not failed by the storage switch",
                              "the block says disabled", "no receipt id is invented"],
              severity="high", run=evidence_off_run)
