# Solar Clerk QA

Tests only. Nothing in `qa/` ships, and no probe edits a shipped file.

## One command

```
python qa/run_all.py
```

That is the whole contract: no manual pip, no second step, no venv to activate.
One run does all of this and then stops:

1. creates `qa/.venv` if it is missing and installs `qa/requirements.txt` when that
   file lists anything (today it lists nothing, the backend is standard library only),
2. starts the local backend (`python -m backend.api --serve`) on a free port,
3. runs every suite that exists,
4. writes the report to `%USERPROFILE%\Desktop\Solar_Clerk_QA\<timestamp>\` with one
   folder per suite, a `summary.md`, a `summary.json` and a `run_meta.json`,
5. writes `qa-report-<timestamp>.zip` of that whole folder next to it,
6. prints a table of pass, fail, flawed and skipped per suite.

The exit code is always 0. A probe that crashes is recorded as a FAIL of that
probe, never as a dead run. If the backend cannot start, the report says so and
nothing is quietly green.

Useful flags: `--out <folder>` to write somewhere else, `--only 1` to run one
suite, `--keep-store` to keep the store folder the run used.

## The probe contract

Every probe writes `<probe>.json` twice. The first write happens **before** the
probe runs and holds only the declaration:

```json
{"probe_id": "api/health_200", "claim": "...", "severity": "high",
 "input": {"method": "GET", "path": "/v1/health"},
 "expected": {"status": 200, "body_keys": ["v", "ok", "build", "ai_enabled",
                                           "workflow_enabled", "evidence_enabled"]},
 "pass_condition": ["status is 200", "body keys equal the HealthResponse interface"]}
```

The second write adds `verdict`, `checks`, `flaws` and `actual`. The expected
value cannot be adjusted after the output is seen, because it is already on disk
when the output arrives. Each probe also writes a `<probe>.md` with the same
content in one readable line plus its evidence.

Four verdicts:

| Verdict | Meaning |
|---|---|
| PASS | every check in the declaration held |
| FAIL | a check did not hold: a real defect, or a contract the code breaks |
| FLAWED | the documented behaviour held, but the behaviour itself is questionable. Counted separately so it cannot hide inside a green run |
| SKIPPED | it cannot run in this configuration. The reason is always written down |

A suite "clears" when it has no FAIL. FLAWED entries are findings to read, not
noise to fix before moving on.

## Suite 1, the API surface

130 probes, seven parts, about eight seconds:

| Part | File | Covers |
|---|---|---|
| routes | `suites/s01/routes.py` | the five routes over real HTTP, wrong method, trailing slash, unknown paths, query strings, CORS on the dev origin and the Pages origin, CORS on an error, an unknown origin getting no allow header, a PUT, and the two offline labels (live refused, CSV served from the pinned replay) |
| wire | `suites/s01/wire.py` | lower case headers, UUID normalisation, `no-store`, the session never reaching a body, a header or a log line, and the two refusal reasons that must name the bytes rather than the AI |
| validation | `suites/s01/validation.py` | 66 malformed bodies: empty, non-JSON, null, array, NaN, Infinity, wrong `v`, unknown keys, every site, battery, load, soil and row bound, session and key abuse, 413, the reviewed import refusals |
| imports | `suites/s01/imports.py` | the state machine: a claimed job reading PENDING on the wire and keeping PROCESSING in the store, the 60 second deadline, the 15 minute TTL, REVIEW_REQUIRED round trip, a reviewed run end to end, row mismatch, another session, import id abuse, and the staged image being deleted |
| drift | `suites/s01/drift.py` | `web/src/contracts.ts` parsed and compared with what the backend really emits: five code lists, eight enums, ten object shapes, the import bodies, the evidence item, the error envelope |
| evidence | `suites/s01/evidence.py` | append once, the seven allowlisted fields, session isolation, a key and a session being required, the twenty receipt cap |
| variant | `suites/s01/variant.py` | one extra backend with `AI_ENABLED=1`, `AI_DAILY_LIMIT=0` and `EVIDENCE_ENABLED=0`: flags, budget refusal before any model call, evidence off on the route and in a run |

### What Suite 1 deliberately does not do

- No live model call. Bedrock is closed at the account level, so the gate and the
  refusal path are tested, not a model. That is suite 3.
- No AWS. The DynamoDB backend, the Step Functions path and the deployed Lambda are
  untouched. That is suite 11.
- No live weather. The backend runs behind a dead proxy (`server.py`, `env()`), so
  the archive and forecast success paths are untested here. The offline fallback
  and the refusal are tested, deterministically. Delete the four proxy lines in
  `harness/server.py` to let the backend reach the real provider.
- No browser. CORS is checked at the header level, not by a real page. That is
  suite 5.
- No performance or mutation bounds. Suites 9 and 15.

## Two runs, two fingerprints

`run_meta.json` carries a spec fingerprint (probe ids, inputs, expected values,
pass conditions) and a verdict fingerprint (probe id and verdict). Both must be
identical between two runs of the same commit, and they are: the fixtures use
deterministic uuid5 sessions and keys, and a preset run carries the preset clock.

Absolute timestamps inside results are not compared. The server reads the machine
clock, and freezing it would mean editing shipped code, which this harness does
not do. A CSV run therefore stamps today, and only its labels and counts are
asserted, not its timestamps.

## Adding the next suite

1. Add the module under `qa/suites/` with a `run(ctx, rec)` function.
2. In `qa/harness/registry.py`, set `"built": True` and `"module"` for that suite.
3. Write probes with `rec.probe(probe_id, claim=..., request=..., expected=...,
   pass_condition=..., severity=..., run=...)`, where `run` returns
   `{"actual": {...}, "checks": [check(label, ok, got)], "flaws": [flaw(label, found)]}`.

`check`, `flaw`, `clone` and the fixtures live in `suites/s01/common.py`; move them
to `harness/` when a second suite needs them.

## Windows notes

- The venv is `qa/.venv`, and the interpreter is `Scripts/python.exe` on Windows
  and `bin/python` elsewhere. `harness/server.py` handles both.
- The report root is `%USERPROFILE%\Desktop\Solar_Clerk_QA`. `--out` overrides it.
- No `shell=True`, no POSIX-only call, `pathlib` everywhere, UTF-8 on every write.
- Console output is ASCII only, so a Windows console codepage cannot break it.
