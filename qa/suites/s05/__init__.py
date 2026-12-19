"""Suite 5: frontend breakage, driven through a real browser.

The page is built from web/ with the API base pointed at this run's backend, served
from a static server, and driven by Playwright. Every /v1 answer is supplied by the
suite, so a probe decides exactly what the wire says without editing the build.

Four parts:

    meta           the detectors can fail: console, uncaught error, the undefined/NaN
                   scan, the per-section render check, and the mutation plumbing
    wire_mutations one field of the result mutated at a time (every field in the
                   inventory, every mutation that applies to it), then every enum
                   value, then the body as a whole and the array bounds
    environment    offline, slow link, refresh mid flight, corrupt and full storage
    print_sheet    the print stylesheet judged as a rendered PDF

A run with no FAIL clears the suite. A console error on any path fails the suite,
because the probes assert it per path and the aggregate probe asserts it over all of
them.

What this suite does not do: no pixel comparison, no other browser engine, no screen
reader, no live model and no deployed API. Cross-browser and screen-reader behaviour
are named in the report as uncovered rather than implied.
"""

from __future__ import annotations

import time
import traceback

from . import environment, meta, print_sheet, wire_mutations
from .browser import Rig, Spec, declare

SUITE = {
    "number": 5,
    "id": "s05_frontend_breakage",
    "title": "Frontend breakage",
    "module": "qa.suites.s05",
    "built": True,
    "requires": ["playwright"],
    "covers": "the built page in a real browser: every wire field mutated one at a "
              "time, every enum value, offline, slow link, refresh mid flight, "
              "corrupt and full storage, and the print stylesheet as a PDF",
}

PARTS = (meta, wire_mutations, environment, print_sheet)


def run(ctx, rec):
    rig = None
    baseline = None
    skip = ""
    try:
        baseline, source = wire_mutations.baseline_body(ctx)
        rig = Rig.get(ctx)
        rig.baseline = baseline
        rig.start()
        ctx.closers.append(rig.stop)
        print("        page " + rig.url + " -> " + rig.api_base, flush=True)
        for note in rig.notes:
            print("        " + note, flush=True)
        print("        baseline " + source, flush=True)
    except Exception as error:
        skip = "the browser rig could not start: " + str(error)[:800]
        print("        " + skip, flush=True)
        rig = None

    specs = []
    for part in PARTS:
        name = part.__name__.rsplit(".", 1)[-1]
        try:
            specs.extend(part.specs(ctx, rig, baseline))
        except Exception:
            detail = traceback.format_exc(limit=4)
            print("        " + name + " specs failed: " + detail.splitlines()[-1], flush=True)
            specs.append(Spec(
                "suite/" + name + "_specs",
                "The " + name + " part of suite 5 builds its probe list.",
                {"part": name},
                {"probes": "declared"},
                ["the part declares its probes"],
                "critical",
                lambda detail=detail: (_ for _ in ()).throw(RuntimeError(detail))))

    print("        " + str(len(specs)) + " probes declared", flush=True)
    started = time.monotonic()
    for index, spec in enumerate(specs, start=1):
        declare(rec, spec, skip)
        if index % 50 == 0:
            print("        %d/%d probes, %.1fs" % (index, len(specs),
                                                   time.monotonic() - started), flush=True)
    print("        %d probes in %.1fs" % (len(specs), time.monotonic() - started), flush=True)
