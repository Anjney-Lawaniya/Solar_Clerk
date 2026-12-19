"""Suite 1, part C: the import state machine, idempotency and import id abuse.

The states a worker reaches are written with the shipped store code and then read
back over HTTP, which is the only path a browser has. The state that leaked to the
client today (PROCESSING) gets its own probe in both directions: the wire must not
carry it, and the stored row must keep it.
"""

from __future__ import annotations

import time

from .common import (FIXTURE_ROWS, SESSION_A, SESSION_B, StoreFile, check, clone,
                     headers, import_body, reviewed_body, store_handle)


def run(ctx, rec):
    client = ctx.client
    files = StoreFile(ctx.store_dir)
    store = store_handle(ctx.store_dir)

    def new_job(name, *, status=None, ttl_s=900, deadline_s=60):
        """Create a real job row through the shipped store code, then patch it."""
        import_id = "imp_" + ctx.key("job/" + name)
        store.create_import(SESSION_A, import_id, object_key="", mime="image/png",
                            byte_size=64, ttl_s=ttl_s, deadline_s=deadline_s)
        if status is not None:
            files.patch_import(SESSION_A, import_id, status=status)
        return import_id

    # -- idempotency --------------------------------------------------------- #

    def same_key_twice():
        key = ctx.key("idempotency/same-key")
        first = client.request("POST", "/v1/imports", import_body(),
                               headers(SESSION_A, key))
        second = client.request("POST", "/v1/imports", import_body(),
                                headers(SESSION_A, key))
        one, two = first.get("json") or {}, second.get("json") or {}
        jobs = len([key for key in (files.read().get("items", {})
                                    .get("SESSION#" + SESSION_A, {}))
                    if key == "IMP#" + str(one.get("import_id"))])
        return {"actual": {"first": one, "second": two, "stored_jobs": jobs},
                "checks": [
                    check("both calls answer 202",
                          first["status"] == 202 and second["status"] == 202,
                          [first["status"], second["status"]]),
                    check("the import id is identical", one.get("import_id") ==
                          two.get("import_id"), [one.get("import_id"),
                                                 two.get("import_id")]),
                    check("the status is identical", one.get("status") ==
                          two.get("status"), [one.get("status"), two.get("status")]),
                    check("exactly one job row exists for this import id", jobs == 1, jobs),
                ]}

    rec.probe("api/import_idempotent", claim="The same upload submitted twice with one "
              "key creates one job and returns one import id, so a retry cannot bill "
              "twice.", request={"method": "POST", "path": "/v1/imports", "times": 2,
                                 "headers": headers(SESSION_A, "<same key>"),
                                 "body": import_body()},
              expected={"both": 202, "same import_id": True, "stored_jobs": 1},
              pass_condition=["both answers are 202", "the ids match",
                              "the store holds exactly one job"],
              severity="critical", run=same_key_twice)

    def same_key_other_payload():
        key = ctx.key("idempotency/other-payload")
        first = client.request("POST", "/v1/imports", import_body(),
                               headers(SESSION_A, key)).get("json") or {}
        changed = import_body(mime="image/jpeg", dc=9.0, ac=9.0)
        second = client.request("POST", "/v1/imports", changed,
                                headers(SESSION_A, key)).get("json") or {}
        stored = files.item(SESSION_A, second.get("import_id")) or {}
        return {"actual": {"first": first, "second": second,
                           "stored_mime": stored.get("mime"),
                           "stored_byte_size": stored.get("byte_size")},
                "checks": [
                    check("the second body is not accepted as a new job",
                          first.get("import_id") == second.get("import_id"),
                          [first.get("import_id"), second.get("import_id")]),
                    check("the stored job keeps the first upload's mime",
                          stored.get("mime") == "image/png", stored.get("mime")),
                ],
                "flaws": [
                    {"label": "the key wins over the payload silently: a client that "
                              "reuses a key with different bytes is told its upload "
                              "was accepted, and the first image is what gets read",
                     "found": True},
                ]}

    rec.probe("api/import_key_beats_payload", claim="A repeated key with a different "
              "image returns the first job unchanged.", request={
                  "method": "POST", "path": "/v1/imports", "times": 2,
                  "headers": headers(SESSION_A, "<same key>"),
                  "body": "first a 3 kW PNG, then a 9 kW JPEG"},
              expected={"same import_id": True},
              pass_condition=["the second upload does not create a job",
                              "recorded as FLAWED: the payload mismatch is silent"],
              severity="low", run=same_key_other_payload)

    def cross_session_key():
        key = ctx.key("idempotency/cross-session")
        mine = client.request("POST", "/v1/imports", import_body(),
                              headers(SESSION_A, key)).get("json") or {}
        theirs = client.request("POST", "/v1/imports", import_body(),
                                headers(SESSION_B, key))
        still_mine = client.request("GET", "/v1/imports/" + str(mine.get("import_id")),
                                    headers(SESSION_A))
        return {"actual": {"mine": mine, "theirs_status": theirs["status"],
                           "theirs_body": theirs.get("json"),
                           "mine_still_readable": still_mine["status"]},
                "checks": [
                    check("the stranger's replay is refused with 404",
                          theirs["status"] == 404, theirs["status"]),
                    check("the refusal is NOT_FOUND, not a hint that the id exists",
                          (theirs.get("json") or {}).get("error", {}).get("code")
                          == "NOT_FOUND", theirs.get("json")),
                    check("the owner can still read the job", still_mine["status"] == 200,
                          still_mine["status"]),
                ]}

    rec.probe("api/import_cross_session_key", claim="A second session replaying someone "
              "else's idempotency key gets a plain 404 and cannot take the job over.",
              request={"method": "POST", "path": "/v1/imports",
                       "headers": {"X-Solar-Session": "session B, same key as A"},
                       "body": import_body()},
              expected={"status": 404, "error.code": "NOT_FOUND"},
              pass_condition=["the replay is a 404", "the owner keeps access"],
              severity="critical", run=cross_session_key)

    # -- the state machine --------------------------------------------------- #

    def processing_stays_internal():
        import_id = new_job("processing", status="PROCESSING")
        answer = client.request("GET", "/v1/imports/" + import_id, headers(SESSION_A))
        body = answer.get("json") or {}
        stored = (files.item(SESSION_A, import_id) or {}).get("status")
        return {"actual": {"status": answer["status"], "body": body,
                           "stored_status_after_read": stored},
                "checks": [
                    check("the wire says PENDING, never PROCESSING",
                          body.get("status") == "PENDING", body.get("status")),
                    check("the wire status is one of the documented values",
                          body.get("status") in ("PENDING", "REVIEW_REQUIRED", "REFUSED"),
                          body.get("status")),
                    check("the stored claim is left untouched", stored == "PROCESSING",
                          stored),
                    check("a claimed job reports no reason and no rows",
                          body.get("reason") is None and body.get("rows") == [],
                          {"reason": body.get("reason"), "rows": body.get("rows")}),
                ]}

    rec.probe("api/import_processing_hidden", claim="A job a worker has claimed reads "
              "as PENDING over the wire and keeps PROCESSING in the store. This is the "
              "bug that reached a client today.", request={
                  "method": "GET", "path": "/v1/imports/<claimed job>",
                  "headers": headers(SESSION_A), "body": None},
              expected={"status": "PENDING", "stored_status_after_read": "PROCESSING"},
              pass_condition=["the wire never carries PROCESSING",
                              "the stored claim survives the read"],
              severity="critical", run=processing_stays_internal)

    def repeat_key_on_claim():
        key = ctx.key("state/repeat-claim")
        import_id = "imp_" + key
        store.create_import(SESSION_A, import_id, object_key="", mime="image/png",
                            byte_size=64)
        files.patch_import(SESSION_A, import_id, status="PROCESSING")
        answer = client.request("POST", "/v1/imports", import_body(),
                                headers(SESSION_A, key))
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"], "body": body},
                "checks": [
                    check("status == 202", answer["status"] == 202, answer["status"]),
                    check("the repeat body also reads PENDING",
                          body.get("status") == "PENDING", body.get("status")),
                ]}

    rec.probe("api/import_repeat_key_processing", claim="The 202 body of a repeated "
              "key on a claimed job also reads PENDING, so no client can see the "
              "internal claim.", request={
                  "method": "POST", "path": "/v1/imports",
                  "headers": headers(SESSION_A, "<key of a claimed job>"),
                  "body": import_body()},
              expected={"status": 202, "body.status": "PENDING"},
              pass_condition=["status is 202", "the body says PENDING"],
              severity="high", run=repeat_key_on_claim)

    def deadline_passed():
        import_id = new_job("deadline", status="PENDING")
        files.patch_import(SESSION_A, import_id,
                           processing_deadline=int(time.time()) - 5)
        answer = client.request("GET", "/v1/imports/" + import_id, headers(SESSION_A))
        body = answer.get("json") or {}
        stored = (files.item(SESSION_A, import_id) or {}).get("status")
        return {"actual": {"status": answer["status"], "body": body,
                           "stored_status": stored},
                "checks": [
                    check("status == 200", answer["status"] == 200, answer["status"]),
                    check("the overdue job reads REFUSED with TIMEOUT",
                          body.get("status") == "REFUSED"
                          and body.get("reason") == "TIMEOUT",
                          {"status": body.get("status"), "reason": body.get("reason")}),
                    check("the store is repaired to REFUSED as well",
                          stored == "REFUSED", stored),
                ]}

    rec.probe("api/import_deadline_timeout", claim="A PENDING job past its 60 second "
              "processing deadline reads REFUSED/TIMEOUT and the store is repaired, so "
              "a poller is never left waiting forever.", request={
                  "method": "GET", "path": "/v1/imports/<overdue job>",
                  "headers": headers(SESSION_A), "body": None},
              expected={"status": "REFUSED", "reason": "TIMEOUT"},
              pass_condition=["the wire says REFUSED with TIMEOUT",
                              "the stored row is repaired"],
              severity="high", run=deadline_passed)

    def expired_job():
        import_id = new_job("expired", ttl_s=1, deadline_s=1)
        time.sleep(1.3)
        answer = client.request("GET", "/v1/imports/" + import_id, headers(SESSION_A))
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": [
                    check("status == 404 after expiry", answer["status"] == 404,
                          answer["status"]),
                    check("the body does not confirm the id ever existed",
                          "import_id" not in (answer.get("json") or {}),
                          answer.get("json")),
                ]}

    rec.probe("api/import_expired_404", claim="A job past its 15 minute TTL is gone, "
              "answered as a plain 404.", request={
                  "method": "GET", "path": "/v1/imports/<expired job>",
                  "headers": headers(SESSION_A), "body": None},
              expected={"status": 404},
              pass_condition=["status is 404", "no field of the dead job is echoed"],
              severity="medium", run=expired_job)

    def review_ready_read():
        import_id = new_job("review-ready")
        store.finish_import(import_id, "REVIEW_REQUIRED", rows=FIXTURE_ROWS)
        answer = client.request("GET", "/v1/imports/" + import_id, headers(SESSION_A))
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"], "body": body},
                "checks": [
                    check("status == REVIEW_REQUIRED", body.get("status")
                          == "REVIEW_REQUIRED", body.get("status")),
                    check("reason is null on a ready job", body.get("reason") is None,
                          body.get("reason")),
                    check("the three rows come back", body.get("rows") == FIXTURE_ROWS,
                          body.get("rows")),
                ]}

    rec.probe("api/import_review_required", claim="A ready job returns its sanitized "
              "rows and no reason.", request={
                  "method": "GET", "path": "/v1/imports/<ready job>",
                  "headers": headers(SESSION_A), "body": None},
              expected={"status": "REVIEW_REQUIRED", "reason": None,
                        "rows": FIXTURE_ROWS},
              pass_condition=["the status is terminal and ready",
                              "the rows round trip exactly"],
              severity="high", run=review_ready_read)

    def review_ready_run():
        import_id = new_job("review-run")
        store.finish_import(import_id, "REVIEW_REQUIRED", rows=FIXTURE_ROWS)
        answer = client.request("POST", "/v1/runs", reviewed_body(import_id),
                                headers(SESSION_A))
        body = answer.get("json") or {}
        history = body.get("history_days") or []
        return {"actual": {"status": answer["status"],
                           "history": [{row.get("date"): row.get("obs_kwh")}
                                       for row in history],
                           "error": body.get("error")},
                "checks": [
                    check("status == 200", answer["status"] == 200, answer["status"]),
                    check("every reviewed row reaches the ledger",
                          [row.get("obs_kwh") for row in history]
                          == [row["energy_kwh"] for row in FIXTURE_ROWS],
                          [row.get("obs_kwh") for row in history]),
                    check("the run is labelled observed, not simulated",
                          (body.get("source") or {}).get("telemetry") == "observed",
                          (body.get("source") or {}).get("telemetry")),
                ]}

    rec.probe("api/reviewed_run_200", claim="A reviewed import runs end to end: the "
              "confirmed rows become the ledger, labelled observed.", request={
                  "method": "POST", "path": "/v1/runs",
                  "headers": headers(SESSION_A),
                  "body": reviewed_body("<ready job>")},
              expected={"status": 200, "obs_kwh": [10.5, 11.6, 8.9]},
              pass_condition=["status is 200", "each observed day matches",
                              "the label says observed"],
              severity="critical", run=review_ready_run)

    def review_mismatch():
        import_id = new_job("review-mismatch")
        store.finish_import(import_id, "REVIEW_REQUIRED", rows=FIXTURE_ROWS)
        wrong = clone(FIXTURE_ROWS)
        wrong[0]["energy_kwh"] = 9.9
        answer = client.request("POST", "/v1/runs", reviewed_body(import_id, wrong),
                                headers(SESSION_A))
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": [
                    check("status == 400", answer["status"] == 400, answer["status"]),
                    check("the field names the rows",
                          (answer.get("json") or {}).get("error", {}).get("field")
                          == "source.rows", answer.get("json")),
                    check("the message says the rows must match the import",
                          "match" in str((answer.get("json") or {}).get("error", {})
                                         .get("message", "")).lower(),
                          (answer.get("json") or {}).get("error", {}).get("message")),
                ]}

    rec.probe("api/reviewed_rows_mismatch", claim="A run whose rows disagree with the "
              "confirmed import is refused, so an edited row cannot ride on someone "
              "else's review.", request={
                  "method": "POST", "path": "/v1/runs",
                  "headers": headers(SESSION_A),
                  "body": reviewed_body("<ready job>", rows="one row changed to 9.9")},
              expected={"status": 400, "error.field": "source.rows"},
              pass_condition=["status is 400", "the field path points at the rows",
                              "the message explains the mismatch"],
              severity="critical", run=review_mismatch)

    def review_pending():
        import_id = new_job("review-pending", status="PENDING")
        answer = client.request("POST", "/v1/runs", reviewed_body(import_id),
                                headers(SESSION_A))
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": [
                    check("status == 400", answer["status"] == 400, answer["status"]),
                    check("the field is source.import_id",
                          (answer.get("json") or {}).get("error", {}).get("field")
                          == "source.import_id", answer.get("json")),
                ]}

    rec.probe("api/reviewed_not_ready", claim="A run against a job that is still "
              "PENDING is refused, so unreviewed rows cannot be planned on.", request={
                  "method": "POST", "path": "/v1/runs",
                  "headers": headers(SESSION_A),
                  "body": reviewed_body("<pending job>")},
              expected={"status": 400, "error.field": "source.import_id"},
              pass_condition=["status is 400", "the field names the import id"],
              severity="high", run=review_pending)

    def review_other_session():
        import_id = new_job("review-other")
        store.finish_import(import_id, "REVIEW_REQUIRED", rows=FIXTURE_ROWS)
        answer = client.request("POST", "/v1/runs", reviewed_body(import_id),
                                headers(SESSION_B))
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": [
                    check("status == 404 for another session",
                          answer["status"] == 404, answer["status"]),
                ]}

    rec.probe("api/reviewed_other_session", claim="Another session cannot run someone "
              "else's reviewed import.", request={
                  "method": "POST", "path": "/v1/runs",
                  "headers": headers(SESSION_B),
                  "body": reviewed_body("<session A's ready job>")},
              expected={"status": 404},
              pass_condition=["status is 404"],
              severity="critical", run=review_other_session)

    # -- import id abuse ----------------------------------------------------- #

    def id_abuse():
        cases = [
            ("not-an-id", 400, "BAD_REQUEST"),
            ("imp_" + "a" * 10000, 400, "BAD_REQUEST"),
            ("imp_..%2F..%2Fetc%2Fpasswd", 400, "BAD_REQUEST"),
            ("imp_%2e%2e%2f%2e%2e%2fstore", 400, "BAD_REQUEST"),
            ("imp_a/b", 404, "NOT_FOUND"),
            ("imp_" + ctx.key("id-abuse/unknown"), 404, "NOT_FOUND"),
        ]
        seen, checks = {}, []
        for import_id, status, code in cases:
            answer = client.request("GET", "/v1/imports/" + import_id,
                                    headers=headers(SESSION_A))
            got = {"expected_status": status, "expected_code": code,
                   "status": answer["status"],
                   "code": (answer.get("json") or {}).get("error", {}).get("code"),
                   "transport_error": answer.get("error")}
            label = import_id[:36] + ("..." if len(import_id) > 36 else "")
            seen[label] = got
            checks.append(check(label + " answers " + str(status) + " " + code,
                                got["status"] == status and got["code"] == code, got))
        return {"actual": seen, "checks": checks}

    rec.probe("api/import_id_abuse", claim="Import ids that are malformed, too long, or "
              "look like path traversal are refused with 400; a well formed unknown id "
              "is a 404. No id reaches the filesystem as a path.", request={
                  "method": "GET", "path": "/v1/imports/<hostile id>",
                  "headers": headers(SESSION_A),
                  "ids": ["not-an-id", "imp_ + 10000 chars", "imp_..%2F..%2Fetc%2Fpasswd",
                          "imp_%2e%2e%2f%2e%2e%2fstore", "imp_a/b", "imp_<unknown uuid>"]},
              expected={"malformed": 400, "unknown": 404},
              pass_condition=["every malformed id is 400", "a well formed unknown id is 404",
                              "no answer carries a filesystem path"],
              severity="critical", run=id_abuse)

    # -- cleanup ------------------------------------------------------------- #

    def image_deleted():
        key = ctx.key("cleanup/image-deleted")
        answer = client.request("POST", "/v1/imports", import_body(),
                                headers(SESSION_A, key))
        import_id = (answer.get("json") or {}).get("import_id")
        folder = ctx.store_dir / "imports" / str(import_id)
        left = sorted(p.name for p in folder.glob("*")) if folder.exists() else []
        return {"actual": {"status": answer["status"], "import_id": import_id,
                           "files_left": left},
                "checks": [
                    check("the upload was accepted", answer["status"] == 202,
                          answer["status"]),
                    check("no staged image is left behind after the refusal",
                          left == [], left),
                ]}

    rec.probe("api/import_image_deleted", claim="A refused upload leaves no staged "
              "image on disk: the finally block deletes it on every path.", request={
                  "method": "POST", "path": "/v1/imports",
                  "headers": headers(SESSION_A, "<key: cleanup/image-deleted>"),
                  "body": import_body()},
              expected={"status": 202, "files_left": []},
              pass_condition=["the upload is accepted", "nothing is left in the import "
                              "folder"],
              severity="high", run=image_deleted)
