"""Which suites exist, discovered from the folders rather than from a list.

A suite is a folder `qa/suites/sNN_<name>/` (or `sNN/`) with a `run(ctx, rec)`
function. A module-level `SUITE` dict supplies the title and the coverage line:

    SUITE = {"id": "s05_frontend_breakage", "title": "Frontend breakage",
             "covers": "one wire field mutated at a time in a real browser",
             "requires": ["playwright"]}

The ordinal always comes from the folder name, so a descriptor cannot move a suite
to another number.

Discovery is eager, because a suite can only be listed as runnable once its module
imports and `run` is callable. What it is not is unforgiving: a folder that declares
`requires` (or a module level `REQUIRES`) gets that dependency installed into the
QA venv before the import is attempted, once per run. That is what lets a browser
suite pull its own driver on the first run instead of reporting NOT_BUILT forever
because nobody ran pip by hand. A folder that still fails to import is listed as
NOT_BUILT with the import error: five streams write these folders at once, and a
broken one must cost its own line in the report, never the run.
"""

from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

FOLDER = re.compile(r"^s(\d{2})(?:_|$)")

# A declared dependency list, either inside SUITE or as a module level REQUIRES.
_DECLARED = (
    re.compile(r'"requires"\s*:\s*\[(.*?)\]', re.S),
    re.compile(r"^\s*REQUIRES\s*=\s*\[(.*?)\]", re.S | re.M),
)
_QUOTED = re.compile(r"'([^']+)'|\"([^\"]+)\"")
# Only plain distribution names and simple version pins: no paths, no URLs, no flags.
_SAFE_PACKAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,_-]+\])?"
                           r"([<>=!~][A-Za-z0-9._*+!-]*)?$")

# Titles for the suites that have not landed yet, so a report can name what it is
# still missing instead of printing an empty row.
CATALOGUE = {
    1: ("API surface",
        "every route, status matrix, malformed bodies, import state machine, "
        "idempotency, import id abuse, response shape against contracts.ts"),
    2: ("Planner and physics math",
        "hand computed reference cases, energy conservation, monotonicity, "
        "adversarial inputs, clock independence"),
    3: ("Model responses",
        "ten image fixtures through the parser and the refusal path, no live model"),
    4: ("Failure honesty",
        "kill each dependency and check the copy says what actually failed"),
    5: ("Frontend breakage",
        "real browser, one wire field mutated at a time, console errors fail the suite"),
    6: ("Time and calendar",
        "midnight and year boundaries, leap day, duplicate midnight labels, 72h edges"),
    7: ("Hostile input",
        "CSV injection, 100k rows, XSS payloads through every string, prototype pollution"),
    8: ("Reproducibility",
        "fresh clone build, pinned install, byte identical replay output"),
    9: ("Performance and resource",
        "100k row CSV, chart render, throttled cold load, print of the full horizon, "
        "bundle size"),
    10: ("Claims versus behaviour",
         "every claim in the README and the writeup checked against the running code"),
    11: ("Services and deployment",
         "deployed API versus local field by field, contract drift, Lambda budget, "
         "cold start"),
    12: ("Judge path end to end",
         "the exact clicks a judge makes, from the link to the printed sheet"),
    13: ("Language and accessibility",
         "Hindi end to end, Devanagari fit in the sheet, keyboard only, contrast, labels"),
    14: ("Security and cost abuse",
         "rate limiting, request size caps, no keys in the bundle, npm audit, "
         "bucket listing"),
    15: ("Mutation testing",
         "mutate shipped code in a scratch copy and require the existing tests to fail"),
}

ALLOWED_KEYS = ("id", "title", "covers", "requires")

_INSTALLED = set()  # one install attempt per package list per run


def say(message: str = "") -> None:
    print(message, flush=True)


def _title_from_folder(name: str) -> str:
    stripped = re.sub(r"^s\d{2}[_-]?", "", name)
    return stripped.replace("_", " ").strip().capitalize() or name


def _descriptor(number: int, folder: str) -> dict:
    title, covers = CATALOGUE.get(number, (_title_from_folder(folder), ""))
    return {"number": number, "id": folder, "title": title, "covers": covers,
            "module": "qa.suites." + folder, "built": False, "error": "",
            "requires": [], "install": ""}


