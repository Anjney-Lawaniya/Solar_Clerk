"""Mutation testing: break the shipped code on purpose, then see which tests notice.

The method is the usual one and the honesty is in the bookkeeping. A scratch copy of
the repository is made outside the working tree, one mutation is applied at a time, the
four existing test files are run against it, and the mutation is recorded as killed
(the tests failed) or survived (they passed). A survivor is a hole: the line is shown,
the test run is shown, and the reason it matters is stated in one sentence.

Three things keep this from lying:

* the baseline run comes first, so a red tree cannot make every mutation look killed;
* each anchor must appear exactly once, so a refactor cannot turn a mutation into a
  silent no-op that then looks like a survivor;
* two control mutations run first, one that must be killed and one that must survive.
  If either control disagrees, the runner is broken and the suite says so.

The working tree is hashed before and after, and the last probe proves it is unchanged.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from qa.harness.probe import Skip

from .mutations import CONTROLS, MUTATIONS
from .helpers import check, flaw, one_line

# The four files the repository shipped with, plus the gap file this suite's first run
# argued for: every test in it exists because a mutation survived without it.
TEST_FILES = ("tests/test_gate_api.py", "tests/test_physics.py",
              "tests/test_planner.py", "tests/test_strands_image.py",
              "tests/test_contract_gaps.py")
# The count is read from each file's own source, not pinned here. A pinned total went
# stale the moment a test file grew a test, and a baseline that is red for a reason
# like that hides the thing it is there to prove. What has to hold is: every test the
# file defines ran, and it passed.
DEF_LINE = re.compile(r"^def (test_[A-Za-z0-9_]+)\(", re.M)
PER_FILE_TIMEOUT = 180
TOTAL_BUDGET_S = 1500
HASH_ROOTS = ("backend", "web/src", "tests", "data")
SKIP_DIRS = {".git", "qa", "node_modules", "dist", "__pycache__", ".venv"}
PASS_LINE = re.compile(r"^PASS (\S+)", re.M)
FAIL_LINE = re.compile(r"^FAIL (\S+?):", re.M)


def declared_tests(root: Path) -> dict:
    """How many tests each file defines, read from the file itself.

    This is the number the baseline is judged against. It moves when the code moves,
    which is the point: a new test file or a new test in an old file cannot make the
    baseline red, and a test file that stops defining tests cannot make it green.
    """
    counts = {}
    for relative in TEST_FILES:
        path = Path(root) / relative
        try:
            source = path.read_text(encoding="utf-8")
        except OSError:
            counts[Path(relative).name] = 0
            continue
        counts[Path(relative).name] = len(DEF_LINE.findall(source))
    return counts


def tree_hash(root: Path, roots=HASH_ROOTS) -> dict:
    """A digest per root, so 'the working tree was not touched' is a measurement."""
    found = {}
    for name in roots:
        digest = hashlib.sha256()
        base = Path(root) / name
        if not base.exists():
            found[name] = "<missing>"
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                digest.update(str(path.relative_to(root)).replace("\\", "/").encode("utf-8"))
                digest.update(path.read_bytes())
        found[name] = digest.hexdigest()[:16]
    return found


class Scratch:
    """A copy of the repository in a temp folder, plus the one mutation applied to it."""

    def __init__(self, repo: Path, python: str):
        self.repo, self.python = Path(repo), python
        self.root = Path(tempfile.mkdtemp(prefix="solar-clerk-mutation-"))
        self.path = self.root / "repo"
        self.applied = None
        self.originals = {}
        shutil.copytree(self.repo, self.path, ignore=self._ignore, dirs_exist_ok=True)

    @staticmethod
    def _ignore(directory, names):
        return [name for name in names if name in SKIP_DIRS]

    def env(self) -> dict:
        env = dict(os.environ)
        env.update({"PYTHONPATH": str(self.path), "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONUNBUFFERED": "1"})
        for name in ("WORKFLOW_ENABLED", "AI_ENABLED", "STORE_BACKEND", "STORE_LOCAL_DIR",
                     "IMPORT_STATE_MACHINE_ARN"):
            env.pop(name, None)
        return env

    def clear_bytecode(self) -> None:
        for cache in self.path.rglob("__pycache__"):
            shutil.rmtree(cache, ignore_errors=True)

    def run_tests(self) -> dict:
        """Run each test file on its own, the way the repo documents it."""
        results, failures, passed = {}, [], 0
        started = time.monotonic()
        for relative in TEST_FILES:
            path = self.path / relative
            name = path.name
            if not path.exists():
                results[name] = {"exit": None, "error": "missing test file"}
                continue
            began = time.monotonic()
            try:
                finished = subprocess.run([self.python, str(path)], cwd=str(self.path),
                                          env=self.env(), stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT,
                                          timeout=PER_FILE_TIMEOUT)
                output = finished.stdout.decode("utf-8", "replace")
                code = finished.returncode
            except subprocess.TimeoutExpired:
                output, code = "timed out after %ds" % PER_FILE_TIMEOUT, "timeout"
            except Exception as error:
                output, code = "could not run: " + str(error), "error"
            found_pass = len(PASS_LINE.findall(output))
            found_fail = FAIL_LINE.findall(output)
            results[name] = {"exit": code, "passed": found_pass, "failed": found_fail,
                             "seconds": round(time.monotonic() - began, 2),
                             "tail": one_line(output.strip().splitlines()[-1] if output.strip()
                                              else "", 200)}
            passed += found_pass
            if code != 0:
                failures.append({"file": name, "exit": code,
                                 "kind": "assertion" if found_fail else "crash",
                                 "failed_tests": found_fail[:6],
                                 "first_failure": _first_failure(output)})
        return {"files": results, "passed": passed, "failures": failures,
                "killed": bool(failures), "seconds": round(time.monotonic() - started, 2)}

    def apply(self, mutation) -> tuple:
        """(ok, reason, line). Exactly one anchor, or nothing is written."""
        target = self.path / mutation["file"]
        if not target.exists():
            return False, "file not found in the scratch copy", None
        text = target.read_text(encoding="utf-8")
        count = text.count(mutation["anchor"])
        if count != 1:
            return False, ("the anchor appears %d times in %s" % (count, mutation["file"])), None
        line = text[:text.index(mutation["anchor"])].count("\n") + 1
        self.originals[mutation["id"]] = (target, text)
        target.write_text(text.replace(mutation["anchor"], mutation["replace"], 1),
                          encoding="utf-8")
        self.clear_bytecode()
        self.applied = mutation["id"]
        return True, "", line

    def restore(self) -> bool:
        if self.applied is None:
            return True
        target, text = self.originals.pop(self.applied)
        target.write_text(text, encoding="utf-8")
        self.applied = None
        self.clear_bytecode()
        return target.read_text(encoding="utf-8") == text

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def _first_failure(output: str) -> str:
    for line in output.splitlines():
        if line.startswith("FAIL ") or "Error" in line or "assert" in line.lower():
            return one_line(line, 220)
    return one_line(output.strip().splitlines()[-1] if output.strip() else "", 220)


def run(ctx, rec):
    before = tree_hash(Path(ctx.repo))
    python = ctx.python or sys.executable

    try:
        scratch = Scratch(Path(ctx.repo), python)
    except Exception as error:
        reason = ("a scratch copy of the repository could not be made: " + str(error))
        rec.probe("s15/scratch_copy", claim="The mutations run in a copy, never in the tree.",
                  request={"source": str(ctx.repo)}, expected={"copy": True},
                  pass_condition=["the copy exists"], severity="critical",
                  run=lambda reason=reason: (_ for _ in ()).throw(Skip(reason)))
        return
    try:
        _probes(ctx, rec, scratch, before, python)
    finally:
        scratch.close()


def _probes(ctx, rec, scratch, before, python):
    deadline = time.monotonic() + TOTAL_BUDGET_S

    def scratch_copy():
        present = [name for name in TEST_FILES if (scratch.path / name).exists()]
        outside = scratch.path.resolve() != Path(ctx.repo).resolve()
        checks = [
            check("the copy holds every test file the runner will use",
                  len(present) == len(TEST_FILES), present),
            check("the copy is outside the working tree", outside, str(scratch.path)),
            check("the copy holds the shipped backend",
                  (scratch.path / "backend" / "planner.py").exists(), True),
        ]
        return {"actual": {"scratch": str(scratch.path), "test_files": present,
                           "working_tree": str(ctx.repo)}, "checks": checks}

    rec.probe("s15/scratch_copy",
              claim="Every mutation runs in a temporary copy of the repository, outside the "
                    "working tree.",
              request={"source": str(ctx.repo), "excluded": sorted(SKIP_DIRS)},
              expected={"copy_outside_tree": True, "test_files": len(TEST_FILES)},
              pass_condition=["every test file is present", "the copy is outside the tree"],
              severity="critical", run=scratch_copy)

    baseline = scratch.run_tests()
    declared = declared_tests(scratch.path)

    def baseline_green():
        counts = {name: entry.get("passed") for name, entry in baseline["files"].items()}
        checks = [
            check("every test file exits 0", not baseline["failures"], baseline["failures"]),
            check("every test file defines at least one test",
                  all(declared.get(name, 0) > 0 for name in counts), declared),
        ]
        for name in sorted(counts):
            checks.append(check("%s runs every test it defines" % name,
                                counts.get(name) == declared.get(name),
                                {"defined": declared.get(name),
                                 "passed": counts.get(name)}))
        checks.append(check("the total is the sum of what the files define",
                            baseline["passed"] == sum(declared.get(name, 0)
                                                      for name in counts),
                            {"defined_total": sum(declared.get(name, 0) for name in counts),
                             "passed_total": baseline["passed"]}))
        return {"actual": {"counts": counts, "defined": declared,
                           "total": baseline["passed"],
                           "seconds": baseline["seconds"],
                           "files": {name: {k: v for k, v in entry.items() if k != "tail"}
                                     for name, entry in baseline["files"].items()}},
                "checks": checks}

    rec.probe("s15/baseline_green",
              claim="The unmutated copy passes every test it defines, so a killed mutation "
                    "means something.",
              request={"command": "python tests/test_<name>.py", "cwd": "the scratch copy"},
              expected={"total_passing": "the number of tests the files define",
                        "failures": []},
              pass_condition=["every file exits 0",
                              "every test defined in a file runs and passes"],
              severity="critical", run=baseline_green)

    def _mutation_probe(mutation, index):
        def run_mutation():
            if time.monotonic() > deadline:
                raise Skip("the suite reached its %ds budget before this mutation ran"
                           % TOTAL_BUDGET_S)
            ok, reason, line = scratch.apply(mutation)
            if not ok:
                return {"actual": {"applied": False, "reason": reason},
                        "checks": [check("the anchor is present exactly once", False, reason)]}
            try:
                result = scratch.run_tests()
            finally:
                restored = scratch.restore()
            checks = [
                check("the anchor is present exactly once", True, line),
                check("the file is restored byte for byte after the run", restored, restored),
            ]
            # A kill by assertion is a test noticing the bug. A kill by crash is the test
            # file falling over, which still fails a CI run but says less about coverage,
            # so the two are named separately in the evidence.
            flaws = [flaw("the mutation survived: %s" % mutation["why"],
                          not result["killed"])]
            return {"actual": {"applied": True, "line": line, "label": mutation["label"],
                               "killed": result["killed"],
                               "passing_tests": result["passed"],
                               "failures": result["failures"],
                               "seconds": result["seconds"],
                               "anchor": mutation["anchor"],
                               "replace": mutation["replace"]},
                    "checks": checks, "flaws": flaws}

        rec.probe("s15/mut_%02d_%s" % (index, mutation["id"]),
                  claim="The existing tests kill this mutation: %s in %s."
                        % (mutation["label"], mutation["file"]),
                  request={"file": mutation["file"], "anchor": mutation["anchor"],
                           "replace": mutation["replace"], "why_it_matters": mutation["why"]},
                  expected={"killed": True},
                  pass_condition=["the anchor is present exactly once",
                                  "the test run fails, so the mutation is killed"],
                  severity="high", run=run_mutation)

    for control in CONTROLS:
        def run_control(control=control):
            ok, reason, line = scratch.apply(control)
            if not ok:
                if control["id"] == "control_missing_anchor":
                    checks = [check("an absent anchor is refused, not applied", True, reason)]
                    return {"actual": {"applied": False, "reason": reason}, "checks": checks}
                return {"actual": {"applied": False, "reason": reason},
                        "checks": [check("the anchor is present exactly once", False, reason)]}
            try:
                result = scratch.run_tests()
            finally:
                restored = scratch.restore()
            expected_kill = control["id"] == "control_killed"
            checks = [
                check("the anchor is present exactly once", True, line),
                check("the control behaves as the runner expects",
                      result["killed"] == expected_kill,
                      {"killed": result["killed"], "expected": expected_kill}),
                check("the file is restored byte for byte", restored, restored),
            ]
            return {"actual": {"applied": True, "line": line, "killed": result["killed"],
                               "expected_killed": expected_kill,
                               "passing_tests": result["passed"],
                               "failures": result["failures"]},
                    "checks": checks}

        rec.probe("s15/%s" % control["id"],
                  claim=("The runner reports this control as %s, which is what proves the "
                         "harness itself works." % ("killed" if control["id"] == "control_killed"
                                                    else "not applicable"
                                                    if control["id"] == "control_missing_anchor"
                                                    else "survived")),
                  request={"file": control["file"], "anchor": control["anchor"],
                           "replace": control["replace"]},
                  expected={"killed": control["id"] == "control_killed"},
                  pass_condition=["the control is applied or refused exactly as described",
                                  "the outcome matches what the control is for"],
                  severity="critical", run=run_control)

    for index, mutation in enumerate(MUTATIONS, 1):
        _mutation_probe(mutation, index)

    # Determinism: the same mutation, run twice, must reach the same verdict.
    def determinism():
        if time.monotonic() > deadline:
            raise Skip("the suite reached its %ds budget before the determinism check"
                       % TOTAL_BUDGET_S)
        sample = MUTATIONS[0]
        verdicts = []
        for _ in range(2):
            ok, reason, _line = scratch.apply(sample)
            if not ok:
                raise Skip("the determinism sample could not be applied: " + reason)
            try:
                verdicts.append(scratch.run_tests()["killed"])
            finally:
                scratch.restore()
        checks = [check("both runs reach the same verdict", verdicts[0] == verdicts[1], verdicts)]
        return {"actual": {"mutation": sample["id"], "verdicts": verdicts}, "checks": checks}

    rec.probe("s15/mutation_determinism",
              claim="The same mutation, run twice, reaches the same verdict, so a survivor is "
                    "a hole and not a coin flip.",
              request={"mutation": MUTATIONS[0]["id"], "rounds": 2},
              expected={"verdicts": "identical"},
              pass_condition=["both rounds agree"],
              severity="high", run=determinism)

    after = tree_hash(Path(ctx.repo))

    def untouched():
        changed = {name: [before[name], after[name]] for name in before if before[name] != after[name]}
        checks = [
            check("no file under the hashed roots changed", not changed, changed),
            check("every root hashed to something", all(
                value != "<missing>" for value in before.values()), before),
        ]
        return {"actual": {"before": before, "after": after, "changed": changed}, "checks": checks}

    rec.probe("s15/real_tree_untouched",
              claim="The working tree is byte for byte unchanged after the whole mutation run.",
              request={"roots": list(HASH_ROOTS), "before": before},
              expected={"changed": {}},
              pass_condition=["no hashed root changed"],
              severity="critical", run=untouched)
