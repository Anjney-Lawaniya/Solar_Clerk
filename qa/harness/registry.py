"""The fifteen suites and which of them exist yet.

A suite that is registered but not built is listed in the summary as NOT_BUILT.
That is deliberate: the report says what it does not cover instead of implying a
green run means everything was tested.
"""

from __future__ import annotations

SUITES = [
    {"number": 1, "id": "s01_api_surface", "title": "API surface",
     "module": "qa.suites.s01", "built": True,
     "covers": "every route, status matrix, malformed bodies, import state machine, "
               "idempotency, import id abuse, response shape against contracts.ts"},
    {"number": 2, "id": "s02_planner_math", "title": "Planner and physics math",
     "module": None, "built": False,
     "covers": "hand computed reference cases, energy conservation, monotonicity, "
               "adversarial inputs, clock independence"},
    {"number": 3, "id": "s03_model_responses", "title": "Model responses",
     "module": None, "built": False,
     "covers": "ten image fixtures through the parser and the refusal path, no live model"},
    {"number": 4, "id": "s04_failure_honesty", "title": "Failure honesty",
     "module": None, "built": False,
     "covers": "kill each dependency and check the copy says what actually failed"},
    {"number": 5, "id": "s05_frontend_breakage", "title": "Frontend breakage",
     "module": None, "built": False,
     "covers": "real browser, one wire field mutated at a time, console errors fail the suite"},
    {"number": 6, "id": "s06_time_calendar", "title": "Time and calendar",
     "module": None, "built": False,
     "covers": "midnight and year boundaries, leap day, duplicate midnight labels, 72h edges"},
    {"number": 7, "id": "s07_hostile_input", "title": "Hostile input",
     "module": None, "built": False,
     "covers": "CSV injection, 100k rows, XSS payloads through every string, prototype pollution"},
    {"number": 8, "id": "s08_reproducibility", "title": "Reproducibility",
     "module": None, "built": False,
     "covers": "fresh clone build, pinned install, byte identical replay output"},
    {"number": 9, "id": "s09_performance", "title": "Performance and resource",
     "module": None, "built": False,
     "covers": "100k row CSV, chart render, throttled cold load, print of the full horizon, bundle size"},
    {"number": 10, "id": "s10_claims", "title": "Claims versus behaviour",
     "module": None, "built": False,
     "covers": "every claim in the README and the writeup checked against the running code"},
    {"number": 11, "id": "s11_services", "title": "Services and deployment",
     "module": None, "built": False,
     "covers": "deployed API versus local field by field, contract drift, Lambda budget, cold start"},
    {"number": 12, "id": "s12_judge_path", "title": "Judge path end to end",
     "module": None, "built": False,
     "covers": "the exact clicks a judge makes, from the link to the printed sheet"},
    {"number": 13, "id": "s13_language_a11y", "title": "Language and accessibility",
     "module": None, "built": False,
     "covers": "Hindi end to end, Devanagari fit in the sheet, keyboard only, contrast, labels"},
    {"number": 14, "id": "s14_security_cost", "title": "Security and cost abuse",
     "module": None, "built": False,
     "covers": "rate limiting, request size caps, no keys in the bundle, npm audit, bucket listing"},
    {"number": 15, "id": "s15_mutation", "title": "Mutation testing",
     "module": None, "built": False,
     "covers": "mutate shipped code in a scratch copy and require the existing 104 tests to fail"},
]


def built_suites() -> list:
    return [suite for suite in SUITES if suite["built"] and suite["module"]]


def by_number(number: int) -> dict:
    for suite in SUITES:
        if suite["number"] == int(number):
            return suite
    raise KeyError(number)
