"""Fixtures and helpers for suite 10.

Suite 10 is the one suite that has to run other people's commands (the test files,
the selfcheck, the deploy dry run) and read their output. Everything here is
standard library, Windows first: subprocess with an argument list and no shell,
pathlib for every path, and a hard timeout on every child so a hung command is a
recorded failure instead of a stuck run.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

NAMESPACE = uuid.UUID("c4e10a52-7d3b-4f68-9a1e-2b6d5f8c0147")


def fixture_uuid(name: str) -> str:
    return str(uuid.uuid5(NAMESPACE, name))


SESSION_A = fixture_uuid("s10/session-a")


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
    except OSError as error:
        return ""


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def command_env(extra=None) -> dict:
    """The environment a child gets: no AWS, no proxy, no inherited flags."""
    env = dict(os.environ)
    for name in ("AI_ENABLED", "AI_BACKEND", "AI_DAILY_LIMIT", "AI_LIFETIME_LIMIT",
                 "WORKFLOW_ENABLED", "EVIDENCE_ENABLED", "IMPORT_STATE_MACHINE_ARN",
                 "AWS_PROFILE", "AWS_REGION", "AWS_ACCESS_KEY_ID",
                 "AWS_SECRET_ACCESS_KEY", "STORE_BACKEND", "STORE_LOCAL_DIR",
                 "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(name, None)
    env["PYTHONUNBUFFERED"] = "1"
    env["AWS_EC2_METADATA_DISABLED"] = "true"
    env.update(extra or {})
    return env


def run(args, *, cwd=None, timeout=120, env=None) -> dict:
    """Run one child process and record everything a probe needs to judge it."""
    started = time.monotonic()
    result = {"args": [str(part) for part in args], "cwd": str(cwd or ""),
              "exit": None, "stdout": "", "stderr": "", "seconds": 0.0,
              "timeout": False, "error": ""}
    try:
        finished = subprocess.run([str(part) for part in args], cwd=str(cwd) if cwd else None,
                                  env=command_env(env), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                  timeout=timeout)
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
    """npm and git are .cmd wrappers on Windows; an argument list needs the real path."""
    return shutil.which(name)


def tail(text: str, lines: int = 3, width: int = 300) -> str:
    kept = [line for line in (text or "").strip().splitlines() if line.strip()][-lines:]
    return " | ".join(kept)[:width]


COUNT_RE = re.compile(r"(\d+)\s+(?:api\s+)?checks?\s+passed", re.I)
PASS_RE = re.compile(r"^PASS\s", re.M)


def count_passes(stdout: str) -> int:
    return len(PASS_RE.findall(stdout or ""))


def count_checks_passed(stdout: str) -> int:
    """'34 api checks passed' and '8 checks, 0 failed' both count their checks."""
    found = COUNT_RE.search(stdout or "")
    if found:
        return int(found.group(1))
    return count_passes(stdout)


def http_json(url: str, *, method="GET", body=None, headers=None, timeout=12) -> dict:
    """A request to the public internet, proxy bypassed on purpose.

    The harness's own Client speaks http.client to 127.0.0.1; this one exists for
    the two claims that are about a deployed endpoint, so it must not inherit a
    proxy from the machine it runs on.
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = None
    sent = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        sent["Content-Type"] = "application/json"
    sent.update(headers or {})
    request = urllib.request.Request(url, data=data, headers=sent, method=method)
    started = time.monotonic()
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read()
            return {"status": int(response.status), "json": _maybe_json(raw),
                    "text": raw[:600].decode("utf-8", "replace"),
                    "headers": {k.lower(): v for k, v in response.getheaders()},
                    "seconds": round(time.monotonic() - started, 2), "error": ""}
    except urllib.error.HTTPError as error:
        raw = error.read()
        return {"status": int(error.code), "json": _maybe_json(raw),
                "text": raw[:600].decode("utf-8", "replace"),
                "headers": {k.lower(): v for k, v in (error.headers or {}).items()},
                "seconds": round(time.monotonic() - started, 2), "error": ""}
    except Exception as error:  # no network, DNS failure, TLS failure
        return {"status": None, "json": None, "text": "", "headers": {},
                "seconds": round(time.monotonic() - started, 2),
                "error": type(error).__name__ + ": " + str(error)[:160]}


def _maybe_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def python(ctx) -> str:
    return str(getattr(ctx, "python", "") or sys.executable)


def sha256_file(path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()
