"""Read the browser's side of the contract straight out of web/src/contracts.ts.

The point is drift: the API and the browser each declare the same enums and object
shapes in different languages, and nothing at runtime compares them. These parsers
turn the TypeScript declarations into plain Python values so a probe can compare
them with what the backend actually emits.
"""

from __future__ import annotations

import re
from pathlib import Path

_CONST = re.compile(r"export const (\w+)\s*=\s*\[(.*?)\]\s*as const;", re.S)
_UNION = re.compile(r"export type (\w+)\s*=\s*([^;]+);")
_INTERFACE = re.compile(r"export interface (\w+)\s*\{(.*?)\n\}", re.S)
_SCALAR = re.compile(r"export const (\w+)\s*=\s*([^;]+?)\s+as const;")
_STRING = re.compile(r"'([^']*)'|\"([^\"]*)\"")


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


class Contracts:
    """The parsed declarations. Every accessor returns plain Python values."""

    def __init__(self, path):
        self.path = Path(path)
        raw = self.path.read_text(encoding="utf-8")
        self.text = _strip_comments(raw)
        self.constants = {}
        for name, body in _CONST.findall(self.text):
            self.constants[name] = [a or b for a, b in _STRING.findall(body)]
        for name, body in _SCALAR.findall(self.text):
            value = body.strip()
            self.constants.setdefault(name, int(value) if value.isdigit() else value)
        self.unions = {}
        for name, body in _UNION.findall(self.text):
            members = [a or b for a, b in _STRING.findall(body)]
            if members:
                self.unions[name] = members
        self.interfaces = {}
        self.field_types = {}
        for name, body in _INTERFACE.findall(self.text):
            fields, types = [], {}
            for line in body.splitlines():
                match = re.match(r"^  ([A-Za-z_]\w*)\??:\s*(.+?)\s*$", line)
                if match:
                    field = match.group(1)
                    fields.append(field)
                    types[field] = match.group(2).rstrip(";").strip()
            self.interfaces[name] = fields
            self.field_types[name] = types

    def array(self, name: str) -> list:
        value = self.constants.get(name)
        return list(value) if isinstance(value, list) else []

    def union(self, name: str) -> list:
        return list(self.unions.get(name) or [])

    def fields(self, name: str) -> list:
        return list(self.interfaces.get(name) or [])

    def field_type(self, interface: str, field: str) -> str:
        return self.field_types.get(interface, {}).get(field, "")

    def values_of(self, type_text: str) -> list:
        """The string values a declared type allows, following one named union."""
        text = (type_text or "").strip()
        if not text:
            return []
        if text in self.unions:
            return list(self.unions[text])
        return [a or b for a, b in _STRING.findall(text)]

    def version(self):
        value = self.constants.get("CONTRACT_VERSION")
        return value if isinstance(value, int) else None


def diff(expected, actual, label: str) -> dict:
    """A comparable, readable difference between two ordered collections."""
    expected, actual = list(expected), list(actual)
    return {
        "label": label,
        "ts": expected,
        "backend": actual,
        "only_in_ts": [item for item in expected if item not in actual],
        "only_in_backend": [item for item in actual if item not in expected],
        "same_order": expected == actual,
        "same_set": sorted(map(str, expected)) == sorted(map(str, actual)),
    }
