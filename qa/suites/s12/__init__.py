"""Suite 12: the judge path, end to end.

What a judge does, in order, against the deployed site: open the link in a fresh
profile, watch the first run land, click the recorded extraction, read every panel,
print the installer sheet, save a receipt, copy both languages, and then do it again in
the same session.

Two groups. The static probes need no browser: they check that the link, the bundle, the
stylesheet and the two recorded-extraction fixtures are really served, and that the
bundle is built against the API suite 11 tests. The browser probes drive a real
Chromium-family browser over the DevTools protocol with a throw-away profile, and every
click is a real pointer event at the element's own coordinates.

If no browser is installed, the browser group SKIPS with that reason and the static
group still reports. If the page falls back to its bundled replay because the API did
not answer, `s12/first_run_from_api` FAILS rather than passing on the fallback.
"""

from __future__ import annotations

from . import judge, static

SUITE = {
    "number": 12,
    "id": "s12_judge_path",
    "title": "Judge path end to end",
    "module": "qa.suites.s12",
    "built": True,
    "requires": [],
    "covers": "the judge link and its assets, a fresh-profile browser run of the exact "
              "clicks: first run from the deployed API, the recorded extraction, every "
              "panel, the printed sheet and its PDF, a saved receipt, both languages "
              "copied, a second run in the same session, and a meta-probe that proves the "
              "fault scanner can fail",
}


def run(ctx, rec):
    static.run(ctx, rec)
    judge.run(ctx, rec)
