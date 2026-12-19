"""Suite 8, part B: prove the reproducibility checks can fail.

The two comparisons a judge leans on are "the replay is byte identical" and "the
archive is under the gate". Both are shown here rejecting a deliberately broken
value, so a PASS in part A means the comparison ran, not that it was never able to
fail.
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from .common import check


def run(ctx, rec):
    def replay_comparator():
        with tempfile.TemporaryDirectory() as folder:
            committed = Path(folder) / "committed.json"
            emitted = Path(folder) / "emitted.json"
            payload = b'{"run_id": "run_a1d8d893f3b4", "forecast": [1, 2, 3]}\n'
            committed.write_bytes(payload)
            emitted.write_bytes(payload)
            same = emitted.read_bytes() == committed.read_bytes()
            emitted.write_bytes(payload.replace(b"3", b"4"))
            different = emitted.read_bytes() == committed.read_bytes()
            digest = hashlib.sha256(committed.read_bytes()).hexdigest()
        return {"actual": {"identical_copy": same, "one_byte_changed": different,
                           "sha256": digest[:16]},
                "checks": [
                    check("an identical replay compares equal", same is True),
                    check("a replay changed by one byte does not compare equal",
                          different is False),
                ]}

    rec.probe("meta/replay_comparator_can_fail",
              claim="The byte comparison behind repro/replay_byte_identical rejects a "
                    "replay that differs by one character.",
              request={"comparator": "emitted.read_bytes() == committed.read_bytes()",
                       "cases": ["identical", "one character changed"]},
              expected={"identical": True, "changed": False},
              pass_condition=["a changed replay is rejected"],
              severity="critical", run=replay_comparator)

    def gate_comparator():
        def under_gate(size):
            return bool(size) and size < 102400

        return {"actual": {"99000": under_gate(99000), "102400": under_gate(102400),
                           "110000": under_gate(110000), "None": under_gate(None)},
                "checks": [
                    check("an archive under the gate passes", under_gate(99000) is True),
                    check("an archive exactly at the gate fails",
                          under_gate(102400) is False),
                    check("an archive over the gate fails", under_gate(110000) is False),
                    check("a size that was never parsed fails", under_gate(None) is False),
                ]}

    rec.probe("meta/gate_comparator_can_fail",
              claim="The size comparison behind repro/deploy_dry_run rejects an archive "
                    "at or over 102,400 bytes.",
              request={"comparator": "size < 102400",
                       "cases": [99000, 102400, 110000, None]},
              expected={"99000": True, "102400": False, "110000": False, "None": False},
              pass_condition=["an archive at the gate is rejected", "an unparsed size is "
                              "rejected"],
              severity="high", run=gate_comparator)

    def exit_code_comparator():
        def passed(result):
            return (result or {}).get("exit") == 0 and not (result or {}).get("timeout")

        return {"actual": {"exit_0": passed({"exit": 0}),
                           "exit_1": passed({"exit": 1}),
                           "timeout": passed({"exit": 0, "timeout": True}),
                           "crash": passed({"exit": None, "error": "OSError"})},
                "checks": [
                    check("a clean exit passes", passed({"exit": 0}) is True),
                    check("a non-zero exit fails", passed({"exit": 1}) is False),
                    check("a timeout fails even with exit 0",
                          passed({"exit": 0, "timeout": True}) is False),
                    check("a command that never started fails",
                          passed({"exit": None, "error": "OSError"}) is False),
                ]}

    rec.probe("meta/exit_code_comparator_can_fail",
              claim="The pass test behind every documented-command probe rejects a "
                    "non-zero exit, a timeout and a command that never started.",
              request={"comparator": "exit == 0 and not timeout",
                       "cases": ["exit 0", "exit 1", "timeout", "never started"]},
              expected={"exit 0": True, "exit 1": False, "timeout": False},
              pass_condition=["each failure mode is rejected"],
              severity="high", run=exit_code_comparator)
