"""Suite 14: security and cost abuse.

The API is public and has no login. The question this suite answers is the one a
judge asks before clicking a stranger's link: can somebody else's traffic cost the
owner money, and can it reach anything private?

Four parts:

    abuse   the local server, hammered the way a stranger would
    bundle  the built page, git history and npm: secrets, eval, inline script, audit
    live    the deployed API, asked eleven questions and no more
    meta    proof that the scanners in this suite can fail

The live part is deliberately small. It is the deployed endpoint the Pages build
points at, and every request is a Lambda invocation on somebody's bill, so the suite
sends one run, one import, one evidence write and eight health checks per run, and
records the count it sent.
"""

from __future__ import annotations

from . import abuse, bundle, live, meta

SUITE = {
    "number": 14,
    "id": "s14_security_cost",
    "title": "Security and cost abuse",
    "module": "qa.suites.s14",
    "built": True,
    "requires": [],
    "covers": "rate limits, request size caps, concurrency, the AI budget, anonymous "
              "reaches, secrets in the bundle and in git history, npm audit, eval and "
              "inline script, CSP, bucket listing, and the deployed API",
}

PARTS = (abuse, bundle, live, meta)


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
