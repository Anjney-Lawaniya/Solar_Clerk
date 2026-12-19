"""Read README.md as the claim, not as a comment on the claim.

Every probe in suite 10 used to carry the sentence it was testing as a literal, and
the number in that sentence as a literal. That is a claim pinned to a document that
moves: one test file landed, the README was rewritten, and eleven probes went red
against a README that was right.

So the sentence and the number are read out of the README at run time, before any
probe is declared, and the probe compares what it measured with what the document
says. Two consequences, both intended:

  * where the README is correct, the probe passes, and the claim text in the report
    is the sentence that is actually in the file;
  * where the README is wrong, the probe fails and prints the value it measured next
    to the value the document states, which is the finding.

Nothing here guesses. A claim that cannot be parsed returns None for its numbers and
keeps the paragraph it came from, so a probe fails with "the README does not state
this" instead of silently comparing against a remembered value.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

FENCE = re.compile(r"```[a-zA-Z]*\n(.*?)```", re.S)
TEST_LINE = re.compile(r"^\s*py\s+\S+\s+tests/(test_[A-Za-z0-9_]+\.py)\s*#\s*(\d+)\s*$", re.M)
WORD_NUMBER = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
               "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
               "twelve": 12}


def _int(text: str):
    digits = re.sub(r"[^0-9]", "", text or "")
    return int(digits) if digits else None


def _paragraph(text: str, anchor: str) -> str:
    """The paragraph that contains `anchor`, whitespace collapsed to single spaces."""
    start = text.find(anchor)
    if start < 0:
        return ""
    end = text.find("\n\n", start)
    block = text[start:] if end < 0 else text[start:end]
    # A bullet list is separated by single newlines, so stop at the next bullet or
    # table row: the claim is the sentence, not the rest of the section.
    stop = re.search(r"\n(?:- |\||\d+\. )", block)
    if stop:
        block = block[:stop.start()]
    return " ".join(block.split())


def _section(text: str, heading: str) -> str:
    start = text.find(heading)
    if start < 0:
        return ""
    rest = text[start + len(heading):]
    stop = re.search(r"\n## ", rest)
    return rest if stop is None else rest[:stop.start()]


def _numbers(value: str) -> list:
    return [int(part) for part in re.findall(r"\d+", value or "")]


# --------------------------------------------------------------------------- #
# Each claim: the sentence, the numbers the sentence states, and nothing else.
# --------------------------------------------------------------------------- #

def tests_total(text: str) -> dict:
    quick = re.search(r"Tests,\s*([\d,]+)\s+of them", text)
    verified = re.search(r"\|\s*([\d,]+)\s+tests pass:", text)
    return {
        "quickstart": _int(quick.group(1)) if quick else None,
        "verified": _int(verified.group(1)) if verified else None,
        "quickstart_sentence": _paragraph(text, "Tests,") if quick else "",
        "verified_sentence": _paragraph(text, "tests pass:") if verified else "",
    }


def tests_block(text: str) -> dict:
    """The quickstart's test commands: file -> count, as the block states them."""
    start = text.find("Tests,")
    if start < 0:
        return {"files": {}, "sentence": ""}
    fence = FENCE.search(text, start)
    if fence is None:
        return {"files": {}, "sentence": ""}
    body = fence.group(1)
    files = {name: int(count) for name, count in TEST_LINE.findall(body)}
    return {"files": files, "sentence": " ".join(body.split()), "block": body}


def tests_split(text: str) -> dict:
    """The verified table's split, as label -> count, plus the sentence itself."""
    row = re.search(r"\|\s*([\d,]+)\s+tests pass:\s*([^|]+)\|", text)
    if not row:
        return {"total": None, "groups": {}, "sentence": ""}
    groups = {}
    for part in row.group(2).split(","):
        found = re.match(r"\s*(\d+)\s+(.+?)\s*$", part)
        if found:
            groups[found.group(2)] = int(found.group(1))
    return {"total": _int(row.group(1)), "groups": groups,
            "sentence": " ".join(row.group(0).split())}


def selfcheck(text: str) -> dict:
    counts = sorted({int(found) for found in re.findall(r"(\d+)\s+API checks", text)})
    row = re.search(r"\|\s*`py -3\.12 -m backend\.api --selfcheck`\s*\|\s*([^|]+)\|", text)
    return {"counts": counts,
            "count": counts[0] if len(counts) == 1 else None,
            "sentence": " ".join(row.group(1).split()) if row else _paragraph(text, "API checks")}


def archive(text: str) -> dict:
    found = re.search(r"archive\s+([\d,]+)\s+bytes,\s*([\d,]+)\s+bytes of headroom", text)
    row = re.search(r"\|\s*`py -3\.12 scripts/deploy\.py --dry-run`\s*\|\s*([^|]+)\|", text)
    return {"bytes": _int(found.group(1)) if found else None,
            "headroom": _int(found.group(2)) if found else None,
            "sentence": " ".join(row.group(1).split()) if row else ""}


def presets(text: str) -> dict:
    table = {}
    for name, cell in re.findall(r"^\|\s*`([a-z-]+)`\s*\|\s*([^|]+?)\s*\|$", text, re.M):
        codes = re.findall(r"`([A-Z][A-Z_]+)`", cell)
        if codes:
            table[name] = codes
    labels = re.search(r"Every preset run is labelled \*\*([A-Za-z]+)\*\* and \*\*([A-Za-z]+)\*\*", text)
    return {"warnings": table,
            "labels": [labels.group(1), labels.group(2)] if labels else [],
            "sentence": _paragraph(text, "Every preset run is labelled")}


