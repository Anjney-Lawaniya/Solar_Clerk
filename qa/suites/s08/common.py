"""Fixtures and helpers for suite 8: one clone, one interpreter, no shell.

Every child process gets an argument list, a timeout and an environment with the
ambient AWS and AI variables removed, so a machine that happens to have credentials
or a model configured cannot change what this suite measures.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

NAMESPACE = uuid.UUID("1d4f8b06-93a2-4c75-8e10-6b2a9c7f3d58")


def fixture_uuid(name: str) -> str:
    return str(uuid.uuid5(NAMESPACE, name))


SESSION_A = fixture_uuid("s08/session-a")


def check(label, ok, got=None) -> dict:
    entry = {"label": label, "ok": bool(ok)}
    if got is not None:
        entry["got"] = got
    return entry


def flaw(label, found) -> dict:
    return {"label": label, "found": bool(found)}


def read_text(path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def read_json(path, default=None):
    try:
        import json

        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def clean_env(extra=None) -> dict:
    env = dict(os.environ)
    for name in ("AI_ENABLED", "AI_BACKEND", "AI_DAILY_LIMIT", "AI_LIFETIME_LIMIT",
                 "WORKFLOW_ENABLED", "EVIDENCE_ENABLED", "IMPORT_STATE_MACHINE_ARN",
                 "AWS_PROFILE", "AWS_REGION", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                 "AWS_SESSION_TOKEN", "STORE_BACKEND", "STORE_LOCAL_DIR", "SOLAR_BUILD"):
        env.pop(name, None)
    env["PYTHONUNBUFFERED"] = "1"
    env["AWS_EC2_METADATA_DISABLED"] = "true"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra or {})
    return env


OFFLINE = {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
           "http_proxy": "http://127.0.0.1:1", "https_proxy": "http://127.0.0.1:1",
           "NO_PROXY": "", "no_proxy": ""}


def run_command(args, *, cwd=None, timeout=180, env=None) -> dict:
    started = time.monotonic()
    result = {"args": [str(part) for part in args], "exit": None, "stdout": "",
              "stderr": "", "seconds": 0.0, "error": "", "timeout": False}
    try:
        finished = subprocess.run([str(part) for part in args],
                                  cwd=str(cwd) if cwd else None, env=clean_env(env),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  stdin=subprocess.DEVNULL, timeout=timeout)
        result["exit"] = int(finished.returncode)
        result["stdout"] = finished.stdout.decode("utf-8", "replace")
        result["stderr"] = finished.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        result["timeout"] = True
        result["error"] = "timed out after " + str(timeout) + "s"
    except OSError as error:
        result["error"] = type(error).__name__ + ": " + str(error)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def which(name: str):
    return shutil.which(name)


def tail(text: str, lines: int = 3, width: int = 260) -> str:
    kept = [line for line in (text or "").strip().splitlines() if line.strip()][-lines:]
    return " | ".join(kept)[:width]


def count_passes(stdout: str) -> int:
    import re

    return len(re.findall(r"^PASS\s", stdout or "", re.M))


def checks_passed(stdout: str) -> int:
    import re

    found = re.search(r"(\d+)\s+(?:api\s+)?checks?\s+passed", stdout or "", re.I)
    if found:
        return int(found.group(1))
    return count_passes(stdout)


def clone_root(ctx) -> Path:
    return Path(ctx.run_dir) / "_s08"


def fresh_clone(ctx) -> dict:
    """One clone per run, shared by every probe in this suite.

    The clone is taken from the local repository path rather than the network, because
    a clone of the same commits is what the build steps need and the remote is checked
    separately. A clone carries committed state only, so a file the working copy has
    and the commit does not cannot rescue a probe.
    """
    cache = getattr(ctx, "_s08_clone", None)
    if cache:
        return cache
    root = clone_root(ctx)
    target = root / "clone"
    git = which("git")
    result = {"path": str(target), "ok": False, "seconds": 0.0, "commit": "",
              "error": ""}
    if not git:
        result["error"] = "git is not on PATH"
        ctx._s08_clone = result
        return result
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    outcome = run_command([git, "clone", "--quiet", str(ctx.repo), str(target)],
                          timeout=300)
    result["seconds"] = round(time.monotonic() - started, 2)
    if outcome["exit"] != 0:
        result["error"] = tail(outcome["stderr"] or outcome["error"], 2)
        ctx._s08_clone = result
        return result
    head = run_command([git, "-C", str(target), "rev-parse", "HEAD"], timeout=60)
    result["commit"] = head["stdout"].strip()
    result["ok"] = True
    ctx._s08_clone = result
    return result


def git_clean(path) -> dict:
    git = which("git")
    if not git:
        return {"error": "git is not on PATH"}
    outcome = run_command([git, "-C", str(path), "status", "--porcelain"], timeout=60)
    lines = [line for line in outcome["stdout"].splitlines() if line.strip()]
    return {"dirty": lines[:12], "count": len(lines), "error": outcome["error"]}
