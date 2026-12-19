"""Both sides of the contract: web/src/contracts.ts and the shipped backend modules.

Nothing here is a remembered list. The browser side is parsed out of the TypeScript
the page is built from, using the harness's own parser. The backend side is read from
the module that defines it, and for the four enums that have no named constant the
values are read out of the assertion that enforces them in `backend/api.py`. If the
code moves, these probes move with it, and a value that only exists in one place shows
up as drift instead of being papered over.
"""

from __future__ import annotations

import re
from pathlib import Path

from qa.harness.contracts_ts import Contracts

# (enum name, where the browser declares it, where the backend defines it, how)
PAIRS = [
    {"name": "PRESET_IDS", "ts": ("const", "PRESET_IDS"),
     "backend": "contract.PRESET_IDS", "how": "constant"},
    {"name": "ACTION_CODES", "ts": ("const", "ACTION_CODES"),
     "backend": "planner.ACTION_CODES", "how": "constant"},
    {"name": "ActionSeverity", "ts": ("union", "ActionSeverity"),
     "backend": "planner.ACTION_SEVERITIES", "how": "constant"},
    {"name": "WARNING_CODES", "ts": ("const", "WARNING_CODES"),
     "backend": "api.WARNING_ORDER", "how": "constant"},
    {"name": "REFUSAL_REASONS", "ts": ("const", "REFUSAL_REASONS"),
     "backend": "contract.REFUSAL_REASONS", "how": "constant"},
    {"name": "ERROR_CODES", "ts": ("const", "ERROR_CODES"),
     "backend": "contract.ERROR_CODES", "how": "constant"},
    {"name": "WeatherSource", "ts": ("union", "WeatherSource"),
     "backend": "api:source.weather", "how": "assertion"},
    {"name": "TelemetrySource", "ts": ("union", "TelemetrySource"),
     "backend": "api:source.telemetry", "how": "assertion"},
    {"name": "BriefStyle", "ts": ("union", "BriefStyle"),
     "backend": "api:brief.style", "how": "assertion"},
    {"name": "EvidenceStatus", "ts": ("union", "EvidenceStatus"),
     "backend": "api:evidence.status", "how": "assertion"},
    {"name": "SoilMode", "ts": ("union", "SoilMode"),
     "backend": "attribution.SOIL_MODES", "how": "constant"},
    {"name": "MountCase", "ts": ("union", "MountCase"),
     "backend": "contract.MOUNT_VALUES", "how": "constant"},
    {"name": "ImportStatusValue", "ts": ("union", "ImportStatusValue"),
     "backend": "store.IMPORT_STATUSES", "how": "constant"},
]

# The four assertions in verify_wire that pin a wire enum without a named constant.
_ASSERTIONS = {
    "api:source.weather": r'source\["weather"\] in \(([^)]*)\)',
    "api:source.telemetry": r'source\["telemetry"\] in \(([^)]*)\)',
    "api:brief.style": r'result\["brief"\]\["style"\] in \(([^)]*)\)',
    "api:evidence.status": r'result\["evidence"\]\["status"\] in \(([^)]*)\)',
}
_STRING = re.compile(r"'([^']*)'|\"([^\"]*)\"")


def _strings(text: str) -> list:
    return [a or b for a, b in _STRING.findall(text)]


class Contract:
    """Both sides, plus the exact file and line each value came from."""

    def __init__(self, ctx):
        self.ts_path = Path(ctx.repo) / "web" / "src" / "contracts.ts"
        self.api_path = Path(ctx.repo) / "backend" / "api.py"
        self.ts = Contracts(self.ts_path)
        self.api_text = self.api_path.read_text(encoding="utf-8")
        self.modules = {}
        self.errors = {}
        for name in ("contract", "planner", "store", "attribution", "solar_pv", "api"):
            try:
                self.modules[name] = __import__("backend." + name, fromlist=["*"])
            except Exception as error:      # a module that will not import is a reason
                self.errors[name] = type(error).__name__ + ": " + str(error)[:200]

    def browser(self, pair) -> list:
        kind, name = pair["ts"]
        return self.ts.array(name) if kind == "const" else self.ts.union(name)

    def backend(self, pair):
        """(values, source) or raises KeyError with a readable reason."""
        target, how = pair["backend"], pair["how"]
        if how == "assertion":
            pattern = _ASSERTIONS.get(target)
            if pattern is None:
                raise KeyError("no assertion pattern for " + target)
            match = re.search(pattern, self.api_text)
            if match is None:
                raise KeyError("the assertion for " + target + " is not in backend/api.py")
            return _strings(match.group(1)), "backend/api.py verify_wire"
        module_name, _, attribute = target.partition(".")
        module = self.modules.get(module_name)
        if module is None:
            raise KeyError("backend." + module_name + " did not import: "
                           + self.errors.get(module_name, "unknown"))
        value = getattr(module, attribute, None)
        if value is None:
            raise KeyError("backend." + target + " does not exist")
        return list(value), "backend/" + module_name + ".py " + attribute

    def line_of(self, needle: str) -> str:
        for number, line in enumerate(self.api_text.splitlines(), 1):
            if needle in line:
                return "backend/api.py:%d" % number
        return "backend/api.py"


def browser_sets(ctx) -> dict:
    """enum name -> accepted values, for the probes that only need the browser side."""
    contract = Contract(ctx)
    found = {}
    for pair in PAIRS:
        found[pair["name"]] = contract.browser(pair)
    return found
