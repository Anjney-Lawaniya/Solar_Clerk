"""Fixtures and helpers for Suite 3: the model responses and the refusal path.

Three rules keep this suite honest:

* The clock is frozen. ``TODAY`` is passed to every gate call, so a date rule that
  depends on "today" is decided by a constant, not by the machine.
* No probe trusts the model. Every answer is text this suite wrote down, handed to
  the shipped parser through the seam the module already has (``invoke`` for the
  Converse path, a fake SDK for the Strands path), so the parse and the gate are
  the real ones and the answer is an exact input.
* Coverage is recorded while the probes run. ``COVERED`` collects every refusal
  reason, candidate kind, unit, meter and mode a probe really produced, and the
  meta part compares that set with the contract's own lists. A value nobody
  exercised is a FAIL there, not an omission.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sys
import types
from datetime import date
from pathlib import Path

#: The gate's "today" for every probe. Fixed, so the date rules are reproducible.
TODAY = date(2026, 12, 18)
DC_KWP = 3.0
AC_KW = 3.0
FIXTURE_SUBDIR = ("qa", "fixtures", "s03")

#: What the probes actually exercised, filled in as they run.
COVERED = {"reasons": set(), "kinds": set(), "units": set(), "meters": set(),
           "modes": set(), "outcomes": set(), "brief_styles": set(),
           "probes": []}


def fixture_dir(repo) -> Path:
    return Path(repo).joinpath(*FIXTURE_SUBDIR)


def load_manifest(repo) -> dict:
    path = fixture_dir(repo) / "manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))


def fixture_bytes(repo, name: str) -> bytes:
    return (fixture_dir(repo) / (name + ".png")).read_bytes()


def sha256(data) -> str:
    return hashlib.sha256(data).hexdigest()


def check(label, ok, got=None) -> dict:
    entry = {"label": label, "ok": bool(ok)}
    if got is not None:
        entry["got"] = got
    return entry


def flaw(label, found) -> dict:
    return {"label": label, "found": bool(found)}


# --------------------------------------------------------------------------- #
# The model answer seam
# --------------------------------------------------------------------------- #


def response(text, stop="end_turn") -> dict:
    """A Converse-shaped answer carrying one text block."""
    return {"stopReason": stop,
            "output": {"message": {"content": [{"text": text}]}}}


def tool_use(payload, stop="tool_use") -> dict:
    """A Converse-shaped answer carrying a forced-tool result instead of text."""
    return {"stopReason": stop,
            "output": {"message": {"content": [{"toolUse": {"name": "emit_candidate",
                                                             "input": payload}}]}}}


def model(answer, stop="end_turn"):
    """The ``invoke`` seam: stands in for the provider, returns the answer it was given.

    ``answer`` is a dict (a tool_use block), a Converse response, or a string.
    """
    def call(prompt, max_tokens, schema=None):
        if isinstance(answer, dict):
            return answer
        return response(str(answer), stop)
    return call


def raising(error):
    def call(prompt, max_tokens, schema=None):
        raise error
    return call


@contextlib.contextmanager
def fake_strands(answer=None, error=None):
    """Stand in for the Strands Agents SDK so the real adapter code runs.

    The adapter imports ``strands`` and ``strands.models.ollama`` inside the call,
    so putting module objects in ``sys.modules`` for the duration exercises the
    shipped code path: the content-block list, the fence unwrap and the error
    mapping. Nothing here needs the SDK, Ollama or a network.
    """
    strands = types.ModuleType("strands")
    models = types.ModuleType("strands.models")
    ollama = types.ModuleType("strands.models.ollama")
    seen = {}

    class FakeOllamaModel:
        def __init__(self, host, **config):
            seen["host"] = host
            seen["config"] = config

    class FakeAgent:
        def __init__(self, model=None, callback_handler=None):
            seen["model"] = model

        def __call__(self, prompt=None):
            seen["prompt"] = prompt
            if error is not None:
                raise error
            return answer

    strands.Agent = FakeAgent
    strands.models = models
    models.ollama = ollama
    ollama.OllamaModel = FakeOllamaModel
    names = ("strands", "strands.models", "strands.models.ollama")
    saved = {name: sys.modules.get(name) for name in names}
    sys.modules.update({"strands": strands, "strands.models": models,
                        "strands.models.ollama": ollama})
    try:
        yield seen
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


@contextlib.contextmanager
def module_missing(name):
    """Make ``import name`` fail, for the "SDK not installed" refusal."""
    saved = sys.modules.get(name, "absent")
    sys.modules[name] = None
    try:
        yield
    finally:
        if saved == "absent":
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = saved


# --------------------------------------------------------------------------- #
# Running the real gate
# --------------------------------------------------------------------------- #


NO_INVOKE = object()


def gate(gate_module, image_bytes, answer, *, declared="image/png", backend="nova",
         today=TODAY, dc=DC_KWP, ac=AC_KW, invoke=NO_INVOKE):
    """Run ``ai_gate.extract`` with a written-down answer and record the coverage.

    ``invoke=NO_INVOKE`` (the default) wraps ``answer`` in the seam. Passing
    ``invoke=None`` means "no seam at all": the provider path the module would take
    on its own, which is how the missing-SDK refusals are reached.
    """
    if invoke is NO_INVOKE:
        invoke = model(answer)
    result = gate_module.extract(image_bytes, declared, dc_kwp=dc, ac_kw=ac,
                                 today=today, backend=backend, invoke=invoke)
    note(result)
    return result


def note(result) -> None:
    """Record what this result proved was reachable."""
    COVERED["outcomes"].add(result.status)
    if result.status == "REFUSED" and result.reason:
        COVERED["reasons"].add(result.reason)


def note_candidate(candidate: dict) -> None:
    """Record the enum values a candidate carried, before the gate judges it."""
    for key, bucket in (("kind", "kinds"), ("unit", "units"), ("meter", "meters"),
                        ("mode", "modes")):
        value = candidate.get(key)
        if value is not None:
            COVERED[bucket].add(value)


def expect(gate_module, result, *, status, reason=None, rows=None,
           reasons=()) -> list:
    """The checks every gate probe shares: the outcome, its reason, and no leaks."""
    wire = result.to_wire()
    checks = [
        check("the outcome is " + status, result.status == status, result.status),
        check("the reason is " + ("none" if reason is None else reason),
              result.reason == reason, result.reason),
        check("the wire body carries exactly status, reason and rows",
              sorted(wire) == ["reason", "rows", "status"], sorted(wire)),
        check("a refusal never carries rows, inside or on the wire, and a review "
              "always does",
              (wire["rows"] == [] and not result.rows) if status == "REFUSED"
              else bool(wire["rows"]), [list(result.rows), wire["rows"]]),
    ]
    if reason is not None:
        checks.append(check("the reason is a section 5 refusal code",
                            reason in gate_module.REASONS, reason))
    if rows is not None:
        checks.append(check("the rows are exactly the ones declared",
                            wire["rows"] == rows, wire["rows"]))
    if reasons:
        checks.append(check("every declared reason code was reached in this suite",
                            all(code in COVERED["reasons"] for code in reasons),
                            sorted(COVERED["reasons"])))
    return checks


def ledger() -> dict:
    """A frozen ledger for the brief probes, with every slot the templates use."""
    return {
        "as_of": "2024-01-14T13:00:00+05:30",
        "source": {"weather": "replay", "telemetry": "simulated"},
        "history_days": [{"date": "2024-01-13", "residual_kwh": 1.2,
                          "residual_fraction": 0.13, "reference_n": 14}],
        "backup": {"from": "2024-01-14T18:00:00+05:30",
                   "until": "2024-01-15T06:00:00+05:30", "target_pct": 82},
        "wash": {"wash_at": "2024-01-15T08:00:00+05:30", "net_inr": -145.2},
        "shift": {"start": "2024-01-15T12:00:00+05:30",
                  "end": "2024-01-15T13:00:00+05:30"},
        "action": {"code": "PRECHARGE_ADVISED", "severity": "watch"},
        "tariff_inr_kwh": 8.0,
        "warnings": ["REPLAY", "SIMULATED_TELEMETRY"],
    }


def number_tokens(text: str) -> set:
    """Every run of digits in a rendered sentence, so an invented one can be spotted."""
    found, current = set(), ""
    for char in str(text):
        if char.isdigit() or (char == "." and current):
            current += char
        else:
            if current:
                found.add(current.strip("."))
            current = ""
    if current:
        found.add(current.strip("."))
    return {token for token in found if token}