def bedrock(text: str) -> dict:
    paragraph = _paragraph(text, "Bedrock reads one model id")
    return {"sentence": paragraph,
            "claims_fallback": bool(re.search(r"\b(one|a single) fallback\b", paragraph, re.I)),
            "denies_fallback": bool(re.search(r"\bno fallback\b", paragraph, re.I))}


def node(text: str) -> dict:
    paragraph = _paragraph(text, "Prerequisites:")
    found = re.search(r"Node\s+([\d.]+)\s+or newer(?:\s+or\s+([\d.]+)\s+and above)?", paragraph)
    versions = [v for v in (found.groups() if found else ()) if v]
    return {"versions": versions, "sentence": paragraph}


def path_a(text: str) -> dict:
    paragraph = _paragraph(text, "**Path A")
    host = re.search(r"https://[a-z0-9-]+\.execute-api\.[a-z0-9-]+\.amazonaws\.com", paragraph)
    return {"sentence": paragraph,
            "host": host.group(0) if host else None,
            "claims_no_api": "no API" in paragraph,
            "claims_fallback": ("bundled replay" in paragraph
                                and "does not answer" in paragraph)}


def aws_status(text: str) -> dict:
    paragraph = _paragraph(text, "Status:")
    block = None
    fence = re.search(r"```text\n(GET\s+\S+)\n(\{.*?\})\n```", text, re.S)
    if fence:
        try:
            block = {"url": fence.group(1).split(None, 1)[1],
                     "body": json.loads(fence.group(2))}
        except (ValueError, IndexError):
            block = None
    return {"sentence": paragraph,
            "deployed": paragraph.lower().startswith("status: deployed"),
            "health": block}


def gate(text: str) -> dict:
    found = re.search(r"(\d+)\s*KB\s*\(([\d,]+)\s*byte\)\s*build gate", text)
    sentence = re.search(r"[^.]*build gate fails the build[^.]*\.", text)
    return {"kb": _int(found.group(1)) if found else None,
            "bytes": _int(found.group(2)) if found else None,
            "sentence": " ".join(sentence.group(0).split()) if sentence else ""}


def modules(text: str) -> dict:
    found = re.search(r"the (\w+) `backend/\*\.py` modules plus (\w+) pinned `data/` files", text)
    if not found:
        return {"code": None, "data": None, "sentence": ""}
    def count(word):
        word = word.lower()
        return WORD_NUMBER.get(word) or _int(word)
    return {"code": count(found.group(1)), "data": count(found.group(2)),
            "sentence": " ".join(found.group(0).split())}


def replay(text: str) -> dict:
    found = re.search(r"run_[0-9a-f]{12}", text)
    row = re.search(r"\|\s*`py -3\.12 -m backend\.api --emit-replay[^|]*\|\s*([^|]+)\|", text)
    return {"run_id": found.group(0) if found else None,
            "sentence": " ".join(row.group(1).split()) if row else ""}


def smoke(text: str) -> dict:
    found = re.search(r"smoke\.ps1`? runs (\w+) checks", text)
    if not found:
        return {"checks": None, "sentence": ""}
    word = found.group(1).lower()
    return {"checks": WORD_NUMBER.get(word) or _int(word),
            "sentence": _paragraph(text, "runs " + found.group(1) + " checks")}


def asl(text: str) -> dict:
    found = re.search(r"checked for exactly (\w+) states", text)
    if not found:
        return {"states": None, "sentence": ""}
    word = found.group(1).lower()
    return {"states": WORD_NUMBER.get(word) or _int(word),
            "sentence": _paragraph(text, "checked for exactly")}


def api_default(text: str) -> dict:
    found = re.search(r"calls `(http://127\.0\.0\.1:\d+)` by default", text)
    return {"url": found.group(1) if found else None,
            "sentence": _paragraph(text, "by default")}


def localstack(text: str) -> dict:
    found = re.search(r"localstack/localstack:([0-9.]+)", text)
    return {"image": found.group(1) if found else None,
            "sentence": _paragraph(text, "localstack/localstack:")}


def print_row(text: str) -> dict:
    row = re.search(r"\|\s*print to PDF of the installer sheet\s*\|\s*([^|]+)\|", text)
    return {"sentence": " ".join(row.group(1).split()) if row else ""}


def load(repo: Path) -> dict:
    """Parse README.md once, at suite start, before any probe is declared."""
    path = Path(repo) / "README.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    return {
        "text": text,
        "tests_total": tests_total(text),
        "tests_block": tests_block(text),
        "tests_split": tests_split(text),
        "selfcheck": selfcheck(text),
        "archive": archive(text),
        "presets": presets(text),
        "bedrock": bedrock(text),
        "node": node(text),
        "path_a": path_a(text),
        "aws_status": aws_status(text),
        "gate": gate(text),
        "modules": modules(text),
        "replay": replay(text),
        "smoke": smoke(text),
        "asl": asl(text),
        "api_default": api_default(text),
        "localstack": localstack(text),
        "no_login": _paragraph(text, "No account, no login"),
        "manifest": _paragraph(text, "Each pinned fixture"),
        "pvlib": _paragraph(text, "pvlib is cited"),
        "hindi": _paragraph(text, "English and Hindi text"),
        "routes": _paragraph(text, "One ledger, five decisions"),
        "bucket": _paragraph(text, "the private S3 bucket"),
        "print": print_row(text)["sentence"],
    }


def file_for_label(label: str, files) -> str:
    """Map a split label such as "planner and attribution" to its test file.

    The mapping is structural, not a table: the first word of the label has to appear
    in exactly one file name in tests/. "gate" finds test_gate_api.py, "contract"
    finds test_contract_gaps.py, and a label that matches nothing returns None so the
    probe can say which label it could not place.
    """
    token = (label or "").split()[0].lower() if label else ""
    hits = [name for name in files if token and token in name.lower()]
    return hits[0] if len(hits) == 1 else None
