"""Suite 10: claims versus behaviour.

Every number, promise and limit that the README states is checked against what the
code and the running API actually do. A claim is a probe: the sentence is quoted in
the probe's claim field, the expected value is the sentence read as a number, and
the observed value comes from running the thing the sentence describes.

Order matters only in that the cheap static reads run first; every probe is
independent of the others.
"""

from __future__ import annotations

from . import claims, live, meta

SUITE = {
    "number": 10,
    "id": "s10_claims",
    "title": "Claims versus behaviour",
    "module": "qa.suites.s10",
    "built": True,
    "requires": [],
    "covers": "every number, limit, promise and AWS statement in README.md checked "
              "against the code and the running API, each with the exact sentence",
}

PARTS = (claims, live, meta)


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
