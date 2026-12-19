"""Probe primitives: the declaration is on disk before the call, the verdict after.

Every probe writes <probe_id>.json twice. The first write happens before the probe
runs and holds only the declaration: id, claim, exact input, expected value, pass
condition and severity. The second write adds the observed result and the verdict.
That order is the point: the expected value cannot be adjusted after the output is
seen, because it is already on disk when the output arrives.
"""

from __future__ import annotations

import json
import time
import traceback
from pathlib import Path

VERDICTS = ("PASS", "FAIL", "FLAWED", "SKIPPED")


class Skip(Exception):
    """A probe that cannot run here. The reason is recorded, never silently green."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def slug(probe_id: str) -> str:
    return probe_id.replace("/", "__").replace(" ", "_")


def dump(path: Path, payload) -> None:
    """Write the record, stringifying anything JSON cannot carry.

    A declaration that cannot be serialised must still reach disk: losing it would
    hide the probe, which is the opposite of what this harness is for.
    """
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n",
                    encoding="utf-8")


def one_line(record: dict) -> str:
    """A one-line summary, then the evidence a reader needs to judge it."""
    lines = [
        f"{record['probe_id']} | {record['verdict']} | {record['severity']} | {record['claim']}",
        "",
        f"- expected: {json.dumps(record['expected'], ensure_ascii=False)}",
        f"- pass condition: {'; '.join(record['pass_condition'])}",
        f"- actual: {json.dumps(record['actual'], ensure_ascii=False)}",
    ]
    for check in record.get("checks") or []:
        mark = "ok" if check.get("ok") else "NOT MET"
        lines.append(f"- check [{mark}]: {check.get('label')}")
    for flaw in record.get("flaws") or []:
        if flaw.get("found"):
            lines.append(f"- flaw observed: {flaw.get('label')}")
    if record.get("note"):
        lines.append(f"- note: {record['note']}")
    return "\n".join(lines) + "\n"


class SuiteRecorder:
    """Runs one suite's probes and writes their files into the suite folder."""

    def __init__(self, suite_id: str, title: str, out_dir: Path):
        self.suite_id = suite_id
        self.title = title
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.results = []

    def probe(self, probe_id, *, claim, request, expected, pass_condition, severity,
              run, note=""):
        if isinstance(pass_condition, str):
            pass_condition = [pass_condition]
        record = {
            "probe_id": probe_id,
            "suite": self.suite_id,
            "claim": claim,
            "severity": severity,
            "input": request,
            "expected": expected,
            "pass_condition": list(pass_condition),
        }
        spec_path = self.out_dir / (slug(probe_id) + ".json")
        dump(spec_path, record)  # the declaration is on disk before the probe runs

        started = time.monotonic()
        verdict = "PASS"
        checks, flaws, actual, error = [], [], {}, ""
        try:
            outcome = run() or {}
            actual = outcome.get("actual", {})
            checks = outcome.get("checks", [])
            flaws = outcome.get("flaws", [])
            error = outcome.get("error", "")
            if not all(bool(check.get("ok")) for check in checks):
                verdict = "FAIL"
            elif any(bool(flaw.get("found")) for flaw in flaws):
                verdict = "FLAWED"
        except Skip as skip:
            verdict, error = "SKIPPED", skip.reason
            actual = {"skipped": skip.reason}
        except Exception:
            verdict = "FAIL"
            error = "probe raised " + traceback.format_exc(limit=2).strip().splitlines()[-1]
            actual = {"traceback": traceback.format_exc(limit=6)}

        record.update({
            "verdict": verdict,
            "checks": checks,
            "flaws": flaws,
            "actual": actual,
            "error": error,
            "note": note or error,
        })
        dump(spec_path, record)
        (self.out_dir / (slug(probe_id) + ".md")).write_text(one_line(record),
                                                             encoding="utf-8")
        record["_duration_ms"] = int((time.monotonic() - started) * 1000)
        self.results.append(record)
        return record

    def counts(self) -> dict:
        counts = {name: 0 for name in VERDICTS}
        for record in self.results:
            counts[record["verdict"]] = counts.get(record["verdict"], 0) + 1
        counts["total"] = len(self.results)
        return counts
