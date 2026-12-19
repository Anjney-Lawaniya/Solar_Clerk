"""The same two vocabulary words the other suites use, so one report reads one way."""

from __future__ import annotations


def check(label, ok, got=None) -> dict:
    entry = {"label": label, "ok": bool(ok)}
    if got is not None:
        entry["got"] = got
    return entry


def flaw(label, found) -> dict:
    return {"label": label, "found": bool(found)}


def one_line(text, limit: int = 240) -> str:
    return " ".join(str(text or "").split())[:limit]
