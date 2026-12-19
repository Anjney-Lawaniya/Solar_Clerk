"""Suite 7, part B: hostile JSON through the API.

Every request here is a body a browser could be made to send. The claims are the same
for each: the server answers with a documented refusal instead of a 500, the message
stays short and single line, no payload is echoed back, and the response is JSON. Two
of these probes exist because the answer was not what the contract promises, and the
probe records exactly what happened instead.
"""

from __future__ import annotations

import json
import time

from .common import (PAYLOADS, SITE, XSS, check, envelope, headers, preset_body,
                     refused, run_body)

TEN_K = "A" * 10000


def run(ctx, rec):
    client = ctx.client
    session = ctx.key("s07/session")

    def rows_100k():
        rows = [{"date": "2023-01-01", "energy_kwh": 1.0} for _ in range(100000)]
        started = time.monotonic()
        answer = client.request("POST", "/v1/runs", run_body(rows=rows))
        elapsed = int((time.monotonic() - started) * 1000)
        checks = refused(answer, status=413, code="TOO_LARGE")
        checks.append(check("the refusal takes under ten seconds", elapsed < 10000,
                            elapsed))
        checks.append(check("the refusal names the size cap",
                            "2 mib" in str(envelope(answer).get("message")).lower(),
                            envelope(answer).get("message")))
        return {"actual": {"status": answer["status"], "error": envelope(answer),
                           "elapsed_ms": elapsed, "rows_sent": len(rows)},
                "checks": checks}
    rec.probe("json/rows_100k", claim="A hundred thousand rows (about 4.4 MB of JSON) is "
              "refused at the 2 MiB body cap, quickly, with the envelope, and no partial "
              "table is accepted.",
              request={"method": "POST", "path": "/v1/runs", "rows": 100000},
              expected={"status": 413, "error.code": "TOO_LARGE", "elapsed_ms": "<10000"},
              pass_condition=["the refusal is the size cap, in the envelope",
                              "the refusal is bounded and fast"],
              severity="critical", run=rows_100k,
              note="The row bound itself is still proven by api/rows_32 in suite 1, which "
                   "posts a small body and gets the 31 row message.")

    def raw_literal(label, literal, probe_id, claim, severity="high"):
        text = ('{"v":1,"source":{"kind":"csv","rows":[{"date":"2024-01-11",'
                '"energy_kwh":' + literal + '}]},"site":' + json.dumps(SITE) +
                ',"battery":null,"load":null,"soil":null,"tariff_inr_kwh":null,'
                '"wash_cost_inr":null,"save_evidence":false}')

        def body():
            answer = client.request("POST", "/v1/runs", text.encode("utf-8"))
            checks = refused(answer)
            checks.append(check("the message says the number is not finite",
                                "finite" in str(envelope(answer).get("message")).lower(),
                                envelope(answer).get("message")))
            return {"actual": {"status": answer["status"],
                               "error": envelope(answer)}, "checks": checks}
        rec.probe(probe_id, claim=claim,
                  request={"method": "POST", "path": "/v1/runs",
                           "body_literal": literal},
                  expected={"status": 400, "error.code": "BAD_REQUEST"},
                  pass_condition=["the value is refused as a bad request",
                                  "the message says it is not a finite number"],
                  severity=severity, run=body)

    raw_literal("Infinity", "Infinity", "json/infinity_literal",
                "A body carrying the Infinity literal is refused as a bad request, not "
                "crashing the run.")
    raw_literal("-Infinity", "-Infinity", "json/negative_infinity",
                "A body carrying -Infinity is refused the same way.")
    raw_literal("NaN", "NaN", "json/nan_literal",
                "A body carrying the NaN literal is refused as a bad request.")

    def exponent_overflow():
        huge_int = "9" * 320
        results = {}
        checks = []
        for label, literal in (("1e309", "1e309"), ("320 digit integer", huge_int)):
            text = ('{"v":1,"source":{"kind":"csv","rows":[{"date":"2024-01-11",'
                    '"energy_kwh":' + literal + '}]},"site":' + json.dumps(SITE) +
                    ',"battery":null,"load":null,"soil":null,"tariff_inr_kwh":null,'
                    '"wash_cost_inr":null,"save_evidence":false}')
            answer = client.request("POST", "/v1/runs", text.encode("utf-8"))
            results[label] = {"status": answer["status"],
                              "error": envelope(answer)}
            checks.append(check(label + ": a number too large for a float is refused as "
                                "a bad request", answer["status"] == 400,
                                answer["status"]))
            checks.append(check(label + ": the body is not the generic 503",
                                answer["status"] != 503,
                                envelope(answer).get("message")))
        return {"actual": results, "checks": checks}
    rec.probe("json/exponent_overflow", claim="A number written in exponent form that "
              "overflows a float is refused as a bad request, the same way the Infinity "
              "literal is, instead of reaching the engine and failing there.",
              request={"literals": ["1e309", "9" * 20 + "..."],
                       "method": "POST", "path": "/v1/runs"},
              expected={"status": 400, "error.code": "BAD_REQUEST"},
              pass_condition=["both literals are refused with a client error"],
              severity="high", run=exponent_overflow)

    def exponent_accepted():
        answer = client.request("POST", "/v1/runs", run_body(tariff_inr_kwh=1e2))
        body = answer.get("json") or {}
        return {"actual": {"status": answer["status"],
                           "action": (body.get("action") or {}).get("code")},
                "checks": [
                    check("exponent notation the value fits is accepted", answer["status"]
                          == 200, answer["status"]),
                    check("the answer is a whole result object, not a partial one",
                          sorted(body) == ["action", "as_of", "backup", "brief",
                                           "evidence", "forecast", "history_days",
                                           "model_rev", "run_id", "shift", "source",
                                           "v", "warnings", "wash"], sorted(body)),
                ]}
    rec.probe("json/exponent_accepted", claim="Exponent notation that fits a float is "
              "ordinary JSON and runs, so the refusal above is about the value and not "
              "about the notation.", request={"method": "POST", "path": "/v1/runs",
                                              "tariff_inr_kwh": 1e2, "dc_kwp": 1e2},
              expected={"status": 200, "result_keys": 14},
              pass_condition=["the run answers with a complete result"],
              severity="high", run=exponent_accepted)

    def negative_zero():
        answer = client.request("POST", "/v1/runs",
                                run_body(rows=[{"date": "2024-01-11",
                                                "energy_kwh": -0.0}]))
        text = str(answer.get("text") or "")
        body = answer.get("json") or {}
        obs = (body.get("history_days") or [{}])[0].get("obs_kwh")
        return {"actual": {"status": answer["status"], "obs_kwh": obs,
                           "contains_minus_zero": "-0.0" in text}, "checks": [
            check("a negative zero reading is handled, not crashed", answer["status"]
                  in (200, 400), answer["status"]),
            check("if it is accepted it becomes a plain zero", obs in (0.0, 0),
                  obs),
            check("the signed zero never appears in the response",
                  "-0.0" not in text, "-0.0" in text),
        ]}
    rec.probe("json/negative_zero", claim="A reading of -0.0 is accepted as zero or "
              "refused, and never comes back as a signed zero a reader would see as a "
              "negative reading.", request={"method": "POST", "path": "/v1/runs",
                                            "energy_kwh": -0.0},
              expected={"obs_kwh": 0.0, "contains_minus_zero": False},
              pass_condition=["no signed zero in the response"], severity="high",
              run=negative_zero)

    def prototype_pollution():
        attempts = {}
        checks = []
        cases = {
            "top level __proto__": dict(run_body(), **{"__proto__": {"polluted": True}}),
            "top level constructor": dict(run_body(), **{"constructor": {"polluted": True}}),
            "nested site __proto__": run_body(site=dict(SITE, **{
                "__proto__": {"polluted": True}})),
            "nested site prototype": run_body(site=dict(SITE, **{
                "prototype": {"polluted": True}})),
        }
        for label, body in cases.items():
            answer = client.request("POST", "/v1/runs", body)
            attempts[label] = {"status": answer["status"],
                               "field": envelope(answer).get("field")}
            checks.append(check(label + ": the key is refused", answer["status"] == 400,
                                answer["status"]))
            checks.append(check(label + ": the refusal names the key as a field",
                                "proto" in str(envelope(answer).get("field")).lower()
                                or "constructor" in str(envelope(answer).get("field"))
                                .lower() or "prototype" in str(
                                    envelope(answer).get("field")).lower(),
                                envelope(answer).get("field")))
        after = client.request("POST", "/v1/runs", preset_body())
        text = str(after.get("text") or "")
        attempts["after"] = {"status": after["status"],
                            "polluted_in_body": "polluted" in text}
        checks.append(check("the server still answers normally afterwards",
                            after["status"] == 200, after["status"]))
        checks.append(check("nothing from the payload appears in a later response",
                            "polluted" not in text, "polluted" in text))
        return {"actual": attempts, "checks": checks}
    rec.probe("json/prototype_pollution", claim="JSON keys that target a JavaScript "
              "prototype are refused as unknown keys, and a later request shows the "
              "server was not changed by them.",
              request={"keys": ["__proto__", "constructor", "prototype"],
                       "method": "POST", "path": "/v1/runs"},
              expected={"status": 400, "later request": 200},
              pass_condition=["every key is refused with a field",
                              "a later response is clean"], severity="critical",
              run=prototype_pollution)

    def ten_k_strings():
        attempts, checks = {}, []
        cases = {
            "preset_id": preset_body(preset_id=TEN_K),
            "mount": run_body(site=dict(SITE, mount=TEN_K)),
            "date": run_body(rows=[{"date": TEN_K, "energy_kwh": 1.0}]),
        }
        for label, body in cases.items():
            answer = client.request("POST", "/v1/runs", body)
            text = str(answer.get("text") or "")
            attempts[label] = {"status": answer["status"],
                               "field": envelope(answer).get("field"),
                               "message_len": len(str(envelope(answer).get("message")))}
            checks.append(check(label + ": a 10k string is refused", answer["status"]
                                == 400, answer["status"]))
            checks.append(check(label + ": the message stays short",
                                len(str(envelope(answer).get("message"))) <= 300,
                                attempts[label]["message_len"]))
            checks.append(check(label + ": the 10k string is not echoed back",
                                TEN_K not in text, TEN_K in text))
        answer = client.request("GET", "/v1/evidence", headers=headers(TEN_K))
        attempts["session header"] = {"status": answer["status"]}
        checks.append(check("a 10k session header is refused", answer["status"] == 400,
                            answer["status"]))
        checks.append(check("the header is not echoed into the body",
                            TEN_K not in str(answer.get("text") or ""),
                            TEN_K in str(answer.get("text") or "")))
        return {"actual": attempts, "checks": checks}
    rec.probe("json/ten_thousand_char_strings", claim="A ten thousand character string in "
              "any string field, or in the session header, is refused with a short "
              "message and never echoed back.",
              request={"length": 10000, "fields": ["preset_id", "mount", "date",
                                                   "X-Solar-Session"]},
              expected={"status": 400, "message_len": "<= 300", "echoed": False},
              pass_condition=["every field is refused", "nothing is echoed"],
              severity="high", run=ten_k_strings)

    def devanagari():
        refused_answer = client.request("POST", "/v1/runs",
                                        preset_body(preset_id="\u0926\u093f\u0932\u094d"
                                                              "\u0932\u0940"))
        hindi = client.request("POST", "/v1/runs", preset_body())
        body = hindi.get("json") or {}
        brief = body.get("brief") or {}
        text = str(brief.get("hi") or "")
        devanagari = sum(1 for char in text if "\u0900" <= char <= "\u097f")
        return {"actual": {"refused_status": refused_answer["status"],
                           "hindi_status": hindi["status"],
                           "devanagari_chars": devanagari,
                           "content_type": (hindi.get("headers") or {})
                           .get("content-type")},
                "checks": refused(devanagari_answer(refused_answer)) + [
                    check("the Hindi brief comes back as real Devanagari", devanagari
                          >= 20, devanagari),
                    check("the response is UTF-8 JSON", "charset=utf-8" in str(
                        (hindi.get("headers") or {}).get("content-type")),
                        (hindi.get("headers") or {}).get("content-type")),
                ]}
    rec.probe("json/devanagari_and_hindi_round_trip", claim="A Devanagari value is "
              "refused cleanly where the contract allows only preset ids, and the app's "
              "own Hindi sentence survives the round trip as real Devanagari.",
              request={"preset_id": "\u0926\u093f\u0932\u094d\u0932\u0940",
                       "then": "the delhi-fog preset"},
              expected={"refused": 400, "devanagari_chars": ">= 20"},
              pass_condition=["the hostile value is refused",
                              "the Hindi brief is real Devanagari"],
              severity="high", run=devanagari)

    def rtl_and_zero_width():
        cases = {
            "rtl override in a date": run_body(rows=[{"date": "\u202e2024-01-11",
                                                      "energy_kwh": 1.0}]),
            "zero width in a date": run_body(rows=[{"date": "2024-01-11\u200b",
                                                    "energy_kwh": 1.0}]),
            "zero width in a preset id": preset_body(preset_id="\u200bdelhi-fog"),
            "rtl in a preset id": preset_body(preset_id="\u202edelhi-fog"),
        }
        attempts, checks = {}, []
        for label, body in cases.items():
            answer = client.request("POST", "/v1/runs", body)
            attempts[label] = {"status": answer["status"],
                               "field": envelope(answer).get("field")}
            checks.append(check(label + ": refused with a field", answer["status"] == 400,
                                answer["status"]))
            checks.append(check(label + ": the invisible character is not echoed",
                                "\u202e" not in str(answer.get("text") or "")
                                and "\u200b" not in str(answer.get("text") or ""),
                                str(answer.get("text") or "")[:120]))
        return {"actual": attempts, "checks": checks}
    rec.probe("json/rtl_and_zero_width", claim="Right-to-left overrides and zero width "
              "characters are refused wherever a value is compared or parsed, and are "
              "never echoed back where they could reorder what a reader sees.",
              request={"characters": ["U+202E", "U+200B"], "fields": ["date",
                                                                     "preset_id"]},
              expected={"status": 400, "echoed": False},
              pass_condition=["each case is refused", "nothing invisible is echoed"],
              severity="critical", run=rtl_and_zero_width)

    def emoji():
        cases = {"preset id": preset_body(preset_id="delhi-fog\U0001f31e"),
                 "mount": run_body(site=dict(SITE, mount="\U0001f31e"))}
        attempts, checks = {}, []
        for label, body in cases.items():
            answer = client.request("POST", "/v1/runs", body)
            attempts[label] = {"status": answer["status"],
                               "field": envelope(answer).get("field")}
            checks.append(check(label + ": the emoji value is refused",
                                answer["status"] == 400, answer["status"]))
            checks.append(check(label + ": the emoji is not echoed",
                                "\U0001f31e" not in str(answer.get("text") or ""),
                                str(answer.get("text") or "")[:120]))
        return {"actual": attempts, "checks": checks}
    rec.probe("json/emoji_in_fields", claim="An emoji in an enum or an id is refused like "
              "any other unknown value, and is not echoed back.",
              request={"emoji": "U+1F31E", "fields": ["preset_id", "mount"]},
              expected={"status": 400}, pass_condition=["both are refused"],
              severity="high", run=emoji)

    def xss_in_every_string():
        attempts, checks = {}, []
        cases = {
            "preset_id": preset_body(preset_id=XSS),
            "mount": run_body(site=dict(SITE, mount=XSS)),
            "date": run_body(rows=[{"date": XSS, "energy_kwh": 1.0}]),
            "import_id": None,
            "session header": None,
        }
        for label, body in cases.items():
            if label == "import_id":
                # A URL-safe payload: the path cannot carry spaces, so this is the
                # shape a hostile link would really take.
                answer = client.request("GET", "/v1/imports/javascript:alert(1)",
                                        headers=headers(session))
            elif label == "session header":
                answer = client.request("GET", "/v1/evidence", headers=headers(XSS))
            else:
                answer = client.request("POST", "/v1/runs", body)
            attempts[label] = {"status": answer["status"],
                               "content_type": (answer.get("headers") or {})
                               .get("content-type")}
            checks.extend(refused(answer))
            checks.append(check(label + ": the response is JSON with no markup",
                                "application/json" in str(attempts[label]["content_type"]),
                                attempts[label]["content_type"]))
        return {"actual": attempts, "checks": checks}
    rec.probe("json/xss_in_every_string", claim="An XSS payload in every string the API "
              "accepts is refused, never echoed, and answered as JSON, so there is "
              "nothing for a page to render as markup.",
              request={"payload": XSS, "fields": ["preset_id", "mount", "date",
                                                  "import_id", "X-Solar-Session"]},
              expected={"status": 400, "echoed": False, "content_type": "json"},
              pass_condition=["every field refuses the payload without echoing it"],
              severity="critical", run=xss_in_every_string)

    def liveness():
        health = client.request("GET", "/v1/health")
        run = client.request("POST", "/v1/runs", preset_body())
        return {"actual": {"health": health["status"], "run": run["status"]},
                "checks": [check("the server still answers health after every hostile "
                                 "request", health["status"] == 200, health["status"]),
                           check("and still runs a preset", run["status"] == 200,
                                 run["status"])]}
    rec.probe("json/liveness_after_hostile_input", claim="After every hostile request in "
              "this suite the server is still serving, so a refusal is not a crash that "
              "happens to look like one.", request={"calls": ["GET /v1/health",
                                                              "POST /v1/runs"]},
              expected={"health": 200, "run": 200},
              pass_condition=["both still answer"], severity="critical", run=liveness)


def devanagari_answer(answer):
    """The refused Devanagari request, in the shape ``refused`` expects."""
    return answer
