"""Suite 4: failure honesty.

Four parts:

    deps      kill each dependency in turn - live weather, the archive, the AI, the
              AI budget, the evidence store, the store itself, the preset file and the
              pinned fixture - and judge what comes back
    honesty   the wire vocabulary: the import state matrix, the refusal shape, the
              evidence status enum, and a scan of every body this suite received
    page      what the shipped page says on a failure: the code, the field, the
              message, and the branch that decides a receipt was saved
    meta      every documented error code observed, and proof the assertions can fail

The claim this suite exists for: the app never claims success on a failed call, never
shows a raw stack trace, never leaks an internal status the contract does not define,
and every failure names what actually failed. A body that breaks any of those is a
FAIL, not a note.
"""

from __future__ import annotations

from . import deps, honesty, meta, page

PARTS = (deps, honesty, page, meta)

SUITE = {
    "number": 4,
    "id": "s04_failure_honesty",
    "title": "Failure honesty",
    "module": "qa.suites.s04",
    "built": True,
    "requires": [],
    "covers": "each dependency killed in turn (live weather, archive, AI, AI budget, "
              "evidence store, the store itself, the preset file, the pinned fixture), "
              "the import state matrix including the internal PROCESSING claim, the "
              "refusal and evidence vocabularies, a scan of every response body for "
              "tracebacks and internal tokens, the page copy for every error and "
              "refusal, and coverage of all five documented error codes",
}


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
