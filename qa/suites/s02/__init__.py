"""Suite 2: the planner and the physics under it.

Four parts, in dependency order: the battery accounting first (every other answer
is built on it), then tonight's window and target, then the action code, then
tomorrow's shift and the wash.
"""

from __future__ import annotations

from . import action, daylight, simulate, tonight

PARTS = (simulate, tonight, action, daylight)

SUITE = {
    "id": "s02_planner_math",
    "title": "Planner and physics math",
    "covers": "hand computed reference cases for the battery accounting, the outage "
              "window, the pre-charge target, the shift and the wash; energy "
              "conservation and monotonicity; every action code; adversarial inputs; "
              "clock independence; three meta probes that prove the assertions can fail",
}


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
