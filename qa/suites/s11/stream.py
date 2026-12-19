#!/usr/bin/env python3
"""Run suites 11, 12 and 15 on their own, without touching any shared harness file.

    python qa/suites/s11/stream.py

Three suites were written in parallel with four others, and each stream was told to
write only inside its own folders. That means `qa/harness/registry.py` cannot be edited
here without clobbering another stream's entry. So this runner registers these three
suites in memory, at run time, and then does exactly what `qa/run_all.py` does: create
the venv, start the local backend, run each suite, write `summary.md`, `summary.json`,
`run_meta.json` and the report zip to the same Desktop folder, and print the same
table.

Once the registry carries the three entries, `python qa/run_all.py` runs them too, and
this file is just a shortcut. The exit code is always 0; a crashed probe is a FAIL of
that probe.

Nothing here edits a shipped file.
"""

from __future__ import annotations

import argparse
import platform
import shutil
import sys
import time
import traceback
from pathlib import Path

QA_DIR = Path(__file__).resolve().parents[2]
REPO = QA_DIR.parent
for entry in (str(REPO), str(QA_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from qa import run_all as harness                                   # noqa: E402
from qa.harness import registry                                     # noqa: E402
from qa.harness.context import Ctx                                  # noqa: E402
from qa.harness.probe import SuiteRecorder                          # noqa: E402
from qa.harness.server import Backend, install_requirements, venv_python  # noqa: E402
from qa.suites import s11, s12, s15                                 # noqa: E402

BANNER = "Solar Clerk QA: suites 11, 12, 15"
OURS = [s11.SUITE, s12.SUITE, s15.SUITE]

NOT_COVERED = [
    "Suite 11: every AWS-gated check is a SKIP with its reason (no credentials here). The "
    "Step Functions execution, the S3 object, the DynamoDB TTL and the CloudWatch log scan "
    "need AWS_PROFILE and boto3, and one of them needs a deliberate import.",
    "Suite 11: the CSV parity probe compares shape only. The local server runs behind a dead "
    "proxy on purpose, so it cannot reach the weather archive the deployed function reads.",
    "Suite 12: the browser is driven over the DevTools protocol in a fresh headless profile. "
    "The clipboard's own contents are not read back (a headless document has no focus), so the "
    "probe records the exact string the page hands to the clipboard API instead.",
    "Suite 12: the printed sheet is checked as print media plus a PDF render, not by sending it "
    "to a printer.",
    "Suite 15: mutations are applied to a scratch copy and judged by the four existing test "
    "files. A surviving mutation means the tests do not cover that behaviour, not that the "
    "behaviour is wrong.",
    "Suites 11 and 12 need the network. If the deployed API or the Pages site cannot be "
    "reached from this machine, their probes are SKIPPED with that reason and the run says so.",
]


def say(message: str = "") -> None:
    print(message, flush=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run the Solar Clerk QA suites 11, 12 and 15.")
    parser.add_argument("--repo", default=str(REPO), help="repository root")
    parser.add_argument("--out", default=None, help="report root (default: Desktop)")
    parser.add_argument("--only", default="", help="suite numbers, comma separated")
    parser.add_argument("--port", type=int, default=0, help="pin the local backend port")
    parser.add_argument("--keep-store", action="store_true", help="keep the store folder")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    repo = Path(args.repo).resolve()
    started = time.time()
    run_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(started))
    root = harness.report_root(args.out)
    run_dir = root / run_id
    log_dir = run_dir / "_server"
    store_dir = run_dir / "_store"
    for folder in (run_dir, log_dir, store_dir):
        folder.mkdir(parents=True, exist_ok=True)

    wanted = [int(part) for part in args.only.replace(" ", "").split(",") if part]
    for suite in OURS:
        for existing in registry.SUITES:
            if existing["number"] == suite["number"]:
                existing.update(suite)
                break
        else:
            registry.SUITES.append(dict(suite))

    suites_meta = []
    for suite in OURS:
        entry = dict(suite)
        entry["counts"], entry["records"] = {}, []
        if wanted and entry["number"] not in wanted:
            entry["built"] = False
        suites_meta.append(entry)

    say(BANNER + " " + run_id)
    say("repo   " + str(repo))
    say("output " + str(run_dir))

    harness_error = ""
    backend = None
    ctx = None
    python = sys.executable
    venv_note = pip_note = "not attempted"

    try:
        python, venv_note = venv_python(QA_DIR, say)
        say("venv   " + venv_note)
        pip_note = install_requirements(python, QA_DIR, say)
        say("deps   " + pip_note)
        backend = Backend(python, repo, log_dir, "backend", env_extra={
            "STORE_BACKEND": "file", "STORE_LOCAL_DIR": str(store_dir)},
            port=args.port or None)
        backend.start()
        say("server " + str(backend.host) + ":" + str(backend.port)
            + " (offline proxy, file store)")
        ctx = Ctx(repo=repo, run_dir=run_dir, store_dir=store_dir,
                  client=backend.client(), python=python, run_id=run_id,
                  log_dir=log_dir, host=backend.host)

        for suite in suites_meta:
            if not suite["built"] or not suite["module"]:
                continue
            recorder = SuiteRecorder(suite["id"], suite["title"], run_dir / suite["id"])
            say("")
            say("suite " + str(suite["number"]) + " " + suite["title"])
            try:
                module = __import__(suite["module"], fromlist=["run"])
                module.run(ctx, recorder)
            except Exception:
                recorder.probe("suite/crashed", claim="The suite ran to completion.",
                               request={"suite": suite["id"]},
                               expected={"no exception": True},
                               pass_condition=["the suite finishes"], severity="critical",
                               run=lambda: (_ for _ in ()).throw(RuntimeError("suite raised")),
                               note=traceback.format_exc(limit=4))
            suite["counts"] = recorder.counts()
            suite["records"] = recorder.results
            say("        " + str(suite["counts"]["PASS"]) + " pass, "
                + str(suite["counts"]["FAIL"]) + " fail, "
                + str(suite["counts"]["FLAWED"]) + " flawed, "
                + str(suite["counts"]["SKIPPED"]) + " skipped")
    except Exception:
        harness_error = traceback.format_exc()
        say("")
        say("harness error:")
        say(harness_error)
    finally:
        if ctx is not None:
            ctx.close()
        if backend is not None:
            backend.stop()

    records = [record for suite in suites_meta for record in suite["records"]]
    meta = {
        "run_id": run_id,
        "repo": str(repo),
        "commit": harness.git_commit(repo),
        "python": sys.version.split()[0] + " (" + python + ")",
        "platform": platform.platform(),
        "backend_mode": "local Plan B server, file store, dead proxy (offline by design)",
        "venv": venv_note,
        "dependencies": pip_note,
        "command": "python qa/suites/s11/stream.py",
        "spec_fingerprint": harness.fingerprint(records, "spec"),
        "verdict_fingerprint": harness.fingerprint(records, "verdict"),
        "not_covered": NOT_COVERED,
    }

    try:
        summary_md, summary_json = harness.build_summary(meta, suites_meta, harness_error)
        (run_dir / "summary.md").write_text(summary_md, encoding="utf-8")
        (run_dir / "summary.json").write_text(
            json_dumps(summary_json), encoding="utf-8")
        (run_dir / "run_meta.json").write_text(json_dumps(meta), encoding="utf-8")
    except Exception:
        say("could not write the summary: " + traceback.format_exc(limit=3))

    if not args.keep_store:
        shutil.rmtree(store_dir, ignore_errors=True)
        shutil.rmtree(run_dir / "_store_variant", ignore_errors=True)

    archive = None
    try:
        archive = shutil.make_archive(str(root / ("qa-report-" + run_id)), "zip",
                                      root_dir=str(run_dir.parent), base_dir=run_dir.name)
    except Exception:
        say("could not write the zip: " + traceback.format_exc(limit=3))

    say("")
    say("SUITE                              PASS  FAIL  FLAW  SKIP")
    for suite in suites_meta:
        if not suite["built"]:
            continue
        row = suite["counts"]
        label = (str(suite["number"]) + " " + suite["title"])[:32]
        say(label.ljust(33) + str(row.get("PASS", 0)).rjust(4) + "  "
            + str(row.get("FAIL", 0)).rjust(4) + "  " + str(row.get("FLAWED", 0)).rjust(4)
            + "  " + str(row.get("SKIPPED", 0)).rjust(4))
    say("")
    say("report " + str(run_dir))
    say("zip    " + str(archive or "(not written)"))
    say("elapsed %.1fs" % (time.time() - started))
    return 0


def json_dumps(payload) -> str:
    import json
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
