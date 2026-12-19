#!/usr/bin/env python3
"""Solar Clerk QA, one command, no second step.

    python qa/run_all.py

What one run does: creates qa/.venv if it is missing, installs qa/requirements.txt
when it lists anything, starts the local backend on a free port, runs every suite
that exists, and writes the whole report under

    %USERPROFILE%\\Desktop\\Solar_Clerk_QA\\<timestamp>\\

with a summary.md, a summary.json, one folder per suite, and a zip of the folder
next to it. The exit code is always 0: a probe that crashes is recorded as a FAIL
of that probe, never as a dead run.

Nothing here edits a shipped file. The only writes are inside qa/ and the report
folder.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

QA_DIR = Path(__file__).resolve().parent
REPO = QA_DIR.parent
for entry in (str(REPO), str(QA_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from qa.harness import registry                      # noqa: E402
from qa.harness.context import Ctx                    # noqa: E402
from qa.harness.probe import SuiteRecorder, slug      # noqa: E402
from qa.harness.server import (Backend, install_requirements,  # noqa: E402
                               venv_python)

BANNER = "Solar Clerk QA"


def say(message: str = "") -> None:
    print(message, flush=True)


def report_root(explicit=None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    if os.name == "nt":
        base = os.environ.get("USERPROFILE") or str(Path.home())
    else:
        base = os.environ.get("HOME") or str(Path.home())
    return Path(base) / "Desktop" / "Solar_Clerk_QA"


def git_commit(repo: Path) -> str:
    try:
        answer = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=15)
        return answer.stdout.decode("ascii", "replace").strip() or "unknown"
    except Exception:
        return "unknown"


def fingerprint(records, kind: str) -> str:
    """A hash that two runs can be compared on.

    kind="spec" hashes the declaration only (id, input, expected, pass condition).
    kind="verdict" hashes id and verdict. Timestamps and durations are excluded on
    purpose: the server reads the machine clock and cannot be frozen without
    editing shipped code, so absolute times are not comparable across runs.
    """
    lines = []
    for record in records:
        if kind == "spec":
            lines.append(json.dumps([record["probe_id"], record["input"],
                                     record["expected"], record["pass_condition"]],
                                    sort_keys=True, ensure_ascii=False))
        else:
            lines.append(record["probe_id"] + "|" + record["verdict"])
    digest = hashlib.sha256("\n".join(sorted(lines)).encode("utf-8")).hexdigest()
    return digest[:16]


def build_summary(meta: dict, suites: list, harness_error: str = "") -> tuple:
    counts = {"PASS": 0, "FAIL": 0, "FLAWED": 0, "SKIPPED": 0, "total": 0}
    for suite in suites:
        for name in ("PASS", "FAIL", "FLAWED", "SKIPPED"):
            counts[name] += suite["counts"].get(name, 0)
        counts["total"] += suite["counts"].get("total", 0)

    all_records = [record for suite in suites for record in suite["records"]]
    failures = [record for record in all_records if record["verdict"] == "FAIL"]
    flaws = [record for record in all_records if record["verdict"] == "FLAWED"]
    skips = [record for record in all_records if record["verdict"] == "SKIPPED"]
    verdict = "CLEARED" if not failures else ("BLOCKED" if harness_error else "NOT CLEAR")

    lines = ["# " + BANNER + " report", "",
             "Run: `" + meta["run_id"] + "`  ",
             "Repo: `" + meta["repo"] + "` at commit `" + meta["commit"] + "`  ",
             "Python: " + meta["python"] + " on " + meta["platform"] + "  ",
             "Backend: " + meta["backend_mode"] + "  ",
             "Verdict: **" + verdict + "** (" + str(len(failures)) + " fail, "
             + str(len(flaws)) + " flawed, " + str(len(skips)) + " skipped, "
             + str(counts["total"]) + " probes)", ""]
    if harness_error:
        lines += ["## The harness could not start the backend", "", "```",
                  harness_error.strip()[:2000], "```", ""]

    lines += ["## Suites", "",
              "| # | Suite | Pass | Fail | Flawed | Skipped | Status |",
              "|---|-------|------|------|--------|---------|--------|"]
    for suite in suites:
        row = suite["counts"]
        status = "NOT BUILT" if not suite["built"] else (
            "cleared" if row.get("FAIL", 0) == 0 else "not cleared")
        lines.append("| " + str(suite["number"]) + " | " + suite["title"] + " | "
                     + str(row.get("PASS", 0)) + " | " + str(row.get("FAIL", 0)) + " | "
                     + str(row.get("FLAWED", 0)) + " | " + str(row.get("SKIPPED", 0))
                     + " | " + status + " |")
    lines.append("")

    if failures or flaws:
        lines += ["## What needs your attention", ""]
        for record in failures:
            lines.append("- **FAIL** [" + record["severity"] + "] `" + record["probe_id"]
                         + "` " + record["claim"])
            if record.get("note"):
                lines.append("  - " + str(record["note"]).splitlines()[0])
        for record in flaws:
            lines.append("- **FLAWED** [" + record["severity"] + "] `"
                         + record["probe_id"] + "` " + record["claim"])
            if record.get("note"):
                lines.append("  - " + str(record["note"]).splitlines()[0])
        lines.append("")

    lines += ["## Every probe", ""]
    for suite in suites:
        if not suite["built"]:
            continue
        lines += ["### " + str(suite["number"]) + ". " + suite["title"], "",
                  "| Probe | Verdict | Severity | Claim |", "|---|---|---|---|"]
        for record in suite["records"]:
            claim = record["claim"].replace("|", "/")
            lines.append("| `" + record["probe_id"] + "` | " + record["verdict"] + " | "
                         + record["severity"] + " | " + claim + " |")
        lines.append("")

    lines += ["## Not built yet", "",
              "These are registered so the report says what it does not cover.", ""]
    for suite in suites:
        if suite["built"]:
            continue
        detail = suite["covers"]
        if suite.get("error"):
            detail = (detail + ". " if detail else "") + "NOT BUILT: " + suite["error"]
        lines.append("- " + str(suite["number"]) + ". " + suite["title"] + ": " + detail)
    lines.append("")

    lines += ["## What this run does not cover", ""]
    for item in meta["not_covered"]:
        lines.append("- " + item)
    lines.append("")

    lines += ["## Reproducing", "",
              "```", meta["command"], "```", "",
              "Spec fingerprint: `" + meta["spec_fingerprint"] + "`  ",
              "Verdict fingerprint: `" + meta["verdict_fingerprint"] + "`", "",
              "Two runs of the same commit must produce the same two fingerprints. "
              "Absolute timestamps inside results are not compared: the server reads "
              "the machine clock, and freezing it would mean editing shipped code.",
              ""]
    summary = {"run_id": meta["run_id"], "repo": meta["repo"], "commit": meta["commit"],
               "python": meta["python"], "platform": meta["platform"],
               "backend_mode": meta["backend_mode"], "verdict": verdict,
               "counts": counts,
               "spec_fingerprint": meta["spec_fingerprint"],
               "verdict_fingerprint": meta["verdict_fingerprint"],
               "harness_error": harness_error,
               "suites": [{"number": suite["number"], "id": suite["id"],
                           "title": suite["title"], "built": suite["built"],
                           "error": suite.get("error", ""),
                           "counts": suite["counts"],
                           "probes": [{"probe_id": record["probe_id"],
                                       "verdict": record["verdict"],
                                       "severity": record["severity"],
                                       "claim": record["claim"],
                                       "note": record.get("note", "")}
                                      for record in suite["records"]]}
                          for suite in suites]}
    return "\n".join(lines), summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run the Solar Clerk QA suites.")
    parser.add_argument("--repo", default=str(REPO), help="repository root")
    parser.add_argument("--out", default=None, help="report root (default: Desktop)")
    parser.add_argument("--only", default="", help="suite numbers, comma separated")
    parser.add_argument("--port", type=int, default=0, help="pin the backend port")
    parser.add_argument("--keep-store", action="store_true",
                        help="keep the store folder from this run")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    repo = Path(args.repo).resolve()
    started = time.time()
    run_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(started))
    root = report_root(args.out)
    run_dir = root / run_id
    log_dir = run_dir / "_server"
    store_dir = run_dir / "_store"
    for folder in (run_dir, log_dir, store_dir):
        folder.mkdir(parents=True, exist_ok=True)

    say(BANNER + " " + run_id)
    say("repo   " + str(repo))
    say("output " + str(run_dir))

    wanted = [int(part) for part in args.only.replace(" ", "").split(",") if part]
    suites_meta = registry.discover(QA_DIR)
    for suite in suites_meta:
        suite["counts"] = {}
        suite["records"] = []
        if wanted and suite["number"] not in wanted:
            suite["built"] = False

    harness_error = ""
    backend = None
    ctx = None
    python = sys.executable
    venv_note = "not attempted"
    pip_note = "not attempted"

    try:
        python, venv_note = venv_python(QA_DIR, say)
        say("venv   " + venv_note)
        pip_note = install_requirements(python, QA_DIR, say)
        say("deps   " + pip_note)

        backend = Backend(python, repo, log_dir, "backend", env_extra={
            "STORE_BACKEND": "file", "STORE_LOCAL_DIR": str(store_dir)},
            port=args.port or None)
        backend.start()
        say("server " + str(backend.host) + ":" + str(backend.port) + " (offline proxy, "
            "file store)")
        ctx = Ctx(repo=repo, run_dir=run_dir, store_dir=store_dir,
                  client=backend.client(), python=python, run_id=run_id,
                  log_dir=log_dir, host=backend.host, port=backend.port,
                  backend=backend)

        for suite in suites_meta:
            if not suite["built"] or not suite["module"]:
                continue
            recorder = SuiteRecorder(suite["id"], suite["title"],
                                     run_dir / suite["id"])
            say("")
            say("suite " + str(suite["number"]) + " " + suite["title"])
            try:
                module = __import__(suite["module"], fromlist=["run"])
                module.run(ctx, recorder)
            except Exception:
                recorder.probe("suite/crashed", claim="The suite ran to completion.",
                               request={"suite": suite["id"]},
                               expected={"no exception": True},
                               pass_condition=["the suite finishes"],
                               severity="critical",
                               run=lambda: (_ for _ in ()).throw(
                                   RuntimeError("suite raised")),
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
        "commit": git_commit(repo),
        "python": sys.version.split()[0] + " (" + python + ")",
        "platform": platform.platform(),
        "backend_mode": "local Plan B server, file store, dead proxy (offline by design)",
        "venv": venv_note,
        "dependencies": pip_note,
        "command": "python qa/run_all.py",
        "spec_fingerprint": fingerprint(records, "spec"),
        "verdict_fingerprint": fingerprint(records, "verdict"),
        "not_covered": [
            "No live model call: Bedrock is closed at the account level, so the gate "
            "and the refusal path are exercised, not a model. That is suite 3.",
            "No AWS: the DynamoDB backend, the Step Functions path and the deployed "
            "Lambda are not touched. That is suite 11.",
            "No live weather: the backend runs behind a dead proxy, so the archive and "
            "forecast success paths are untested here. The offline fallback and the "
            "refusal are tested.",
            "No browser: CORS is checked at the header level, not by a real page. That "
            "is suite 5.",
            "No performance or mutation bounds: suites 9 and 15.",
            "Absolute timestamps are not frozen: preset runs carry the preset clock and "
            "are fully deterministic, but a CSV run stamps the machine clock.",
            "Suite 2 covers the battery accounting, the window, the target, the shift, "
            "the wash and the action code. The day level attribution waterfall and the "
            "reference scoring are exercised only through their wire shape in suite 1, "
            "so their arithmetic is still carried by the repo's own tests, not by a "
            "probe here.",
        ],
    }

    try:
        summary_md, summary_json = build_summary(meta, suites_meta, harness_error)
        (run_dir / "summary.md").write_text(summary_md, encoding="utf-8")
        (run_dir / "summary.json").write_text(
            json.dumps(summary_json, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        (run_dir / "run_meta.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception:
        say("could not write the summary: " + traceback.format_exc(limit=3))

    if not args.keep_store:
        shutil.rmtree(store_dir, ignore_errors=True)
        shutil.rmtree(run_dir / "_store_variant", ignore_errors=True)

    archive = None
    try:
        archive = shutil.make_archive(str(root / ("qa-report-" + run_id)), "zip",
                                      root_dir=str(run_dir.parent),
                                      base_dir=run_dir.name)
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


if __name__ == "__main__":
    raise SystemExit(main())
