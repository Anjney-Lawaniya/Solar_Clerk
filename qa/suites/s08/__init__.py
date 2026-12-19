"""Suite 8: reproducibility from zero.

This is the suite that does what a judge does: takes a fresh checkout, follows
nothing but the README, and finds out whether the thing builds and runs. Every probe
here runs in a clone under the run folder, never in the working copy, so nothing it
does can be excused by a file the working copy happens to have.

A step that needs a human, an undocumented flag or a network round trip is reported
as what it is. Only two things are ever SKIPPED: a clone from the remote when the
machine has no network (a local clone still proves the build), and the documented
interpreter when it is not installed (the probes then run under the one that is).
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from . import build, meta

SUITE = {
    "number": 8,
    "id": "s08_reproducibility",
    "title": "Reproducibility",
    "module": "qa.suites.s08",
    "built": True,
    "requires": [],
    "covers": "a fresh clone built by following only the README: python deps, npm ci, "
              "the frontend build, the backend selfcheck, the tests, the replay, the "
              "fixtures, the deploy dry run and the documented server",
}

PARTS = (build, meta)


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
