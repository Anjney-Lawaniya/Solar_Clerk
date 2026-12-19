"""Fixtures and helpers for suite 14.

Two rules this file exists to keep:

* every request a probe sends is built from a fixture here, so the same bytes go out
  on every run, and a session or key is a uuid5 of a fixed name rather than a fresh
  random value;
* the size and concurrency numbers are named constants, so a probe's declaration and
  the traffic it sends cannot drift apart.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import uuid
import zlib
from pathlib import Path

NAMESPACE = uuid.UUID("8f2b7d14-5c96-4e0a-b3d8-47a1c6e95b02")

# The traffic a stranger would send, named once so the declaration and the run agree.
RATE_BURST = 40
CONCURRENCY = 16
BIG_BODY_BYTES = 16 * 1024 * 1024
EVIDENCE_WRITES = 25
LIVE_HEALTH_CHECKS = 8


def fixture_uuid(name: str) -> str:
    return str(uuid.uuid5(NAMESPACE, name))


SESSION_A = fixture_uuid("s14/session-a")
SESSION_B = fixture_uuid("s14/session-b")
SESSION_STRANGER = fixture_uuid("s14/session-stranger")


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
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def preset_body(**extra) -> dict:
    body = {"v": 1, "source": {"kind": "preset", "preset_id": "delhi-fog"},
            "save_evidence": False, "tariff_inr_kwh": None}
    body.update(extra)
    return body


def png_bytes(size: int = 64) -> bytes:
    """A valid 1x1 PNG of about the requested file size, built with zlib and struct.

    The image itself is one pixel, so the gate's magic-byte and header checks accept
    it. Anything above a few hundred bytes is padding in a tEXt chunk, which a decoder
    ignores: that is how a probe sends a 1.2 MiB file that is still a real PNG. The
    padding comes from a seeded PRNG so two runs send the same bytes.
    """
    import random

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    head = (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")))
    tail = chunk(b"IEND", b"")
    room = size - len(head) - len(tail) - 12
    if room > 4:
        head += chunk(b"tEXt", b"pad\x00" + random.Random(size).randbytes(room - 4))
    return head + tail


def import_body(decoded_bytes: int = 64, mime="image/png", consent=True) -> dict:
    blob = base64.b64encode(png_bytes(decoded_bytes)).decode("ascii")
    return {"v": 1, "mime": mime, "data_b64": blob, "consent": consent,
            "site_ratings": {"dc_kwp": 3.0, "ac_kw": 3.0}}


def headers(session=None, key=None, origin=None) -> dict:
    found = {}
    if session is not None:
        found["X-Solar-Session"] = session
    if key is not None:
        found["Idempotency-Key"] = key
    if origin is not None:
        found["Origin"] = origin
    return found


def store_items(store_dir) -> dict:
    """The file store's items, read straight off disk.

    The budget counters and the receipts are both items, so a probe can see what the
    server wrote without a route that would leak it.
    """
    path = Path(store_dir) / "store.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return document.get("items") or {}


def store_bytes(store_dir) -> int:
    path = Path(store_dir) / "store.json"
    try:
        return path.stat().st_size
    except OSError:
        return 0


def quota_rows(store_dir) -> dict:
    """Every QUOTA# counter the store holds, as {pk: {sk: used}}."""
    found = {}
    for pk, bucket in store_items(store_dir).items():
        if str(pk).startswith("QUOTA#"):
            found[pk] = {sk: (value or {}).get("used")
                         for sk, value in (bucket or {}).items()}
    return found


def evidence_rows(store_dir) -> int:
    total = 0
    for bucket in store_items(store_dir).values():
        for sk in (bucket or {}):
            if str(sk).startswith("EV#"):
                total += 1
    return total


def which(name: str):
    return shutil.which(name)


def run_command(args, *, cwd=None, timeout=120, env=None) -> dict:
    base = dict(os.environ)
    for name in ("AI_ENABLED", "AI_BACKEND", "WORKFLOW_ENABLED", "EVIDENCE_ENABLED",
                 "IMPORT_STATE_MACHINE_ARN", "AWS_PROFILE", "AWS_REGION",
                 "STORE_BACKEND", "STORE_LOCAL_DIR"):
        base.pop(name, None)
    base.update(env or {})
    started = time.monotonic()
    result = {"args": [str(part) for part in args], "exit": None, "stdout": "",
              "stderr": "", "seconds": 0.0, "error": "", "timeout": False}
    try:
        finished = subprocess.run([str(part) for part in args],
                                  cwd=str(cwd) if cwd else None, env=base,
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


# -- secret patterns ------------------------------------------------------- #

SECRET_PATTERNS = (
    ("aws access key id", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("aws secret key assignment", re.compile(
        r"aws_secret_access_key\s*=\s*['\"][^'\"]{20,}")),
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("github token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}")),
    ("slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("bearer literal", re.compile(r"Authorization:\s*Bearer\s+[A-Za-z0-9._-]{20,}")),
)


def scan_secrets(text: str) -> list:
    """Every secret-shaped hit in a blob of text, as (label, matched prefix)."""
    found = []
    for label, pattern in SECRET_PATTERNS:
        for match in pattern.finditer(text or ""):
            found.append({"kind": label, "sample": match.group(0)[:24]})
    return found


def http_json(url: str, *, method="GET", body=None, headers=None, timeout=12) -> dict:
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
                    "headers": {k.lower(): v for k, v in response.getheaders()},
                    "seconds": round(time.monotonic() - started, 2), "error": ""}
    except urllib.error.HTTPError as error:
        raw = error.read()
        return {"status": int(error.code), "json": _maybe_json(raw),
                "headers": {k.lower(): v for k, v in (error.headers or {}).items()},
                "seconds": round(time.monotonic() - started, 2), "error": ""}
    except Exception as error:
        return {"status": None, "json": None, "headers": {},
                "seconds": round(time.monotonic() - started, 2),
                "error": type(error).__name__ + ": " + str(error)[:160]}


def _maybe_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
