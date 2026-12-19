"""Suite 15: mutation testing of the tests that already exist.

Copy the repository, break the shipped code on purpose in 38 small, meaningful ways,
run the 104 existing tests against each break, and report the breaks that survive. A
survivor is a hole in the tests, and each one is reported with its file, line and the
sentence that says what a user would see if that bug shipped.

Order: the copy, the baseline, the two controls, the mutations, the determinism check,
and finally the proof that the working tree is untouched.
"""

from __future__ import annotations

from . import runner

SUITE = {
    "number": 15,
    "id": "s15_mutation",
    "title": "Mutation testing",
    "module": "qa.suites.s15",
    "built": True,
    "requires": [],
    "covers": "38 line-level mutations of shipped code in a scratch copy, each run against "
              "the existing 104 tests, with the survivors reported as holes in the tests, "
              "plus two controls that prove the runner can tell a kill from a survivor",
}


def run(ctx, rec):
    runner.run(ctx, rec)
