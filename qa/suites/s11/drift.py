"""Contract drift, one probe per enum and one per value.

The browser and the API each declare the same enums in a different language, and
nothing at runtime compares them. A value the backend can emit and the browser does
not accept is a blank panel for a judge; a value only the browser knows is a branch
nobody can reach. So every value gets its own probe: if the contract lists twelve
warning codes, there are twelve probes, and each one can fail on its own.

`backend/api.py` has four wire enums with no named constant, enforced only by an
assertion inside `verify_wire`. Those are read out of the assertion text, with the
line number recorded, rather than copied into this file where they could go stale.
"""

from __future__ import annotations

import re

from qa.harness.probe import Skip

from .contract_sets import PAIRS, Contract
from .helpers import check, flaw, value_accepted


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", str(text)).strip("_")


def run(ctx, rec):
    contract = Contract(ctx)

    for pair in PAIRS:
        name = pair["name"]
        browser = contract.browser(pair)
        try:
            backend, source = contract.backend(pair)
        except KeyError as error:
            reason = "the backend side of %s could not be read: %s" % (name, error)
            rec.probe("s11/contract_%s_set" % name,
                      claim="The browser and the backend declare the same %s values." % name,
                      request={"enum": name, "ts": "web/src/contracts.ts"},
                      expected={"sets_equal": True}, pass_condition=["both sides can be read"],
                      severity="high", run=lambda reason=reason: (_ for _ in ()).throw(Skip(reason)))
            continue

        def enum_set(pair=pair, name=name, browser=browser, backend=backend, source=source):
            only_ts = [value for value in browser if value not in backend]
            only_backend = [value for value in backend if value not in browser]
            checks = [
                check("the browser declares the enum", bool(browser), browser),
                check("the backend declares the enum", bool(backend), backend),
                check("no backend value is missing from the browser contract",
                      not only_backend, only_backend),
            ]
            flaws = [flaw("the browser accepts %s, which the backend never produces" % only_ts,
                          bool(only_ts))]
            return {"actual": {"browser": browser, "backend": backend,
                               "only_in_browser": only_ts, "only_in_backend": only_backend,
                               "backend_source": source,
                               "ts_file": str(contract.ts_path)},
                    "checks": checks, "flaws": flaws}

        rec.probe("s11/contract_%s_set" % name,
                  claim="web/src/contracts.ts and the shipped backend declare the same set of "
                        "%s values." % name,
                  request={"enum": name, "ts": "web/src/contracts.ts", "backend": pair["backend"]},
                  expected={"sets_equal": True, "only_in_backend": []},
                  pass_condition=["no value the backend can emit is missing from the browser contract"],
                  severity="critical", run=enum_set)

        for value in backend:
            def one(value=value, name=name, browser=browser, backend=backend, source=source):
                checks = [
                    check("%s is declared in web/src/contracts.ts" % value,
                          value_accepted(value, browser), browser),
                    check("%s is produced by %s" % (value, source),
                          value_accepted(value, backend), backend),
                ]
                return {"actual": {"value": value, "in_browser": value in browser,
                                   "in_backend": value in backend,
                                   "browser_set": browser, "backend_source": source},
                        "checks": checks}

            rec.probe("s11/contract_%s_%s" % (name, _slug(value)),
                      claim="The browser contract accepts %s.%s, a value the backend can emit."
                            % (name, value),
                      request={"enum": name, "value": value, "ts": "web/src/contracts.ts",
                               "backend": pair["backend"]},
                      expected={"in_browser": True, "in_backend": True},
                      pass_condition=["the value is declared in the browser contract",
                                      "the backend can produce the value"],
                      severity="high", run=one)

    # The status mapping the browser relies on: PROCESSING is a store state, and the
    # wire is documented as carrying only PENDING / REVIEW_REQUIRED / REFUSED.
    def processing_mapping():
        text = contract.api_text
        match = re.search(r'if body\.get\("status"\) == "PROCESSING":\s*\n\s*body = dict\(body, '
                          r'status="([A-Z_]+)"\)', text)
        store_statuses = contract.backend({"backend": "store.IMPORT_STATUSES",
                                           "how": "constant"})[0]
        mapped = match.group(1) if match else None
        checks = [
            check("store.IMPORT_STATUSES contains PROCESSING", "PROCESSING" in store_statuses,
                  store_statuses),
            check("backend/api.py maps PROCESSING to a documented wire value", mapped == "PENDING",
                  mapped),
            check("the browser accepts the mapped value",
                  mapped in contract.ts.union("ImportStatusValue"),
                  contract.ts.union("ImportStatusValue")),
        ]
        return {"actual": {"stored_statuses": store_statuses, "wire_value_for_processing": mapped,
                           "browser_statuses": contract.ts.union("ImportStatusValue"),
                           "line": contract.line_of('== "PROCESSING"')},
                "checks": checks}

    rec.probe("s11/contract_import_status_mapping",
              claim="A claimed import reads PROCESSING in the store and PENDING on the wire, "
                    "and the browser accepts the value it is given.",
              request={"file": "backend/api.py", "function": "_import_status",
                       "store": "backend/store.py IMPORT_STATUSES"},
              expected={"processing_on_wire": "PENDING"},
              pass_condition=["the store can hold PROCESSING",
                              "api.py maps it to PENDING", "the browser accepts PENDING"],
              severity="high", run=processing_mapping)
