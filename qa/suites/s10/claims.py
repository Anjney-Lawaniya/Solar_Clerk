"""Suite 10, part A: every claim the README makes that a judge could check by
running something or clicking something.

Each probe quotes the sentence it is testing, states the value the sentence asserts
as the expected value, then observes the value by running the thing the sentence
describes. The expected values are literals read off the README, so they are on disk
before the observation exists; a probe whose sentence has no checkable value is not
in this file.

The four test files and the selfcheck are run once and the result is reused, because
each takes a second and five probes read the same run. The expected numbers still
come from the README, never from the run.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from qa.harness.probe import Skip

from . import readme as readme_doc
from .common import (SESSION_A, check, count_checks_passed, count_passes, flaw,
                     read_json, read_text, sha256_file, tail)
from .common import run as run_command

_CACHE = {}


def _version_tuple(value: str) -> tuple:
    """A version as a three-part tuple, so "20.19" and "20.19.0" compare equal."""
    parts = []
    for piece in str(value or "").split(".")[:3]:
        digits = re.match(r"\d+", piece)
        if not digits:
            break
        parts.append(int(digits.group(0)))
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def _allows(range_text: str, version: str) -> bool:
    """True when a declared range such as "^20.19.0 || >=22.12.0" admits `version`."""
    wanted = _version_tuple(version)
    if not wanted:
        return False
    for clause in str(range_text or "").split("||"):
        clause = clause.strip()
        try:
            if clause.startswith(">=") and wanted >= _version_tuple(clause[2:]):
                return True
            if clause.startswith("^"):
                bound = _version_tuple(clause[1:])
                if bound and wanted[0] == bound[0] and wanted >= bound:
                    return True
        except ValueError:
            continue
    return False


def _floor(range_text: str):
    """The lowest version a declared range admits, as a string."""
    floors = []
    for clause in str(range_text or "").split("||"):
        clause = clause.strip()
        for prefix in (">=", "^", ">"):
            if clause.startswith(prefix):
                parsed = _version_tuple(clause[len(prefix):])
                if parsed:
                    floors.append(parsed)
                break
    if not floors:
        return None
    return ".".join(str(part) for part in min(floors))


def _tests(ctx) -> dict:
    """Run every test file once; five probes read the same result."""
    if "tests" in _CACHE:
        return _CACHE["tests"]
    results = {}
    for path in sorted((ctx.repo / "tests").glob("test_*.py")):
        outcome = run_command([ctx.python, str(path)], cwd=ctx.repo, timeout=180)
        results[path.name] = {
            "exit": outcome["exit"], "seconds": outcome["seconds"],
            "passes": count_passes(outcome["stdout"]),
            "checks": count_checks_passed(outcome["stdout"]),
            "tail": tail(outcome["stdout"] + outcome["stderr"], 2),
            "error": outcome["error"], "timeout": outcome["timeout"],
        }
    _CACHE["tests"] = results
    return results


def _selfcheck(ctx) -> dict:
    if "selfcheck" in _CACHE:
        return _CACHE["selfcheck"]
    outcome = run_command([ctx.python, "-m", "backend.api", "--selfcheck"], cwd=ctx.repo,
                          timeout=180)
    _CACHE["selfcheck"] = {
        "exit": outcome["exit"], "seconds": outcome["seconds"],
        "checks": count_checks_passed(outcome["stdout"]),
        "passes": count_passes(outcome["stdout"]),
        "stdout": outcome["stdout"], "stderr": outcome["stderr"],
        "error": outcome["error"], "timeout": outcome["timeout"],
    }
    return _CACHE["selfcheck"]


def _deploy(ctx) -> dict:
    if "deploy" in _CACHE:
        return _CACHE["deploy"]
    outcome = run_command([ctx.python, "scripts/deploy.py", "--dry-run"], cwd=ctx.repo,
                          timeout=180)
    text = outcome["stdout"] + outcome["stderr"]
    size = re.search(r"archive\s+\S+:\s+(\d+)\s+bytes", text)
    head = re.search(r"build gate ok:\s+(\d+)\s+bytes of headroom", text)
    _CACHE["deploy"] = {"exit": outcome["exit"], "bytes": int(size.group(1)) if size else None,
                        "headroom": int(head.group(1)) if head else None,
                        "text": tail(text, 3), "error": outcome["error"]}
    return _CACHE["deploy"]


def run_part(ctx, rec):
    client = ctx.client
    repo = ctx.repo

    # The document is the declaration. Everything below is read out of it here,
    # before a single probe is declared, so a rewritten README moves the expectation
    # with it and a probe can only fail on a real disagreement with the file.
    doc = readme_doc.load(repo)
    README = {
        "tests_total": (doc["tests_total"]["quickstart_sentence"] + " The What is "
                        "verified table states the same count: "
                        + doc["tests_total"]["verified_sentence"]),
        "tests_total_quickstart": doc["tests_total"]["quickstart"],
        "tests_total_verified": doc["tests_total"]["verified"],
        "tests_split": doc["tests_split"]["sentence"],
        "tests_split_groups": doc["tests_split"]["groups"],
        "tests_block": doc["tests_block"]["files"],
        "tests_block_sentence": doc["tests_block"]["sentence"],
        "selfcheck": doc["selfcheck"]["count"],
        "selfcheck_sentence": doc["selfcheck"]["sentence"],
        "archive": doc["archive"],
        "archive_sentence": doc["archive"]["sentence"],
        "presets": doc["presets"]["warnings"],
        "preset_labels": doc["presets"]["labels"],
        "presets_sentence": doc["presets"]["sentence"],
        "bedrock": doc["bedrock"],
        "node_versions": doc["node"]["versions"],
        "node_sentence": doc["node"]["sentence"],
        "path_a": doc["path_a"]["sentence"],
        "path_a_fallback": doc["path_a"]["claims_fallback"],
        "aws_status": doc["aws_status"]["deployed"],
        "aws_status_sentence": doc["aws_status"]["sentence"],
        "health": doc["aws_status"]["health"],
        "gate": doc["gate"]["sentence"],
        "modules": doc["modules"]["sentence"],
        "replay": doc["replay"]["sentence"],
        "api_default": doc["api_default"]["sentence"],
        "no_login": doc["no_login"],
        "manifest": doc["manifest"],
        "pvlib": doc["pvlib"],
        "hindi": doc["hindi"],
        "routes": doc["routes"],
        "print": doc["print"],
        "asl": doc["asl"]["sentence"],
        "smoke": doc["smoke"]["sentence"],
        "localstack": doc["localstack"]["sentence"],
        "bucket": doc["bucket"],
    }
    parsed = {
        "tests count in the quickstart": doc["tests_total"]["quickstart"],
        "tests count in the verified table": doc["tests_total"]["verified"],
        "per-file counts in the test block": doc["tests_block"]["files"] or None,
        "split in the verified table": doc["tests_split"]["groups"] or None,
        "selfcheck count": doc["selfcheck"]["count"],
        "archive bytes": doc["archive"]["bytes"],
        "archive headroom": doc["archive"]["headroom"],
        "preset warning table": doc["presets"]["warnings"] or None,
        "preset labels": doc["presets"]["labels"] or None,
        "bedrock statement": (doc["bedrock"]["claims_fallback"]
                              or doc["bedrock"]["denies_fallback"]) or None,
        "node versions": doc["node"]["versions"] or None,
        "Path A paragraph": doc["path_a"]["sentence"] or None,
        "AWS status paragraph": doc["aws_status"]["sentence"] or None,
        "published health document": doc["aws_status"]["health"] or None,
        "build gate bytes": doc["gate"]["bytes"],
        "module counts": doc["modules"]["code"],
        "replay run id": doc["replay"]["run_id"],
        "smoke check count": doc["smoke"]["checks"],
        "state machine states": doc["asl"]["states"],
        "default API base": doc["api_default"]["url"],
        "LocalStack image": doc["localstack"]["image"],
    }

    # -- the test count ----------------------------------------------------- #

    def tests_total():
        results = _tests(ctx)
        total = sum(row["passes"] for row in results.values())
        quick = README["tests_total_quickstart"]
        verified = README["tests_total_verified"]
        return {"actual": {"per_file": {name: row["passes"] for name, row in results.items()},
                           "total": total,
                           "readme_quickstart": quick,
                           "readme_verified": verified,
                           "files": sorted(results),
                           "exits": {name: row["exit"] for name, row in results.items()}},
                "checks": [
                    check("every test file exits 0",
                          all(row["exit"] == 0 for row in results.values()),
                          {name: row["exit"] for name, row in results.items()}),
                    check("the quickstart's count is the number of tests that run",
                          quick == total, {"readme": quick, "measured": total}),
                    check("the verified table states the same count",
                          verified == total, {"readme": verified, "measured": total}),
                ]}

    rec.probe("claims/tests_total_matches_readme",
              claim=README["tests_total"],
              request={"command": "python tests/test_*.py, one file at a time, counting "
                                  "PASS lines",
                       "readme": "the count in the quickstart and in the What is "
                                 "verified table"},
              expected={"tests": README["tests_total_quickstart"],
                        "verified_tests": README["tests_total_verified"]},
              pass_condition=["every test file exits 0",
                              "the count the README states is the count that runs"],
              severity="medium", run=tests_total)

    def tests_split():
        results = _tests(ctx)
        files = sorted(results)
        measured = {name: row["passes"] for name, row in results.items()}
        block = README["tests_block"]
        groups = README["tests_split_groups"]
        placed, unplaced = {}, []
        for label, count in groups.items():
            name = readme_doc.file_for_label(label, files)
            if name is None:
                unplaced.append(label)
            else:
                placed[name] = count
        block_drift = {name: {"readme": count, "measured": measured.get(name)}
                       for name, count in block.items() if measured.get(name) != count}
        table_drift = {name: {"readme": count, "measured": measured.get(name)}
                       for name, count in placed.items() if measured.get(name) != count}
        return {"actual": {"measured": measured, "quickstart_block": block,
                           "verified_groups": groups, "placed": placed,
                           "unplaced_labels": unplaced},
                "checks": [
                    check("every split label names a test file", unplaced == [], unplaced),
                    check("each file runs the count the quickstart block states",
                          block_drift == {}, block_drift),
                    check("each file runs the count the verified table states",
                          table_drift == {}, table_drift),
                    check("the parts add up to the total the README states",
                          sum(block.values()) == README["tests_total_quickstart"],
                          {"sum_of_parts": sum(block.values()),
                           "stated_total": README["tests_total_quickstart"]}),
                ]}

    rec.probe("claims/tests_split_matches_readme",
              claim=README["tests_split"],
              request={"readme": "the per-file counts in the quickstart block and the "
                                 "split in the What is verified table",
                       "measured": "PASS lines per tests/test_*.py"},
              expected={"per_file": README["tests_block"]},
              pass_condition=["each file runs the count the README states",
                              "the parts add up to the stated total"],
              severity="medium", run=tests_split)

    def tests_listed():
        results = _tests(ctx)
        listed = README["tests_block"]
        on_disk = sorted(results)
        unlisted = [name for name in on_disk if name not in listed]
        missing = [name for name in listed if name not in on_disk]
        return {"actual": {"test_files": on_disk, "named_in_readme": sorted(listed),
                           "not_named_in_readme": unlisted,
                           "named_but_absent": missing},
                "checks": [
                    check("every test file in tests/ is named in the README's test "
                          "commands", unlisted == [], unlisted),
                    check("every file the README names exists in tests/",
                          missing == [], missing),
                ]}

    rec.probe("claims/tests_all_files_listed",
              claim=README["tests_block_sentence"],
              request={"readme_block": "the quickstart's Tests block",
                       "directory": "tests/"},
              expected={"unlisted_test_files": []},
              pass_condition=["no file in tests/ is missing from the README's commands",
                              "no file the README names is missing from tests/"],
              severity="low", run=tests_listed)

    # -- the parse ---------------------------------------------------------- #

    def readme_parses():
        missing = [name for name, value in parsed.items() if value in (None, "", [], {})]
        return {"actual": {"unparsed": missing, "claims": sorted(parsed)},
                "checks": [
                    check("every claim this suite compares is present in README.md",
                          missing == [], missing),
                ]}

    rec.probe("claims/readme_claims_parse",
              claim="Every number this suite compares is read out of README.md at run "
                    "time, so a rewritten README moves the expectation with it.",
              request={"file": "README.md"},
              expected={"unparsed": []},
              pass_condition=["every parsed claim has a value"],
              severity="high", run=readme_parses)

    # -- the selfcheck ------------------------------------------------------ #

    def selfcheck_count():
        outcome = _selfcheck(ctx)
        stated = README["selfcheck"]
        return {"actual": {"exit": outcome["exit"], "checks": outcome["checks"],
                           "readme": stated, "seconds": outcome["seconds"],
                           "last_line": tail(outcome["stdout"], 1)},
                "checks": [
                    check("the documented selfcheck command exits 0",
                          outcome["exit"] == 0, outcome["exit"]),
                    check("it reports the number of API checks the README states",
                          outcome["checks"] == stated,
                          {"readme": stated, "measured": outcome["checks"]}),
                ]}

    rec.probe("claims/selfcheck_matches_readme", claim=README["selfcheck_sentence"],
              request={"command": "python -m backend.api --selfcheck", "cwd": "repo root",
                       "readme": "the API checks count"},
              expected={"exit": 0, "checks": README["selfcheck"]},
              pass_condition=["the command exits 0",
                              "it reports the number of checks the README states"],
              severity="medium", run=selfcheck_count)

    def selfcheck_offline():
        outcome = run_command([ctx.python, "-m", "backend.api", "--selfcheck"], cwd=repo,
                              timeout=180,
                      env={"HTTP_PROXY": "http://127.0.0.1:1",
                           "HTTPS_PROXY": "http://127.0.0.1:1",
                           "http_proxy": "http://127.0.0.1:1",
                           "https_proxy": "http://127.0.0.1:1",
                           "NO_PROXY": "", "no_proxy": ""})
        return {"actual": {"exit": outcome["exit"], "checks": count_checks_passed(
            outcome["stdout"]), "seconds": outcome["seconds"],
            "stderr": tail(outcome["stderr"], 2)},
            "checks": [
                check("the selfcheck passes with every outbound connection pointed at a "
                      "dead port, so it needs no network",
                      outcome["exit"] == 0, {"exit": outcome["exit"],
                                             "stderr": tail(outcome["stderr"], 2)}),
            ]}

    rec.probe("claims/selfcheck_needs_no_network",
              claim="no AWS and no network (the selfcheck row of What is verified)",
              request={"command": "python -m backend.api --selfcheck",
                       "env": {"HTTP_PROXY": "http://127.0.0.1:1",
                               "HTTPS_PROXY": "http://127.0.0.1:1"}},
              expected={"exit": 0},
              pass_condition=["the selfcheck still exits 0 with every proxy pointed at "
                              "a dead port"],
              severity="high", run=selfcheck_offline)

    # -- the build gate ----------------------------------------------------- #

    def archive_bytes():
        outcome = _deploy(ctx)
        stated = README["archive"]
        return {"actual": {"exit": outcome["exit"], "bytes": outcome["bytes"],
                           "headroom": outcome["headroom"],
                           "readme": {"bytes": stated["bytes"],
                                      "headroom": stated["headroom"]},
                           "tail": outcome["text"]},
                "checks": [
                    check("the dry run builds an archive", outcome["exit"] == 0,
                          outcome["exit"]),
                    check("the archive is the size the README reports",
                          outcome["bytes"] == stated["bytes"],
                          {"readme": stated["bytes"], "measured": outcome["bytes"]}),
                    check("the headroom is the number the README reports",
                          outcome["headroom"] == stated["headroom"],
                          {"readme": stated["headroom"],
                           "measured": outcome["headroom"]}),
                ]}

    rec.probe("claims/archive_bytes_match_readme", claim=README["archive_sentence"],
              request={"command": "python scripts/deploy.py --dry-run",
                       "readme": "the archive size and the headroom"},
              expected={"archive_bytes": README["archive"]["bytes"],
                        "headroom_bytes": README["archive"]["headroom"]},
              pass_condition=["the dry run succeeds",
                              "the archive is the size the README states",
                              "the headroom is the number the README states"],
              severity="low", run=archive_bytes,
              note="A stale number in a table a judge reads as current. Both numbers "
                   "move together, so the gate itself is intact; only the README can "
                   "be behind the code.")

    def gate_bytes():
        source = read_text(repo / "scripts" / "deploy.py")
        found = re.search(r"BUILD_GATE_BYTES\s*=\s*([0-9*\s]+)", source)
        value = None
        if found:
            try:
                value = int(eval(found.group(1), {"__builtins__": {}}, {}))  # noqa: S307
            except Exception:
                value = None
        return {"actual": {"BUILD_GATE_BYTES": value,
                           "source": (found.group(0) if found else "")},
                "checks": [
                    check("the gate constant is 100 * 1024 = 102400 bytes",
                          value == 102400, value),
                    check("the gate fails the build rather than warning",
                          "BUILD GATE FAILED" in source
                          and re.search(r"return [1-9]",
                                        source.split("BUILD GATE FAILED")[1][:1400]) is not None,
                          "a non-zero return follows BUILD GATE FAILED"
                          if "BUILD GATE FAILED" in source else "no failure text"),
                ]}

    rec.probe("claims/build_gate_102400", claim=README["gate"],
              request={"file": "scripts/deploy.py", "symbol": "BUILD_GATE_BYTES"},
              expected={"bytes": 102400, "fails_the_build": True},
              pass_condition=["the constant equals 102400", "the gate returns a failure"],
              severity="high", run=gate_bytes)

    def modules_nine():
        source = read_text(repo / "scripts" / "deploy.py")
        block = source.split("CODE_FILES = (", 1)
        code_files = re.findall(r"\"(backend/[A-Za-z_]+\.py)\"", block[1].split(")", 1)[0]) \
            if len(block) > 1 else []
        data_block = source.split("DATA_FILES = (", 1)
        data_files = re.findall(r"\"(data/[A-Za-z_.-]+)\"", data_block[1].split(")", 1)[0]) \
            if len(data_block) > 1 else []
        on_disk = sorted(path.name for path in (repo / "backend").glob("*.py"))
        return {"actual": {"code_files": code_files, "data_files": data_files,
                           "backend_on_disk": on_disk},
                "checks": [
                    check("the allowlist carries nine backend modules",
                          len(code_files) == 9, len(code_files)),
                    check("the allowlist carries four data files", len(data_files) == 4,
                          len(data_files)),
                    check("every backend module on disk is in the allowlist",
                          sorted(Path(name).name for name in code_files) == on_disk,
                          {"allowlist": sorted(Path(n).name for n in code_files),
                           "disk": on_disk}),
                ]}

    rec.probe("claims/nine_modules_four_data_files", claim=README["modules"],
              request={"file": "scripts/deploy.py", "symbols": ["CODE_FILES", "DATA_FILES"]},
              expected={"code_files": 9, "data_files": 4},
              pass_condition=["nine modules and four data files are allowlisted",
                              "no backend module is left out of the archive"],
              severity="high", run=modules_nine)

    # -- the replay --------------------------------------------------------- #

    def replay_run_id():
        target = Path(ctx.run_dir) / "s10_replay.json"
        outcome = run_command([ctx.python, "-m", "backend.api", "--emit-replay",
                               str(target)], cwd=repo, timeout=180)
        body = read_json(target, {}) or {}
        committed = read_json(repo / "web" / "public" / "replay.json", {}) or {}
        return {"actual": {"exit": outcome["exit"], "run_id": body.get("run_id"),
                           "committed_run_id": committed.get("run_id"),
                           "bytes": target.stat().st_size if target.exists() else 0},
                "checks": [
                    check("the emit command exits 0", outcome["exit"] == 0, outcome["exit"]),
                    check("it prints run_a1d8d893f3b4",
                          body.get("run_id") == "run_a1d8d893f3b4", body.get("run_id")),
                    check("the committed replay carries the same run id",
                          committed.get("run_id") == body.get("run_id"),
                          committed.get("run_id")),
                ]}

    rec.probe("claims/replay_run_a1d8d893f3b4", claim=README["replay"],
              request={"command": "python -m backend.api --emit-replay <run_dir>/s10_replay.json"},
              expected={"run_id": "run_a1d8d893f3b4"},
              pass_condition=["the emitted run id is run_a1d8d893f3b4",
                              "the committed replay carries the same id"],
              severity="high", run=replay_run_id)

    # -- the API surface ---------------------------------------------------- #

    def api_default():
        contracts = read_text(repo / "web" / "src" / "contracts.ts")
        found = re.search(r'DEFAULT_API_BASE_URL\s*=\s*"([^"]+)"', contracts)
        built = read_text(repo / "web" / "dist" / "index.html")
        bundle = ""
        for path in sorted((repo / "web" / "dist" / "assets").glob("*.js")):
            bundle += read_text(path)
        return {"actual": {"DEFAULT_API_BASE_URL": found.group(1) if found else None,
                           "in_bundle": "127.0.0.1:8000" in bundle,
                           "dist_built": bool(built)},
                "checks": [
                    check("the default API base is http://127.0.0.1:8000",
                          bool(found) and found.group(1) == "http://127.0.0.1:8000",
                          found.group(1) if found else None),
                ],
                "flaws": [flaw("the built bundle only carries the default when dist/ was "
                               "built without VITE_API_BASE_URL; the Pages build sets it "
                               "to a deployed API, so the published page never calls "
                               "127.0.0.1", bool(built) and not (
                                   "127.0.0.1:8000" in bundle))]}

    rec.probe("claims/api_default_8000", claim=README["api_default"],
              request={"file": "web/src/contracts.ts", "symbol": "DEFAULT_API_BASE_URL"},
              expected={"DEFAULT_API_BASE_URL": "http://127.0.0.1:8000"},
              pass_condition=["the default base URL is exactly http://127.0.0.1:8000"],
              severity="low", run=api_default)

    def vite_origins():
        seen = {}
        for origin in ("http://localhost:5173", "http://127.0.0.1:5173"):
            answer = client.request("OPTIONS", "/v1/runs", {"origin": origin})
            seen[origin] = answer["headers"].get("access-control-allow-origin")
        return {"actual": seen,
                "checks": [check(origin + " is echoed back", value == origin, value)
                           for origin, value in seen.items()]}

    rec.probe("claims/vite_origins_5173", claim=README["api_default"],
              request={"method": "OPTIONS", "path": "/v1/runs",
                       "origins": ["http://localhost:5173", "http://127.0.0.1:5173"]},
              expected={"both origins allowed": True},
              pass_condition=["each of the two Vite origins is echoed in "
                              "Access-Control-Allow-Origin"],
              severity="high", run=vite_origins)

    def preset_labels():
        rows = {}
        for preset in ("delhi-fog", "delhi-dust", "fault-sim", "clear-control"):
            answer = client.request("POST", "/v1/runs",
                                    {"v": 1, "source": {"kind": "preset",
                                                        "preset_id": preset},
                                     "save_evidence": False, "tariff_inr_kwh": None})
            body = answer.get("json") or {}
            rows[preset] = {"status": answer["status"],
                            "weather": (body.get("source") or {}).get("weather"),
                            "telemetry": (body.get("source") or {}).get("telemetry"),
                            "warnings": body.get("warnings")}
        stated = README["presets"]
        labels = README["preset_labels"]
        screen = read_text(repo / "web" / "src" / "view_actions.ts")
        wrong = {name: {"readme": codes,
                        "measured": (rows.get(name) or {}).get("warnings")}
                 for name, codes in stated.items()
                 if set(codes) != set((rows.get(name) or {}).get("warnings") or [])}
        codes_in_readme = sorted({code for codes in stated.values() for code in codes})
        return {"actual": {"measured": rows, "readme_table": stated,
                           "readme_labels": labels},
                "checks": [
                    check("all four presets answer 200",
                          all(row["status"] == 200 for row in rows.values()),
                          {name: row["status"] for name, row in rows.items()}),
                    check("every preset the README's table names was exercised",
                          set(stated) == set(rows),
                          {"readme": sorted(stated), "probed": sorted(rows)}),
                    check("each preset carries exactly the warnings the README lists",
                          wrong == {}, wrong),
                    check("the wire labels the runs the way the README says",
                          all(row["weather"] == "replay" for row in rows.values())
                          and all(row["telemetry"] == "simulated"
                                  for row in rows.values()),
                          {name: [row["weather"], row["telemetry"]]
                           for name, row in rows.items()}),
                    check("the page has words for every warning code the README lists",
                          all(code + ":" in screen for code in codes_in_readme),
                          codes_in_readme),
                ]}

    rec.probe("claims/preset_labels_match_readme", claim=README["presets_sentence"],
              request={"method": "POST", "path": "/v1/runs",
                       "presets": ["delhi-fog", "delhi-dust", "fault-sim",
                                   "clear-control"],
                       "readme": "the preset warning table"},
              expected={"warnings_per_preset": README["presets"]},
              pass_condition=["every preset answers 200",
                              "each preset carries the warnings the README lists",
                              "the page maps every code it lists to words"],
              severity="high", run=preset_labels)

    def no_login():
        anonymous = client.request("POST", "/v1/runs",
                                   {"v": 1, "source": {"kind": "preset",
                                                       "preset_id": "delhi-fog"},
                                    "save_evidence": False, "tariff_inr_kwh": None})
        backend = ""
        for path in sorted((repo / "backend").glob("*.py")):
            backend += read_text(path)
        login_words = [word for word in ("Authorization", "login", "password", "oauth",
                                         "signin", "sign-in", "jwt")
                       if word.lower() in backend.lower()]
        return {"actual": {"anonymous_status": anonymous["status"],
                           "auth_words_in_backend": login_words},
                "checks": [
                    check("a run with no header at all answers 200",
                          anonymous["status"] == 200, anonymous["status"]),
                    check("the backend has no authentication code at all",
                          login_words == [], login_words),
                ]}

    rec.probe("claims/no_account_no_login", claim=README["no_login"],
              request={"method": "POST", "path": "/v1/runs", "headers": {},
                       "body": "preset delhi-fog"},
              expected={"status": 200, "auth_words_in_backend": []},
              pass_condition=["an anonymous run succeeds",
                              "no authentication code exists in backend/"],
              severity="medium", run=no_login)

    # -- provenance --------------------------------------------------------- #

    def manifest_hashes():
        manifest = read_json(repo / "data" / "manifest.json", {}) or {}
        rows = []
        for source in manifest.get("sources") or []:
            role = str(source.get("role") or "")
            path = repo / "data" / "raw" / (role + ".json")
            actual = sha256_file(path) if path.exists() else ""
            rows.append({"role": role, "url_present": bool(source.get("url")),
                         "declared": (source.get("sha256") or "")[:16],
                         "actual": actual[:16],
                         "match": bool(actual) and actual == source.get("sha256")})
        fixtures = []
        for role in ("fog-weather", "dust-weather"):
            block = manifest.get(role) or {}
            path = repo / str(block.get("path") or "")
            actual = sha256_file(path) if path.exists() else ""
            fixtures.append({"role": role, "declared": (block.get("sha256") or "")[:16],
                             "actual": actual[:16],
                             "match": bool(actual) and actual == block.get("sha256")})
        return {"actual": {"sources": rows, "fixtures": fixtures},
                "checks": [
                    check("every source entry has a URL and a SHA-256",
                          all(row["url_present"] and row["declared"] for row in rows),
                          rows),
                    check("every raw payload matches its declared SHA-256",
                          all(row["match"] for row in rows), rows),
                    check("every derived fixture matches its declared SHA-256",
                          all(row["match"] for row in fixtures), fixtures),
                ]}

    rec.probe("claims/manifest_sha256_matches", claim=README["manifest"],
              request={"file": "data/manifest.json", "recompute": "sha256 of "
                        "data/raw/<role>.json for every source, and of every fixture path"},
              expected={"all hashes match": True},
              pass_condition=["each source carries a URL and a hash",
                              "each recomputed hash equals the declared one"],
              severity="high", run=manifest_hashes)

    def pvlib_absent():
        hits = []
        for path in list((repo / "backend").glob("*.py")) + list(
                (repo / "tests").glob("*.py")):
            text = read_text(path)
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith(("import pvlib", "from pvlib")):
                    hits.append(path.name + ": " + stripped)
        deploy = read_text(repo / "scripts" / "deploy.py")
        forbidden = re.search(r"FORBIDDEN\s*=\s*\(([^)]*)\)", deploy)
        return {"actual": {"pvlib_imports": hits,
                           "forbidden_tokens": forbidden.group(1) if forbidden else ""},
                "checks": [
                    check("nothing imports pvlib", hits == [], hits),
                    check("the archive allowlist refuses site-packages and wheels",
                          bool(forbidden) and "node_modules" in forbidden.group(1),
                          forbidden.group(1) if forbidden else "no FORBIDDEN list"),
                ]}

    rec.probe("claims/pvlib_never_imported", claim=README["pvlib"],
              request={"scan": ["backend/*.py", "tests/*.py"],
                       "file": "scripts/deploy.py"},
              expected={"pvlib_imports": []},
              pass_condition=["no module imports pvlib",
                              "the deploy allowlist excludes third-party code"],
              severity="medium", run=pvlib_absent)

    def hindi_allowlist():
        gate = read_text(repo / "backend" / "ai_gate.py")
        groups = re.search(r"BRIEF_GROUPS\s*=\s*\(([^)]*)\)", gate)
        answer = client.request("POST", "/v1/runs",
                                {"v": 1, "source": {"kind": "preset",
                                                    "preset_id": "delhi-fog"},
                                 "save_evidence": False, "tariff_inr_kwh": None})
        brief = (answer.get("json") or {}).get("brief") or {}
        hindi = str(brief.get("hi") or "")
        return {"actual": {"BRIEF_GROUPS": groups.group(1) if groups else None,
                           "brief_keys": sorted(brief), "hi": hindi[:80],
                           "hi_has_devanagari": any("\u0900" <= ch <= "\u097f"
                                                    for ch in hindi)},
                "checks": [
                    check("the brief is assembled from three allowlisted groups",
                          bool(groups) and "opener" in groups.group(1)
                          and "action" in groups.group(1)
                          and "caveat" in groups.group(1),
                          groups.group(1) if groups else None),
                    check("the Hindi brief is present and in Devanagari",
                          bool(hindi) and any("\u0900" <= ch <= "\u097f" for ch in hindi),
                          hindi[:60]),
                ]}

    rec.probe("claims/hindi_from_allowlisted_ids", claim=README["hindi"],
              request={"method": "POST", "path": "/v1/runs", "body": "preset delhi-fog",
                       "file": "backend/ai_gate.py", "symbol": "BRIEF_GROUPS"},
              expected={"BRIEF_GROUPS": ["opener", "action", "caveat"],
                        "hi_non_empty": True},
              pass_condition=["the phrase groups exist and are allowlisted",
                              "the Hindi line is present Devanagari text"],
              severity="medium", run=hindi_allowlist)

    def five_routes():
        api = read_text(repo / "backend" / "api.py")
        dispatch = api.split("def _dispatch", 1)[1][:2600] if "def _dispatch" in api else ""
        routes = re.findall(r'parts\[0\]\s*==\s*"v1"|"runs"|"imports"|"evidence"|"health"',
                            dispatch)
        probed = {}
        for method, path in (("GET", "/v1/health"), ("POST", "/v1/runs"),
                             ("POST", "/v1/imports"), ("GET", "/v1/evidence"),
                             ("GET", "/v1/imports/" + SESSION_A)):
            probed[method + " " + path] = client.request(method, path)["status"]
        return {"actual": {"dispatch_tokens": sorted(set(routes)),
                           "statuses": probed},
                "checks": [
                    check("all five documented routes are reachable (none answers 404 "
                          "for a missing route)", all(
                              status != 404 or "imports/" in key
                              for key, status in probed.items()), probed),
                    check("the dispatch table names the five route families",
                          {"runs", "imports", "evidence", "health"} <=
                          {token.strip('"') for token in routes},
                          sorted({token.strip('"') for token in routes})),
                ]}

    rec.probe("claims/five_routes_reachable", claim=README["routes"] + " over five "
              "routes in the API surface",
              request={"routes": ["GET /v1/health", "POST /v1/runs",
                                  "POST /v1/imports", "GET /v1/evidence",
                                  "GET /v1/imports/{id}"]},
              expected={"all reachable": True},
              pass_condition=["each documented route is matched by the dispatcher and "
                              "answers with a documented status"],
              severity="medium", run=five_routes)

    # -- paper, node, asl, smoke ------------------------------------------- #

    def print_css():
        css = read_text(repo / "web" / "styles.css")
        page = re.search(r"@page\s*\{[^}]*\}", css)
        return {"actual": {"has_print_media": "@media print" in css,
                           "page_rule": page.group(0).replace("\n", " ") if page else None,
                           "a4_declared": "A4" in (page.group(0) if page else ""),
                           "no_print_rules": css.count(".no-print")},
                "checks": [
                    check("the stylesheet has a print block", "@media print" in css),
                    check("it declares an A4 page", "A4" in (page.group(0) if page else ""),
                          page.group(0) if page else "no @page rule"),
                    check("the print block hides the page and shows only the print root",
                          "body > *" in css and "#print-sheet" in css
                          and "display: block !important" in css,
                          {"hides_body_children": "body > *" in css,
                           "shows_print_root": "#print-sheet" in css}),
                ]}

    rec.probe("claims/print_a4_declared", claim=README["print"],
              request={"file": "web/styles.css", "look_for": "@page, @media print, .no-print"},
              expected={"a4": True, "print_media": True},
              pass_condition=["an A4 page rule exists", "a print block exists",
                              "screen-only controls carry .no-print"],
              severity="low", run=print_css,
              note="The page count itself is measured by suite 9, which prints the "
                   "loaded sheet through the browser.")

    def node_engine():
        vite = read_json(repo / "web" / "node_modules" / "vite" / "package.json", {}) or {}
        engines = vite.get("engines") or {}
        declared = str(engines.get("node") or "")
        stated = README["node_versions"]
        floor = _floor(declared)
        return {"actual": {"installed_vite": vite.get("version"), "engines": engines,
                           "readme_versions": stated, "engines_floor": floor},
                "checks": [
                    check("vite is installed, so the build can run",
                          bool(vite), vite.get("version")),
                    check("every Node version the README names is allowed by vite",
                          bool(stated) and all(_allows(declared, v) for v in stated),
                          {"readme": stated, "engines": declared}),
                    check("vite does not admit a version below the README's floor",
                          bool(stated) and floor is not None
                          and _version_tuple(floor) >= _version_tuple(stated[0]),
                          {"engines_floor": floor, "readme_floor": stated[:1]}),
                ]}

    rec.probe("claims/node_matches_vite", claim=README["node_sentence"],
              request={"file": "web/node_modules/vite/package.json", "field": "engines.node",
                       "readme": "the Node versions the quickstart names"},
              expected={"engines_node": "admits " + ", ".join(README["node_versions"])},
              pass_condition=["vite's declared range admits every version the README names",
                              "it does not admit anything below the README's floor"],
              severity="low", run=node_engine,
              note="Needs npm ci to have run; without it the probe records that vite is "
                   "not installed rather than guessing its engine range.")

    def asl_states():
        asl = read_json(repo / "infra" / "import-state-machine.asl.json", {}) or {}
        states = list((asl.get("States") or {}))
        bootstrap = read_text(repo / "scripts" / "bootstrap_aws.py")
        return {"actual": {"states": states,
                           "checked_in_bootstrap": "three states" in bootstrap
                           or "len(states)" in bootstrap},
                "checks": [
                    check("the state machine has exactly three states",
                          len(states) == 3, states),
                    check("they are ExtractAndGate, ReviewReady and Refused",
                          states == ["ExtractAndGate", "ReviewReady", "Refused"], states),
                    check("bootstrap_aws.py checks the count before any AWS call",
                          'len(document["States"]) != 3' in bootstrap,
                          'len(document["States"]) != 3 present'
                          if 'len(document["States"]) != 3' in bootstrap else "absent"),
                ]}

    rec.probe("claims/asl_three_states", claim=README["asl"],
              request={"file": "infra/import-state-machine.asl.json"},
              expected={"states": ["ExtractAndGate", "ReviewReady", "Refused"]},
              pass_condition=["exactly the three named states exist",
                              "the bootstrap script verifies the count"],
              severity="medium", run=asl_states)

    def smoke_count():
        script = read_text(repo / "scripts" / "smoke.ps1")
        calls = re.findall(r'^\s*Check\s+"', script, re.M)
        return {"actual": {"check_calls": len(calls),
                           "declares_six": "6 checks" in script},
                "checks": [
                    check("smoke.ps1 runs the six checks the README reports",
                          len(calls) == 6, len(calls)),
                ]}

    rec.probe("claims/smoke_six_checks", claim=README["smoke"],
              request={"file": "scripts/smoke.ps1", "count": "Check \"...\" calls"},
              expected={"check_calls": 6},
              pass_condition=["exactly six checks are invoked"],
              severity="low", run=smoke_count)

    def bedrock_claims():
        gate = read_text(repo / "backend" / "ai_gate.py")
        stated = README["bedrock"]
        has_fallback = "fallback" in gate.lower()
        return {"actual": {"model_id_from_env": "BEDROCK_MODEL_ID" in gate,
                           "fallback_in_runtime": has_fallback,
                           "readme_claims_fallback": stated["claims_fallback"],
                           "readme_denies_fallback": stated["denies_fallback"]},
                "checks": [
                    check("the model id reaches the runtime through the environment",
                          "BEDROCK_MODEL_ID" in gate),
                    check("the README says whether there is a fallback",
                          stated["claims_fallback"] or stated["denies_fallback"],
                          stated["sentence"][:160]),
                    check("the runtime has a fallback branch exactly when the README "
                          "says it does",
                          has_fallback == bool(stated["claims_fallback"]),
                          {"readme_claims_fallback": stated["claims_fallback"],
                           "runtime_has_fallback": has_fallback}),
                ]}

    rec.probe("claims/bedrock_matches_readme", claim=README["bedrock"]["sentence"],
              request={"files": ["backend/ai_gate.py", "README.md"]},
              expected={"runtime_fallback_branch":
                        README["bedrock"]["claims_fallback"]},
              pass_condition=["the runtime's fallback behaviour is the one the README "
                              "states"],
              severity="low", run=bedrock_claims)

    def localstack_pin():
        readme = read_text(repo / "README.md")
        pinned = re.findall(r"localstack/localstack:([0-9.]+)", readme)
        bootstrap = read_text(repo / "scripts" / "bootstrap_aws.py")
        return {"actual": {"readme_images": sorted(set(pinned)),
                           "in_bootstrap": sorted(set(
                               re.findall(r"localstack/localstack:([0-9.]+)", bootstrap)))},
                "checks": [
                    check("the README names one exact LocalStack image",
                          len(set(pinned)) == 1, sorted(set(pinned))),
                ],
                "flaws": [flaw("the LocalStack image is pinned in the README but not in "
                               "bootstrap_aws.py, so the script cannot pin it; the pin "
                               "lives in a command a reader copies",
                               not re.findall(r"localstack/localstack:([0-9.]+)", bootstrap)
                               and "not pinned inside the script"
                               not in read_text(repo / "README.md"))]}

    rec.probe("claims/localstack_image_pinned", claim=README["localstack"],
              request={"files": ["README.md", "scripts/bootstrap_aws.py"],
                       "pattern": "localstack/localstack:<version>"},
              expected={"distinct_versions_in_readme": 1},
              pass_condition=["the README names exactly one version"],
              severity="low", run=localstack_pin)

    def bucket_policy():
        bootstrap = read_text(repo / "scripts" / "bootstrap_aws.py")
        wanted = {"public access block": "PublicAccessBlockConfiguration" in bootstrap,
                  "SSE-S3": "AES256" in bootstrap,
                  "one day expiry": "Expiration" in bootstrap and "Days" in bootstrap}
        return {"actual": wanted,
                "checks": [check("the bootstrap declares " + name, ok, ok)
                           for name, ok in wanted.items()]}

    rec.probe("claims/s3_private_sse_expiry", claim=README["bucket"],
              request={"file": "scripts/bootstrap_aws.py"},
              expected={"public_access_block": True, "sse": "AES256", "expiry": "1 day"},
              pass_condition=["the bootstrap declares a public access block, SSE-S3 and "
                              "a one-day expiry on imports/"],
              severity="medium", run=bucket_policy)


def run(ctx, rec):
    run_part(ctx, rec)
