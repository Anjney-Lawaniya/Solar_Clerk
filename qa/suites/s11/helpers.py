"""Small shared helpers for suite 11: checks, a deep comparison, and honest skips.

`check` and `flaw` have the same shape suite 1 uses, so a reader sees one vocabulary
across the report. They are copied here rather than imported from another suite
folder: suites are written by separate people in parallel, and a suite that imports
a sibling breaks the moment that sibling is edited.
"""

from __future__ import annotations

from pathlib import Path


def check(label, ok, got=None) -> dict:
    entry = {"label": label, "ok": bool(ok)}
    if got is not None:
        entry["got"] = got
    return entry


def flaw(label, found) -> dict:
    return {"label": label, "found": bool(found)}


def repo_path(ctx, relative: str) -> Path:
    return Path(ctx.repo) / relative


def flatten(value, prefix="") -> dict:
    """Every leaf of a JSON document, keyed by its path, so two documents compare."""
    found = {}
    if isinstance(value, dict):
        for key in value:
            found.update(flatten(value[key], (prefix + "." + str(key)) if prefix else str(key)))
    elif isinstance(value, list):
        found[prefix] = "list[%d]" % len(value)
        for index, item in enumerate(value):
            found.update(flatten(item, "%s[%d]" % (prefix, index)))
    else:
        found[prefix] = value
    return found


def deep_diff(expected, actual) -> dict:
    """Path by path, with the type named when the values differ only in type."""
    left, right = flatten(expected), flatten(actual)
    diffs = []
    for path in sorted(set(left) | set(right)):
        if path not in left:
            diffs.append({"path": path, "local": "<absent>", "deployed": right[path]})
        elif path not in right:
            diffs.append({"path": path, "local": left[path], "deployed": "<absent>"})
        elif left[path] != right[path] or type(left[path]) is not type(right[path]):
            diffs.append({"path": path, "local": left[path], "deployed": right[path],
                          "types": [type(left[path]).__name__, type(right[path]).__name__]})
    return {"compared": len(left), "differences": len(diffs), "diff": diffs[:40]}


def types_of(value, prefix="") -> dict:
    """Leaf path to type name, for a shape-only comparison when values cannot match."""
    found = {}
    if isinstance(value, dict):
        for key in value:
            found.update(types_of(value[key], (prefix + "." + str(key)) if prefix else str(key)))
    elif isinstance(value, list):
        found[prefix] = "list[%d]" % len(value)
    else:
        found[prefix] = type(value).__name__
    return found


def shape_diff(expected, actual) -> dict:
    left, right = types_of(expected), types_of(actual)
    diffs = []
    for path in sorted(set(left) | set(right)):
        if left.get(path) != right.get(path):
            diffs.append({"path": path, "local": left.get(path, "<absent>"),
                          "deployed": right.get(path, "<absent>")})
    return {"compared": len(left), "differences": len(diffs), "diff": diffs[:40]}


def one_line(text: str, limit: int = 240) -> str:
    return " ".join(str(text or "").split())[:limit]


def cors_allows(answer, origin: str) -> bool:
    """The one predicate the CORS probes use: did the response echo this origin?"""
    return answer.header("access-control-allow-origin") == origin


def value_accepted(value, accepted) -> bool:
    """The one predicate the contract probes use: is this value declared?"""
    return value in list(accepted or [])


def error_envelope_ok(answer, code: str) -> bool:
    """The one predicate the envelope probes use: is this the v1 envelope for `code`?"""
    body = answer.json if isinstance(answer.json, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    return (sorted(body) == ["error", "v"] and body.get("v") == 1
            and error.get("code") == code)
