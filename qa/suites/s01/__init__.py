"""Suite 1: the API surface.

Six parts, run in this order because later parts reuse state earlier parts leave
behind (a session with receipts, a job in a given state):

    routes      the five routes, methods, paths, CORS, and the two offline labels
    validation  the status matrix and malformed bodies
    imports     the import state machine, idempotency, import id abuse
    drift       contracts.ts against what the backend really emits
    evidence    the append-once receipts and their bounds
    variant     the same routes with the AI budget at zero and evidence off
"""

from __future__ import annotations

from . import (bounds, drift, evidence, imports, meta, routes, validation,
               variant, wire)

PARTS = (routes, wire, validation, bounds, imports, drift, evidence,
         variant, meta)

# The descriptor the runner reads. The ordinal comes from the folder name, so this
# dict never has to be kept in step with the registry.
SUITE = {
    "id": "s01_api_surface",
    "title": "API surface",
    "covers": "every route, the status matrix, malformed bodies, the import state "
              "machine, idempotency, import id abuse, and the response shape against "
              "web/src/contracts.ts",
}


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
