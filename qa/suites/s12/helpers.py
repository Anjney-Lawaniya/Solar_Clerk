"""The same vocabulary the other suites use."""

from __future__ import annotations

import pathlib
import re


def check(label, ok, got=None) -> dict:
    entry = {"label": label, "ok": bool(ok)}
    if got is not None:
        entry["got"] = got
    return entry


def flaw(label, found) -> dict:
    return {"label": label, "found": bool(found)}


def one_line(text, limit: int = 240) -> str:
    return " ".join(str(text or "").split())[:limit]


DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def has_devanagari(text: str) -> bool:
    return bool(DEVANAGARI.search(text or ""))


def bad_words(text: str) -> dict:
    """The three things a half-filled panel leaks: a NaN, an undefined, a Needs input."""
    lowered = text or ""
    return {
        "NaN": "NaN" in lowered,
        "undefined": "undefined" in lowered,
        "Needs input": "Needs input" in lowered,
    }


LABEL_BLOCK = re.compile(r"const ACTION_LABEL[^=]*=\s*\{(.*?)\n\};", re.S)
LABEL_LINE = re.compile(r'^\s{2}([A-Z_]+):\s*"([^"]+)",$', re.M)


def action_labels(ctx) -> dict:
    """code -> the sentence the page prints, read from web/src/view_actions.ts.

    The DOM carries the sentence, not the enum, so the sentence is what a judge can see.
    Reading the map from the source keeps the probe honest: a label the page does not
    declare fails the probe instead of being accepted because it looked reasonable.
    """
    path = pathlib.Path(ctx.repo) / "web" / "src" / "view_actions.ts"
    block = LABEL_BLOCK.search(path.read_text(encoding="utf-8"))
    if block is None:
        return {}
    return {code: label for code, label in LABEL_LINE.findall(block.group(1))}
