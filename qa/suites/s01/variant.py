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
        status_body = client.request("GET", "/v1/imports/" + str(body.get("import_id")),
                                      headers(SESSION_A)).get("json") or {}
        return {"actual": {"accepted": body, "status": status_body,
                           "status_code": answer["status"]},
                "checks": [
                    check("the upload is accepted as a job",
                          answer["status"] == 202, answer["status"]),
                    check("a zero budget refuses instead of spending",
                          status_body.get("status") == "REFUSED",
                          status_body.get("status")),
                    check("the reason is AI_UNAVAILABLE",
                          status_body.get("reason") == "AI_UNAVAILABLE",
                          status_body.get("reason")),
                    check("no rows are invented", status_body.get("rows") == [],
                          status_body.get("rows")),
                ],
                "flaws": [
                    flaw("LIMIT and HTTP 429 are unreachable: an exhausted AI budget "
                         "is reported as AI_UNAVAILABLE, so the client cannot tell a "
                         "budget cap from a provider outage", True),
                ]}

    rec.probe("variant/ai_budget_exhausted", claim="With the AI budget at zero, an "
              "upload is refused before any model call and the refusal says "
              "AI_UNAVAILABLE.", request={
                  "method": "POST", "path": "/v1/imports",
                  "headers": headers(SESSION_A, "<key: variant/budget>"),
                  "body": import_body(), "server": "variant (AI_DAILY_LIMIT=0)"},
              expected={"status": 202, "job status": "REFUSED",
                        "reason": "AI_UNAVAILABLE"},
              pass_condition=["the job is accepted then refused",
                              "the reason is a documented refusal code",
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
