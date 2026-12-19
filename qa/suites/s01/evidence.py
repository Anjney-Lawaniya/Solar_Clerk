"""Suite 1, part E: the evidence receipts.

An evidence write is opt-in, append-once and scoped to one session. These probes
check the three promises in that sentence, plus the two bounds: the key is required,
and the read is capped at twenty receipts.
"""

from __future__ import annotations

from .common import SESSION_A, SESSION_B, check, headers, preset_body


def run(ctx, rec):
    client = ctx.client

    def saved_once():
        key = ctx.key("evidence/saved-once")
        first = client.request("POST", "/v1/runs",
                               preset_body(save_evidence=True),
                               headers(SESSION_A, key))
        second = client.request("POST", "/v1/runs",
                                preset_body(save_evidence=True),
                                headers(SESSION_A, key))
        one, two = first.get("json") or {}, second.get("json") or {}
        listed = client.request("GET", "/v1/evidence",
                                headers(SESSION_A)).get("json") or {}
        items = listed.get("items") or []
        receipt = (one.get("evidence") or {}).get("record_id")
        mine = [item for item in items if item.get("record_id") == receipt]
        return {"actual": {"first_evidence": one.get("evidence"),
                           "second_evidence": two.get("evidence"),
                           "items_total": len(items), "items_for_this_run": len(mine),
                           "item": mine[0] if mine else None},
                "checks": [
                    check("the first write is saved",
                          (one.get("evidence") or {}).get("status") == "saved",
                          one.get("evidence")),
                    check("the receipt id starts with ev_",
                          str((one.get("evidence") or {}).get("record_id", ""))
                          .startswith("ev_"), one.get("evidence")),
                    check("the repeated key returns the same receipt",
                          (one.get("evidence") or {}).get("record_id")
                          == (two.get("evidence") or {}).get("record_id"),
                          [one.get("evidence"), two.get("evidence")]),
                    check("the run id is stable across the repeat",
                          one.get("run_id") == two.get("run_id"),
                          [one.get("run_id"), two.get("run_id")]),
                    check("exactly one receipt carries this record id",
                          len(mine) == 1, len(mine)),
                ]}

    rec.probe("evidence/saved_once", claim="An opt-in evidence write is saved once, and "
              "a repeated key returns the first receipt instead of appending a second.",
              request={"method": "POST", "path": "/v1/runs", "times": 2,
                       "headers": headers(SESSION_A, "<key: evidence/saved-once>"),
                       "body": preset_body(save_evidence=True)},
              expected={"status": "saved", "one receipt": True},
              pass_condition=["the first answer says saved",
                              "both answers carry the same record id",
                              "the list holds one receipt for that run"],
              severity="high", run=saved_once)

    def item_shape():
        listed = client.request("GET", "/v1/evidence",
                                headers(SESSION_A)).get("json") or {}
        items = listed.get("items") or []
        item = items[0] if items else {}
        expected = ["record_id", "recorded_at", "run_id", "weather", "telemetry",
                    "model_rev", "action_code"]
        return {"actual": {"count": len(items), "first": item},
                "checks": [
                    check("the item carries exactly the seven documented fields",
                          sorted(item) == sorted(expected), sorted(item)),
                    check("recorded_at is RFC 3339 with an offset",
                          "+" in str(item.get("recorded_at")), item.get("recorded_at")),
                    check("no raw input or session id is stored in the item",
                          not any("session" in str(key).lower() for key in item),
                          sorted(item)),
                ]}

    rec.probe("evidence/item_shape", claim="An evidence item carries the seven "
              "allowlisted fields and no session capability or raw input.", request={
                  "method": "GET", "path": "/v1/evidence",
                  "headers": headers(SESSION_A)},
              expected={"fields": ["record_id", "recorded_at", "run_id", "weather",
                                   "telemetry", "model_rev", "action_code"]},
              pass_condition=["the field set is exactly the allowlist",
                              "the timestamp carries an offset",
                              "nothing session-shaped is stored"],
              severity="high", run=item_shape)

    def other_session():
        mine = client.request("GET", "/v1/evidence",
                              headers(SESSION_A)).get("json") or {}
        theirs = client.request("GET", "/v1/evidence",
                                headers(SESSION_B)).get("json") or {}
        return {"actual": {"a_items": len(mine.get("items") or []),
                           "b_items": len(theirs.get("items") or [])},
                "checks": [
                    check("session A sees its own receipts",
                          len(mine.get("items") or []) > 0,
                          len(mine.get("items") or [])),
                    check("session B sees none of them",
                          (theirs.get("items") or []) == [], theirs.get("items")),
                ]}

    rec.probe("evidence/session_isolation", claim="Evidence is scoped to the session "
              "capability: a second session sees an empty list.", request={
                  "method": "GET", "path": "/v1/evidence",
                  "headers": {"X-Solar-Session": "session B"}},
              expected={"a_items": "> 0", "b_items": 0},
              pass_condition=["A sees its receipts", "B sees none"],
              severity="critical", run=other_session)

    def needs_key():
        answer = client.request("POST", "/v1/runs", preset_body(save_evidence=True),
                                headers(SESSION_A))
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": [
                    check("status == 400", answer["status"] == 400, answer["status"]),
                    check("the field names the missing header",
                          (answer.get("json") or {}).get("error", {}).get("field")
                          == "Idempotency-Key", answer.get("json")),
                ]}

    rec.probe("evidence/needs_key", claim="An evidence write without an idempotency key "
              "is refused rather than silently un-deduplicated.", request={
                  "method": "POST", "path": "/v1/runs",
                  "headers": headers(SESSION_A),
                  "body": preset_body(save_evidence=True)},
              expected={"status": 400, "error.field": "Idempotency-Key"},
              pass_condition=["status is 400", "the field names the header"],
              severity="high", run=needs_key)

    def needs_session():
        headers_key = ctx.key("evidence/no-session")
        answer = client.request("POST", "/v1/runs", preset_body(save_evidence=True),
                                headers(key=headers_key))
        return {"actual": {"status": answer["status"], "body": answer.get("json"),
                           "key_used": headers_key},
                "checks": [
                    check("status == 400", answer["status"] == 400, answer["status"]),
                    check("the field names the session header",
                          (answer.get("json") or {}).get("error", {}).get("field")
                          == "X-Solar-Session", answer.get("json")),
                ]}

    rec.probe("evidence/needs_session", claim="An evidence write without a session is "
              "refused: receipts are never written to an anonymous bucket.", request={
                  "method": "POST", "path": "/v1/runs",
                  "headers": {"Idempotency-Key": "<key, no session>"},
                  "body": preset_body(save_evidence=True)},
              expected={"status": 400, "error.field": "X-Solar-Session"},
              pass_condition=["status is 400", "the field names the header"],
              severity="critical", run=needs_session)

    def capped_read():
        before = len((client.request("GET", "/v1/evidence",
                                     headers(SESSION_A)).get("json") or {})
                     .get("items") or [])
        written = 0
        for index in range(21):
            answer = client.request("POST", "/v1/runs", preset_body(save_evidence=True),
                                    headers(SESSION_A, ctx.key("evidence/cap-%02d" % index)))
            if (answer.get("json") or {}).get("evidence", {}).get("status") == "saved":
                written += 1
        after = len((client.request("GET", "/v1/evidence",
                                    headers(SESSION_A)).get("json") or {})
                    .get("items") or [])
        return {"actual": {"items_before": before, "writes": written,
                           "items_after": after},
                "checks": [
                    check("every write is accepted", written == 21, written),
                    check("the read is capped at 20 receipts", after == 20, after),
                ]}

    rec.probe("evidence/capped_read", claim="Twenty-one receipts are accepted and the "
              "read returns the twenty newest, which is the documented cap.", request={
                  "method": "POST", "path": "/v1/runs", "times": 21,
                  "headers": headers(SESSION_A, "<21 distinct keys>"),
                  "body": preset_body(save_evidence=True)},
              expected={"writes": 21, "items_returned": 20},
              pass_condition=["all 21 writes are accepted",
                              "the read returns exactly 20"],
              severity="medium", run=capped_read)