def declared_requires(folder: Path) -> list:
    """The packages a suite says it needs, read from its source before importing it."""
    try:
        text = (folder / "__init__.py").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found = []
    for pattern in _DECLARED:
        for match in pattern.findall(text):
            found.extend(a or b for a, b in _QUOTED.findall(match))
    return [name for name in found if _SAFE_PACKAGE.match(name)]


def _venv_python(qa_dir: Path) -> str:
    candidate = (qa_dir / ".venv" / ("Scripts/python.exe" if os.name == "nt"
                                    else "bin/python"))
    return str(candidate) if candidate.exists() else sys.executable


def ensure_installed(packages, qa_dir: Path, suite_id: str) -> str:
    """Install a suite's declared dependencies into the QA venv, once per run."""
    wanted = [name for name in dict.fromkeys(packages or []) if name]
    if not wanted:
        return ""
    key = tuple(wanted)
    if key in _INSTALLED:
        return "already attempted this run"
    _INSTALLED.add(key)
    python = _venv_python(qa_dir)
    command = [python, "-m", "pip", "install", "--disable-pip-version-check", "-q",
               *wanted]
    say("        " + suite_id + ": installing " + ", ".join(wanted))
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=900)
    except Exception as error:
        return "install failed: " + type(error).__name__ + ": " + str(error)[:200]
    if result.returncode != 0:
        tail = result.stdout.decode("utf-8", "replace").strip().splitlines()[-4:]
        return "install failed: " + " | ".join(tail)[:300]
    return "installed " + ", ".join(wanted)


def _import(suite: dict, qa_dir: Path) -> tuple:
    """Import the module, installing a declared dependency once if that is the blocker."""
    try:
        return importlib.import_module(suite["module"]), ""
    except ModuleNotFoundError as error:
        missing = str(getattr(error, "name", "") or error)
        requires = suite.get("requires") or declared_requires(
            qa_dir / "suites" / suite["id"])
        suite["requires"] = list(requires)
        if not requires:
            return None, ("import failed: " + type(error).__name__ + ": "
                          + " ".join(str(error).split())[:300])
        note = ensure_installed(requires, qa_dir, suite["id"])
        suite["install"] = note
        if note.startswith("install failed"):
            return None, note + " (needed for " + missing + ")"
        importlib.invalidate_caches()
        try:
            return importlib.import_module(suite["module"]), note
        except Exception as retry:
            return None, ("import failed after installing " + ", ".join(requires)
                          + ": " + type(retry).__name__ + ": "
                          + " ".join(str(retry).split())[:300])
    except Exception as error:
        return None, ("import failed: " + type(error).__name__ + ": "
                      + " ".join(str(error).split())[:300])


def discover(qa_dir) -> list:
    """Every suite folder on disk, merged with the catalogue for the missing ones."""
    qa_dir = Path(qa_dir)
    found = {}
    suites_dir = qa_dir / "suites"
    if suites_dir.is_dir():
        for entry in sorted(suites_dir.iterdir()):
            if not entry.is_dir():
                continue
            match = FOLDER.match(entry.name)
            if not match:
                continue
            number = int(match.group(1))
            suite = _descriptor(number, entry.name)
            suite["requires"] = declared_requires(entry)
            module, note = _import(suite, qa_dir)
            if note and not note.startswith("installed"):
                suite["install"] = note
            if module is None:
                suite["error"] = note or "import failed"
                found[number] = suite
                continue
            declared = getattr(module, "SUITE", None)
            if isinstance(declared, dict):
                for key in ALLOWED_KEYS:
                    if key in declared:
                        suite[key] = declared[key]
                if declared.get("requires"):
                    suite["requires"] = list(declared["requires"])
            elif declared is not None:
                suite["error"] = "SUITE is not a dict"
            if not callable(getattr(module, "run", None)):
                suite["error"] = suite["error"] or "the module has no run(ctx, rec)"
                found[number] = suite
                continue
            suite["built"] = True
            found[number] = suite

    for number, (title, covers) in CATALOGUE.items():
        if number in found:
            continue
        found[number] = {"number": number, "id": "s%02d" % number, "title": title,
                         "covers": covers, "module": None, "built": False,
                         "error": "not written yet", "requires": [], "install": ""}
    return [found[number] for number in sorted(found)]


def built_suites(qa_dir) -> list:
    return [suite for suite in discover(qa_dir) if suite["built"]]
