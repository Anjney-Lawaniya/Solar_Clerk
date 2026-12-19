"""Suite 11: services and deployment.

The deployed API and the judge page are the things a reader actually touches, and
nothing in suite 1 ever left 127.0.0.1. This suite compares the deployed stack with
the working tree field by field, checks the browser contract against what the
deployed Lambda can emit, checks CORS from the GitHub Pages origin specifically,
checks the error envelope, and states plainly what needs AWS credentials.

Three rules, the same as suite 1: the declaration is on disk before the probe runs,
a probe that cannot run here is SKIPPED with its reason, and nothing is marked PASS
unless it was observed on this machine tonight.

Order matters. The meta-probes run first: they prove the comparators below can
fail. The reachability probe runs next, because every other deployed probe degrades to
a SKIP when the network is not there.
"""

from __future__ import annotations

from . import build, cors, drift, envelope, meta, parity, reach, store_gated

SUITE = {
    "number": 11,
    "id": "s11_services",
    "title": "Services and deployment",
    "module": "qa.suites.s11",
    "built": True,
    "requires": [],
    "covers": "deployed API versus the local build field by field, the browser "
              "contract against every enum and status the deployed Lambda can emit, "
              "CORS from the Pages origin, the Lambda error envelope, the timeout "
              "budget, whether the deployed build matches main, and the AWS-gated "
              "paths as SKIPs with their reason",
}

PARTS = (meta, reach, parity, drift, cors, envelope, build, store_gated)


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
