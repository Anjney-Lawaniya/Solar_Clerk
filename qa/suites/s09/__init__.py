"""Suite 9: performance and resource.

Every probe here asserts a number, so a regression has a threshold to fail against.
The numbers come from three places: the built bundle's real bytes, a headless browser
driving the real page over a throttled connection, and the real backend answering the
requests a user would send.

Two numbers the suite cannot invent are named honestly: "first paint on 3G" is the
browser's own paint entry under Chrome's Slow 3G profile, and "the chart with 100k
rows" is the shipped chart code given a replay with 100k forecast hours. The second
input cannot arrive through the API (the CSV cap is 31 rows), so that probe measures
what the chart does when it is handed more than it should ever see, and says so.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import meta, perf

SUITE = {
    "number": 9,
    "id": "s09_performance",
    "title": "Performance and resource",
    "module": "qa.suites.s09",
    "built": True,
    "requires": [],
    "covers": "bundle bytes, first paint unthrottled and on Slow 3G, the interactive "
              "budget, the chart with 72 and with 100k rows, the print path, backend "
              "latency, peak memory on a large CSV, and the existing tests' wall time",
}

PARTS = (perf, meta)


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
