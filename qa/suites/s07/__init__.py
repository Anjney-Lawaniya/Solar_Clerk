"""Suite 7: hostile input.

Four parts:

    csv        the shipped CSV parser against injection, quoting, CRLF, mixed
               delimiters, a hundred thousand rows, and both sides of the row bound
    json_body  hostile JSON through the API: 100k rows, Infinity, NaN, an overflowing
               exponent, -0.0, prototype keys, 10k strings, Devanagari, RTL, zero width
               characters, emoji, an XSS payload in every string, and liveness after
    dom        the page source: no HTML sink at all, and every string that reaches the
               screen goes through textContent
    meta       every named hostile class covered, the assertions proven able to fail,
               and the row bound observed on both sides

"Survives" here means a documented refusal with a bounded message, no crash, and a
server still serving afterwards. "Nothing executes" means no payload is echoed into a
response and no HTML sink exists on the page. A browser is suite 5; the page checks
here are source assertions and say so.
"""

from __future__ import annotations

from . import csv, dom, json_body, meta

PARTS = (csv, json_body, dom, meta)

SUITE = {
    "number": 7,
    "id": "s07_hostile_input",
    "title": "Hostile input",
    "module": "qa.suites.s07",
    "built": True,
    "requires": [],
    "covers": "CSV injection, quoting, CRLF, mixed delimiters, 100k rows and both sides "
              "of the 31 row bound through the shipped parser; hostile JSON through the "
              "API (100k rows, Infinity, NaN, an overflowing exponent, -0.0, prototype "
              "keys, 10k strings, Devanagari, RTL, zero width, emoji, XSS in every "
              "string); the page's HTML sinks by source scan; and coverage of every "
              "named hostile class with the assertions proven able to fail",
}


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
