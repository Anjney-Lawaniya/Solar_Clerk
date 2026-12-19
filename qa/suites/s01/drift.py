"""Suite 1, part D: contract drift between the API and the browser.

web/src/contracts.ts and the backend declare the same enums and object shapes in
two languages, and nothing compares them at runtime. Every probe here reads the
TypeScript declaration, reads what the backend really emits, and reports the exact
difference. A field the backend adds is invisible to the type checker; a field the
type expects and the backend omits is a runtime undefined in the browser.
"""

from __future__ import annotations

import json

from .common import SESSION_A, check, headers, import_body, preset_body

from ...harness.contracts_ts import Contracts, diff


def _backend_modules():
    from backend import api, contract, planner, store

    return api, contract, planner, store


def run(ctx, rec):
    client = ctx.client
    ts = Contracts(ctx.repo / "web" / "src" / "contracts.ts")
    api, contract, planner, store = _backend_modules()

    def enum_codes():
        pairs = [
            ("ACTION_CODES", ts.array("ACTION_CODES"), list(planner.ACTION_CODES)),
            ("WARNING_CODES", ts.array("WARNING_CODES"), list(api.WARNING_ORDER)),
            ("REFUSAL_REASONS", ts.array("REFUSAL_REASONS"),
             list(contract.REFUSAL_REASONS)),
            ("ERROR_CODES", ts.array("ERROR_CODES"), list(contract.ERROR_CODES)),
            ("PRESET_IDS", ts.array("PRESET_IDS"), list(contract.PRESET_IDS)),
        ]
        diffs = [diff(a, b, name) for name, a, b in pairs]
        return {"actual": diffs,
                "checks": [check(row["label"] + " matches the backend, same order",
                                 row["same_order"], row) for row in diffs]}

    rec.probe("drift/enums_codes", claim="Every code list the browser knows is exactly "
              "the list the backend emits, in the same order, so no code can render as "
              "an unknown string.", request={"file": "web/src/contracts.ts",
                                             "compare": ["ACTION_CODES", "WARNING_CODES",
                                                         "REFUSAL_REASONS",
                                                         "ERROR_CODES", "PRESET_IDS"]},
              expected={"all five lists equal": True},
              pass_condition=["each list equals the backend's, element for element, "
                              "in order"],
              severity="critical", run=enum_codes)

    def enum_values():
        pairs = [
            ("CONTRACT_VERSION", ts.version(), contract.CONTRACT_VERSION),
            ("ActionSeverity", ts.union("ActionSeverity"),
             list(planner.ACTION_SEVERITIES)),
            ("WeatherSource", ts.union("WeatherSource"),
             ["live", "archive", "replay"]),
            ("TelemetrySource", ts.union("TelemetrySource"),
             ["observed", "simulated", "none"]),
            ("BriefStyle", ts.union("BriefStyle"), ["fixed", "nova_ids"]),
            ("EvidenceStatus", ts.union("EvidenceStatus"),
             ["saved", "disabled", "unavailable"]),
            ("SoilMode", ts.union("SoilMode"), list(contract.SOIL_MODES)),
            ("MountCase", ts.union("MountCase"), list(contract.MOUNT_VALUES)),
        ]
        diffs = [diff([a] if not isinstance(a, list) else a,
                      [b] if not isinstance(b, list) else b, name)
                 for name, a, b in pairs]
        return {"actual": diffs,
                "checks": [check(row["label"] + " matches the backend", row["same_set"],
                                 row) for row in diffs]}

    rec.probe("drift/enums_values", claim="Every scalar enum and the contract version "
              "agree between the browser and the backend.", request={
                  "file": "web/src/contracts.ts",
                  "compare": ["CONTRACT_VERSION", "ActionSeverity", "WeatherSource",
                              "TelemetrySource", "BriefStyle", "EvidenceStatus",
                              "SoilMode", "MountCase"]},
              expected={"all eight agree": True},
              pass_condition=["each union equals the backend's value set"],
              severity="critical", run=enum_values)

    def result_shape():
        answer = client.request("POST", "/v1/runs", preset_body())
        body = answer.get("json") or {}
        groups = [
            ("RunResult", ts.fields("RunResult"), list(body)),
            ("SourceBlock", ts.fields("SourceBlock"), list(body.get("source") or {})),
            ("HistoryDay", ts.fields("HistoryDay"),
             list((body.get("history_days") or [{}])[0])),
            ("ForecastHour", ts.fields("ForecastHour"),
             list((body.get("forecast") or [{}])[0])),
            ("BackupBlock", ts.fields("BackupBlock"), list(body.get("backup") or {})),
            ("WashBlock", ts.fields("WashBlock"), list(body.get("wash") or {})),
            ("ShiftBlock", ts.fields("ShiftBlock"), list(body.get("shift") or {})),
            ("BriefBlock", ts.fields("BriefBlock"), list(body.get("brief") or {})),
            ("EvidenceBlock", ts.fields("EvidenceBlock"), list(body.get("evidence") or {})),
            ("ActionBlock", ts.fields("ActionBlock"), list(body.get("action") or {})),
        ]
        diffs = [diff(a, b, name) for name, a, b in groups]
        return {"actual": {"status": answer["status"], "diffs": diffs},
                "checks": [check(row["label"] + " field set matches the wire",
                                 row["same_set"], row) for row in diffs]}

    rec.probe("drift/result_shape", claim="Every block of a real preset result carries "
              "exactly the fields contracts.ts declares, no more and no fewer.",
              request={"method": "POST", "path": "/v1/runs",
                       "body": preset_body(),
                       "compare": "interfaces RunResult, SourceBlock, HistoryDay, "
                                  "ForecastHour, BackupBlock, WashBlock, ShiftBlock, "
                                  "BriefBlock, EvidenceBlock, ActionBlock"},
              expected={"every interface field set matches": True},
              pass_condition=["for each block, the declared fields and the emitted "
                              "keys are the same set"],
              severity="critical", run=result_shape)

    def health_shape():
        body = client.request("GET", "/v1/health").get("json") or {}
        row = diff(ts.fields("HealthResponse"), list(body), "HealthResponse")
        return {"actual": row,
                "checks": [check("HealthResponse matches the wire", row["same_set"], row)]}

    rec.probe("drift/health_shape", claim="The health body matches the browser's "
              "HealthResponse interface.", request={"method": "GET",
                                                    "path": "/v1/health"},
              expected={"field set matches": True},
              pass_condition=["the declared fields and the emitted keys are the same set"],
              severity="high", run=health_shape)

    def import_shapes():
        key = ctx.key("drift/import-shapes")
        accepted = client.request("POST", "/v1/imports", import_body(),
                                  headers(SESSION_A, key)).get("json") or {}
        status_body = client.request(
            "GET", "/v1/imports/" + str(accepted.get("import_id")),
            headers(SESSION_A)).get("json") or {}
        accepted_row = diff(ts.fields("ImportAccepted"), list(accepted), "ImportAccepted")
        status_row = diff(ts.fields("ImportStatus"), list(status_body), "ImportStatus")
        declared_type = ts.field_type("ImportAccepted", "status")
        covered = ts.values_of(declared_type)
        produced = sorted({str(value) for value in
                           (accepted.get("status"), status_body.get("status"))
                           if value is not None})
        status_row["declared_status_values"] = ts.union("ImportStatusValue")
        status_row["produced_status_values"] = produced
        status_row["ImportAccepted.status declared as"] = declared_type
        return {"actual": {"accepted": accepted, "status_body": status_body,
                           "diffs": [accepted_row, status_row]},
                "checks": [
                    check("ImportAccepted keys match", accepted_row["same_set"],
                          accepted_row),
                    check("ImportStatus keys match", status_row["same_set"], status_row),
                    check("ImportAccepted.status is declared as a union that covers "
                          "every value the 202 body carries",
                          bool(covered) and all(value in covered for value in produced),
                          {"declared_as": declared_type, "covered": covered,
                           "produced": produced}),
                    check("every status the backend produced is declared in the browser "
                          "union", all(value in ts.union("ImportStatusValue")
                                       for value in produced),
                          {"produced": produced,
                           "declared": ts.union("ImportStatusValue")}),
                ]}

    rec.probe("drift/import_shapes", claim="The import bodies match their interfaces, "
              "and the 202 status the backend really returns is covered by the "
              "browser's declared type.", request={
                  "method": "POST", "path": "/v1/imports",
                  "headers": headers(SESSION_A, "<key: drift/import-shapes>"),
                  "body": import_body(),
                  "compare": "ImportAccepted, ImportStatus, ImportStatusValue"},
              expected={"keys match": True, "declared union covers produced values": True},
              pass_condition=["both interfaces match the wire",
                              "ImportAccepted.status is a union, not a single literal",
                              "every produced status is declared in the browser"],
              severity="high", run=import_shapes,
              note="The 202 body carries REFUSED whenever the gate refuses at once, so "
                   "the declaration has to admit it. Runtime behaviour is unchanged.")

    def evidence_item_shape():
        body = client.request("GET", "/v1/evidence",
                              headers(SESSION_A)).get("json") or {}
        declared = ts.fields("EvidenceItem")
        backend = list(store.EVIDENCE_FIELDS)
        row = diff(declared, backend, "EvidenceItem")
        return {"actual": {"declared": declared, "backend_fields": backend,
                           "wire": body},
                "checks": [check("EvidenceItem matches store.EVIDENCE_FIELDS",
                                 row["same_set"], row)]}

    rec.probe("drift/evidence_item", claim="The evidence item the browser renders has "
              "exactly the fields the store writes.", request={
                  "method": "GET", "path": "/v1/evidence",
                  "headers": headers(SESSION_A),
                  "compare": "EvidenceItem against store.EVIDENCE_FIELDS"},
              expected={"field set matches": True},
              pass_condition=["the declared fields and the stored fields are the same set"],
              severity="medium", run=evidence_item_shape)

    def error_envelope_shape():
        answer = client.request("POST", "/v1/runs", {"v": 2})
        body = answer.get("json") or {}
        declared = ts.fields("ErrorEnvelope")
        inner = list((body.get("error") or {}))
        return {"actual": {"declared": declared, "wire": body},
                "checks": [
                    check("the envelope has v and error only",
                          sorted(body) == ["error", "v"], sorted(body)),
                    check("the inner keys are code, field, message",
                          sorted(inner) == ["code", "field", "message"], inner),
                    check("the declared interface names both levels",
                          "v" in declared and "error" in declared, declared),
                ]}

    rec.probe("drift/error_envelope", claim="The error envelope is the shape the client "
              "parses, at both levels.", request={
                  "method": "POST", "path": "/v1/runs", "body": {"v": 2},
                  "compare": "ErrorEnvelope"},
              expected={"keys": ["error", "v"], "error keys": ["code", "field",
                                                               "message"]},
              pass_condition=["the outer keys are v and error",
                              "the inner keys are code, field and message"],
              severity="high", run=error_envelope_shape)

    def constants_agree():
        declared = {
            "CONTRACT_VERSION": ts.version(),
            "CSV_MAX_ROWS(ts absent, backend)": None,
        }
        backend = {"CONTRACT_VERSION": contract.CONTRACT_VERSION,
                   "CSV_MAX_ROWS": contract.CSV_MAX_ROWS,
                   "IMPORT_MAX_ROWS": contract.IMPORT_MAX_ROWS,
                   "IMPORT_MAX_BYTES": contract.IMPORT_MAX_BYTES}
        return {"actual": {"ts_constants": ts.constants, "backend": backend},
                "checks": [
                    check("CONTRACT_VERSION agrees", declared["CONTRACT_VERSION"] ==
                          backend["CONTRACT_VERSION"], backend["CONTRACT_VERSION"]),
                    check("the browser does not declare a row cap that disagrees",
                          not any(key for key in ts.constants if "MAX_ROWS" in key)
                          or ts.constants.get("CSV_MAX_ROWS") == backend["CSV_MAX_ROWS"],
                          {key: value for key, value in ts.constants.items()
                           if "MAX" in key}),
                ]}

    rec.probe("drift/constants", claim="Numeric contract constants that exist on both "
              "sides agree.", request={"compare": "CONTRACT_VERSION and any row caps"},
              expected={"CONTRACT_VERSION": 1},
              pass_condition=["the version agrees", "no row cap is declared twice with "
                              "different values"],
              severity="low", run=constants_agree,
              note=json.dumps({"ts_constant_names": sorted(ts.constants)}))
