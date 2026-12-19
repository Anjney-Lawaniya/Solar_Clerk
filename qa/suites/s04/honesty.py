"""Suite 4, part B: the wire never says more than the contract defines.

The import job has four states inside the store and three on the wire, and the gap
between them is where a leak happens: a client that knows only PENDING,
REVIEW_REQUIRED and REFUSED polls on, and a client shown PROCESSING learns something
about the worker's claim. These probes read every state through the HTTP route and
check the vocabulary, then scan every body this suite saw for a token that should
never have left the server.
"""

from __future__ import annotations

import json
from datetime import datetime

from backend.contract import REFUSAL_REASONS
from backend.store import Store

from pathlib import Path

from .common import (ERROR_CODES, RECORDED, check, envelope, headers,
                     honesty_checks, import_body, preset_body, record, scan)

WIRE_STATUSES = ("PENDING", "REVIEW_REQUIRED", "REFUSED")
EVIDENCE_STATUSES = ("saved", "disabled", "unavailable")


def run(ctx, rec):
    client = ctx.client
    session = ctx.key("s04/session")
    store = Store("file", local_dir=str(ctx.store_dir))

    def state_matrix():
        """Four store states, read back over the route that a browser would use."""
        rows = [{"date": "2024-01-11", "energy_kwh": 10.5}]
        pending = "imp_" + ctx.key("s04/pending")
        claimed = "imp_" + ctx.key("s04/claimed")
        review = "imp_" + ctx.key("s04/review")
        store.create_import(session, pending, object_key="", mime="image/png",
                            byte_size=32)
        store.create_import(session, claimed, object_key="", mime="image/png",
                            byte_size=32)
        store.create_import(session, review, object_key="", mime="image/png",
                            byte_size=32)
        store.claim_import(claimed, "")
        store.finish_import(review, "REVIEW_REQUIRED", rows=rows)
        stored = {name: store.get_import(session, name) for name in
                  (pending, claimed, review)}
        wire = {}
        for name in (pending, claimed, review):
            answer = record(client.request("GET", "/v1/imports/" + name,
                                           headers=headers(session)), "state " + name)
            wire[name] = answer.get("json") or {}
        after = store.get_import(session, claimed)
        statuses = [wire[name].get("status") for name in (pending, claimed, review)]
        return {"actual": {"stored": {name: stored[name].get("status") for name in stored},
                           "wire": {name: wire[name].get("status") for name in wire},
                           "review_rows": wire[review].get("rows"),
                           "claimed_after_read": after.get("status")}, "checks": [
            check("a fresh job reads PENDING", wire[pending].get("status") == "PENDING",
                  wire[pending].get("status")),
            check("a claimed job reads PENDING on the wire, not PROCESSING",
                  wire[claimed].get("status") == "PENDING",
                  wire[claimed].get("status")),
            check("the claim is still PROCESSING in the store after the read",
                  after.get("status") == "PROCESSING", after.get("status")),
            check("a finished job reads REVIEW_REQUIRED with its rows",
                  wire[review].get("status") == "REVIEW_REQUIRED"
                  and wire[review].get("rows") == rows,
                  [wire[review].get("status"), wire[review].get("rows")]),
            check("every wire status is one of the three documented values",
                  all(status in WIRE_STATUSES for status in statuses), statuses),
            check("the string PROCESSING never appears in a response body",
                  all("PROCESSING" not in json.dumps(body) for body in wire.values()),
                  [name for name in wire if "PROCESSING" in json.dumps(wire[name])]),
        ]}
    rec.probe("honesty/import_state_vocabulary", claim="The four store states map onto "
              "the three documented wire statuses, and the worker's internal claim never "
              "reaches the client.",
              request={"method": "GET", "path": "/v1/imports/{id}", "states": 4,
                       "setup": "the shipped Store over the run's own store folder"},
              expected={"PENDING": "PENDING", "PROCESSING": "PENDING",
                        "REVIEW_REQUIRED": "REVIEW_REQUIRED"},
              pass_condition=["every wire status is documented",
                              "PROCESSING never appears on the wire"],
              severity="critical", run=state_matrix)

    def refused_shape():
        key = ctx.key("s04/refused-shape")
        created = record(client.request("POST", "/v1/imports", import_body(),
                                        headers(session, key)), "refused import")
        import_id = (created.get("json") or {}).get("import_id")
        answer = record(client.request("GET", "/v1/imports/" + str(import_id),
                                       headers=headers(session)), "refused poll")
        body = answer.get("json") or {}
        return {"actual": body, "checks": [
            check("the body carries exactly v, import_id, status, reason and rows",
                  sorted(body) == ["import_id", "reason", "rows", "status", "v"],
                  sorted(body)),
            check("the reason is one of the nine documented refusal codes",
                  body.get("reason") in REFUSAL_REASONS, body.get("reason")),
            check("a refusal carries no rows", body.get("rows") == [], body.get("rows")),
            check("the status is a documented wire value",
                  body.get("status") in WIRE_STATUSES, body.get("status")),
            check("no internal token reached the client",
                  scan(answer.get("text")) == [], scan(answer.get("text"))),
        ]}
    rec.probe("honesty/refused_body_shape", claim="A refused import reports the five "
              "documented fields, a documented reason and no rows.",
              request={"method": "GET", "path": "/v1/imports/{id}", "AI_ENABLED": "off"},
              expected={"keys": ["import_id", "reason", "rows", "status", "v"]},
              pass_condition=["the body is the documented shape",
                              "the reason is documented", "no rows"],
              severity="critical", run=refused_shape)

    def evidence_enum():
        """All three documented evidence statuses, each produced by a real run."""
        saved = record(client.request("POST", "/v1/runs",
                                      preset_body(save_evidence=True),
                                      headers(session, ctx.key("s04/evidence-enum"))),
                       "run with a receipt").get("json") or {}
        seen = {"saved": (saved.get("evidence") or {})}
        checks = [
            check("a working store reports saved with a record id",
                  seen["saved"].get("status") == "saved"
                  and seen["saved"].get("record_id") is not None, seen["saved"]),
        ]
        root = Path(ctx.run_dir) / "_store_corrupt_evidence"
        root.mkdir(parents=True, exist_ok=True)
        (root / "store.json").write_text("{ not json", encoding="utf-8")
        broken = _backend(ctx, "corrupt_evidence", {"STORE_BACKEND": "file",
                                                    "STORE_LOCAL_DIR": str(root)})
        corrupt = record(broken.client().request(
            "POST", "/v1/runs", preset_body(save_evidence=True),
            headers(session, ctx.key("s04/evidence-unavailable"))),
            "run with an unreadable store").get("json") or {}
        seen["unavailable"] = corrupt.get("evidence") or {}
        checks.append(check("an unreadable store reports unavailable with no id",
                            seen["unavailable"].get("status") == "unavailable"
                            and seen["unavailable"].get("record_id") is None,
                            seen["unavailable"]))
        variant = ctx.variant()
        if variant is None:
            seen["disabled"] = {"status": "not observed: variant backend did not start"}
            checks.append(check("a switched off store reports disabled", False,
                                seen["disabled"]))
        else:
            off = record(variant.client().request(
                "POST", "/v1/runs", preset_body(save_evidence=True),
                headers(session, ctx.key("s04/evidence-disabled"))),
                "run with evidence off").get("json") or {}
            seen["disabled"] = off.get("evidence") or {}
            checks.append(check("a switched off store reports disabled with no id",
                                seen["disabled"].get("status") == "disabled"
                                and seen["disabled"].get("record_id") is None,
                                seen["disabled"]))
        statuses = {name: (entry or {}).get("status") for name, entry in seen.items()}
        checks.append(check("all three documented statuses were observed",
                            set(statuses.values()) == set(EVIDENCE_STATUSES), statuses))
        return {"actual": statuses, "checks": checks}
    rec.probe("honesty/evidence_status_vocabulary", claim="All three documented evidence "
              "statuses - saved, unavailable, disabled - are produced by real runs, and "
              "only a saved one carries an id.",
              request={"runs": 3, "servers": ["the default backend",
                                              "a store with a corrupt document",
                                              "the variant with evidence off"]},
              expected={"statuses": list(EVIDENCE_STATUSES)},
              pass_condition=["each status is observed", "only saved carries an id"],
              severity="high", run=evidence_enum)

    def failure_is_not_a_result():
        cases = {
            "live": client.request("POST", "/v1/runs",
                                   {"v": 1, "source": {"kind": "live", "site": {
                                       "lat": 28.61, "lon": 77.21, "alt_m": 217.0,
                                       "tilt_deg": 25.0, "az_north_deg": 180.0,
                                       "dc_kwp": 3.0, "ac_kw": 3.0,
                                       "mount": "open_rack_glass_polymer",
                                       "gamma_c": -0.0047, "inverter_eff": 0.96}},
                                    "save_evidence": False, "tariff_inr_kwh": None}),
            "unknown route": client.request("GET", "/v1/nowhere"),
        }
        observed, checks = {}, []
        for label, answer in cases.items():
            record(answer, label)
            body = answer.get("json") or {}
            observed[label] = answer["status"]
            checks.append(check(label + ": the failure is not a 200 result",
                                answer["status"] != 200, answer["status"]))
            checks.append(check(label + ": the body carries no result sections",
                                "forecast" not in body and "action" not in body,
                                sorted(body)))
        return {"actual": observed, "checks": checks}
    rec.probe("honesty/failure_is_never_a_result", claim="A failed call is never dressed "
              "as a successful run: the status is not 200 and no result section is "
              "present.", request={"calls": ["live run", "unknown route"]},
              expected={"status": "not 200", "sections": "absent"},
              pass_condition=["neither failure looks like a result"],
              severity="critical", run=failure_is_not_a_result)

    def bad_request():
        body = {"v": 1, "source": {"kind": "preset", "preset_id": "delhi-fog"},
                "save_evidence": False, "tariff_inr_kwh": None, "unexpected": True}
        answer = record(client.request("POST", "/v1/runs", body), "unknown key")
        checks = honesty_checks(answer, "bad request", status=400, code="BAD_REQUEST")
        checks.append(check("the envelope names the field that was wrong",
                            bool(envelope(answer).get("field")),
                            envelope(answer).get("field")))
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": checks}
    rec.probe("honesty/bad_request_envelope", claim="A body the contract refuses fails "
              "with BAD_REQUEST and names the field, so the reader is not left to guess "
              "which part was wrong.", request={"method": "POST", "path": "/v1/runs",
                                                "body": "an unknown top level key"},
              expected={"status": 400, "error.code": "BAD_REQUEST", "field": "not null"},
              pass_condition=["the envelope is documented", "a field is named"],
              severity="high", run=bad_request)

    def too_large():
        import base64 as b64
        blob = b"\x89PNG\r\n\x1a\n" + b"\x00" * (1024 * 1024 + 16)
        body = {"v": 1, "mime": "image/png",
                "data_b64": b64.b64encode(blob).decode("ascii"), "consent": True,
                "site_ratings": {"dc_kwp": 3.0, "ac_kw": 3.0}}
        answer = record(client.request("POST", "/v1/imports", body,
                                       headers(session, ctx.key("s04/too-large"))),
                        "oversize upload")
        checks = honesty_checks(answer, "too large", names=("image", "mib", "large",
                                                            "data_b64"),
                                status=413, code="TOO_LARGE")
        return {"actual": {"status": answer["status"], "body": answer.get("json")},
                "checks": checks}
    rec.probe("honesty/too_large_envelope", claim="An upload over 1 MiB decoded fails "
              "with TOO_LARGE and says the size is what failed.",
              request={"method": "POST", "path": "/v1/imports",
                       "bytes_decoded": 1024 * 1024 + 16},
              expected={"status": 413, "error.code": "TOO_LARGE"},
              pass_condition=["the envelope is documented", "the message names the size"],
              severity="high", run=too_large)

    def global_scan():
        hits, count = [], 0
        for entry in RECORDED:
            count += 1
            found = scan(entry.get("text"))
            if found:
                hits.append({"label": entry.get("label"), "tokens": found})
        return {"actual": {"bodies_scanned": count, "hits": hits,
                           "codes_seen": sorted(set(ERROR_CODES) & _seen_codes())},
                "checks": [
                    check("at least twenty bodies were scanned", count >= 20, count),
                    check("no body carries a traceback, an SDK name or an internal "
                          "status", hits == [], hits),
                ]}
    rec.probe("honesty/no_internal_token_in_any_body", claim="Across every response "
              "this suite received, none carries a traceback, an SDK name, an exception "
              "class or an internal status.",
              request={"bodies": "every response recorded in this suite"},
              expected={"hits": []},
              pass_condition=["the scan covers the whole suite and finds nothing"],
              severity="critical", run=global_scan)


def _backend(ctx, name, env_extra):
    """One extra backend for a probe that needs its own store, closed with the run."""
    from ...harness.server import Backend

    backend = Backend(ctx.python, Path(ctx.repo), ctx.log_dir, name,
                      env_extra=env_extra)
    backend.start()
    ctx.closers.append(backend.stop)
    return backend


def _seen_codes() -> set:
    from .common import SEEN_CODES
    return set(SEEN_CODES)
