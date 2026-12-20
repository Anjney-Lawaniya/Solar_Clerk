# Solar Clerk

[![Tests](https://github.com/Anjney-Lawaniya/Solar_Clerk/actions/workflows/tests.yml/badge.svg)](https://github.com/Anjney-Lawaniya/Solar_Clerk/actions/workflows/tests.yml)

A rooftop solar ledger for a home or hostel in India. One screen answers what an owner actually asks when the inverter chart drops: how much of this did the weather explain, is a wash worth paying for, and what should I set the backup battery to tonight?

[Live demo](https://anjney-lawaniya.github.io/Solar_Clerk/) | [Demo video, 2 minutes 44](https://youtu.be/dBpJF0v0EOY) | [Submission writeup](SUBMISSION.md) | Built for Winter Hacks, WeMakeDevs with AWS Builder Center, 17 to 20 December 2026

![Solar Clerk after a Delhi fog run: tonight's advice in English and Hindi, above the waterfall that explains the gap](docs/screenshots/tonight.png)

Winter is the season this build is aimed at. Fog and low cloud over north India cut a
rooftop array's output for days, and the owner cannot tell a bad week from a failing
panel. The `delhi-fog` preset replays one such week, Delhi from 11 to 18 January 2024,
against archived weather.

**Fastest look:** open the live demo and press **Delhi fog**. No setup, no account. The
page calls the deployed AWS API and shows the live result.

**Local, no AWS:** `py -3.12 -m backend.api --selfcheck` (34 checks, no network), then
`cd web`, `npm ci`, `npm run dev`. Full detail in the quickstart below.

## What it does

One ledger, five decisions, kept in the same place:

1. Explain the shortfall.
2. Wash the panels or wait.
3. Reserve backup for tonight.
4. Shift a deferrable load.
5. Export the evidence if the unexplained gap persists.

The first screen shows one action, the evidence behind it, and what would change the advice. Everything is advisory. No fault diagnosis, no switching, and no instruction to open an inverter.

![The first screen: pick a demo run, or upload your own readings](docs/screenshots/start.png)

How the numbers are made:

- **Weather.** Hourly global tilted irradiance, temperature, wind and rain from Open-Meteo: the forecast API for the next days, the archive API for the past. Each pinned fixture records its URL and SHA-256 in `data/manifest.json`.
- **Physics.** NOAA solar position, Haurwitz clear sky, Erbs diffuse decomposition, plane-of-array transposition, Sandia SAPM cell temperature, a PVWatts-style DC model and a constant inverter efficiency. Pure Python standard library. pvlib is a reference for the formulas, never a runtime dependency.
- **Soiling.** A declared linear dry-day scenario (the Kimber mechanism), or the published HSU deposition equations when rainfall and PM10 and PM2.5 are present. Both are labelled a scenario, never a measurement.
- **Attribution.** Four clipping-aware AC estimates come from the same plant function, so weather, temperature, soiling and unexplained telescope exactly to measured minus clear sky. The residual is printed, not diagnosed. A healthy-reference exceedance rank over 14 declared reference days says how unusual the gap is. It is not a fault probability.
- **Decisions.** Tonight's backup target for a stated outage window, the wash quote against water, labour and the tariff, the load-shift window, and the escalation rule for a residual that persists for two eligible days.
- **Brief.** English and Hindi text assembled by code from allowlisted phrase IDs. The model never writes a number.
- **Imports.** A screenshot of an inverter table is a candidate only. The limits are explicit: 1 MiB of image, 14 rows from a screenshot, 31 daily rows from a CSV, and both are refused with the field named and a reason code. The model proposes rows; code validates the image magic bytes, the 1 MiB size limit, the header wording, the row count, every date and decimal against its own source text, monotonicity and physical bounds. The only outcomes are REVIEW_REQUIRED, where a human still confirms, and REFUSED with a reason code.
- **Evidence.** One append-only receipt per opted-in run, scoped to a browser session capability sent in `X-Solar-Session`. No account, no login, and no readings in logs.

Every preset run is labelled **Replay** and **Simulated**: archived weather on a
pinned clock, with declared synthetic inverter readings. The warnings travel inside the
result and appear on screen. What each preset actually carries, read from the API:

| Preset | Warnings |
| --- | --- |
| `delhi-fog` | `REPLAY`, `SIMULATED_TELEMETRY`, `SOILING_STATIC` |
| `delhi-dust` | `REPLAY`, `SIMULATED_TELEMETRY` |
| `fault-sim` | `REPLAY`, `SIMULATED_TELEMETRY`, `SOILING_STATIC`, `DEPOSIT_SENSITIVITY` |
| `clear-control` | `REPLAY`, `SIMULATED_TELEMETRY`, `SOILING_UNKNOWN` |

`delhi-dust` carries no soiling warning, because its soil block is present but the
soiling term is not what drives that week's advice.

## 60-second quickstart (Windows PowerShell)

Prerequisites: Python 3.10 or newer, and Node 20.19 or newer or 22.12 and above, which is the range vite 8.4.4 declares. The commands below use `py -3.12`; the whole suite, the selfcheck and the server were also run on 3.10.

**Path A, the published replay.** Open https://anjney-lawaniya.github.io/Solar_Clerk/. No setup, no account. The page is built with the deployed API as its base URL, so it calls that API first and shows the live result when the API answers. When the API does not answer, the page shows the bundled replay from `web/public/replay.json` with the offline banner up.

**Path B, local and offline.** The engine checks itself, then the page runs on the pinned replay:

```powershell
cd Solar_Clerk
py -3.12 -m backend.api --selfcheck      # 34 API checks, no AWS, no network
```

```powershell
cd web
npm ci
npm run dev                              # http://localhost:5173
```

With no backend running, the page still shows the pinned 14 Jan 2024 result from `web/public/replay.json`, with the offline banner up. That is the reader with no AWS.

To drive the page from the real engine instead, start the local server in a second window from the repository root:

```powershell
py -3.12 -m backend.api --serve --port 8000
```

The page calls `http://127.0.0.1:8000` by default, and the local server allows the Vite origins on 5173. The Python server serves the JSON API only; the page itself is the Vite build. The store defaults to `STORE_BACKEND=file` at `.local_data/store.json`.

Tests, 112 of them, with or without pytest installed:

```powershell
py -3.12 tests/test_physics.py           # 13
py -3.12 tests/test_planner.py           # 29
py -3.12 tests/test_gate_api.py          # 55
py -3.12 tests/test_strands_image.py     # 8
py -3.12 tests/test_contract_gaps.py     # 7
py -3.12 -m pytest tests -q              # if pytest is installed
```

## Built on AWS, dual mode

### Local open-source stack, the part that ran here

`bootstrap_aws.py --localstack --verify` runs real boto3 calls against a LocalStack container. The image version is given on the command line below and is not pinned inside the script:

```powershell
docker run --rm -d --name solar-clerk-localstack -p 4566:4566 localstack/localstack:4.14.0
py -3.12 -m pip install boto3
py -3.12 scripts/bootstrap_aws.py --localstack --verify
```

With `--localstack` the script talks to `http://localhost:4566` with dummy credentials and real `boto3` clients. It describes first and writes only what is missing, so a rerun changes nothing:

- the private S3 bucket `solar-clerk-demo-<suffix>`, public access blocked, SSE-S3, and `imports/` expiring after one day;
- the DynamoDB table `solar-clerk-demo`, `pk` and `sk` strings, on-demand, TTL on `expires_at`;
- the Standard state machine `solar-clerk-import-demo`, built from `infra/import-state-machine.asl.json`, which is parsed and checked for exactly three states, `ExtractAndGate`, `ReviewReady` and `Refused`, before any AWS call is made.

`--verify` then does a real put, get and delete round trip in S3 and in DynamoDB, and describes the state machine. It finishes by printing the exact PowerShell block for `py -3.12 -m backend.api --serve` on what it just built.

The optional AI path on this machine is `AI_BACKEND=strands`: the AWS Strands Agents SDK against a local Ollama model, behind the same deterministic gate.

```powershell
py -3.12 -m pip install "strands-agents[ollama]"
ollama pull llama3.2
$env:AI_ENABLED = "true"
$env:AI_BACKEND = "strands"
$env:OLLAMA_HOST = "http://127.0.0.1:11434"
$env:OLLAMA_MODEL = "llama3.2"
```

A Strands answer is wrapped in the same Converse envelope as a Nova Lite answer, so one parser and one gate judge every model. Model output can only become candidate rows for review or an allowlisted phrase ID. Anything else falls back to the fixed template.

What ran locally and what runs in the cloud:

| Piece | Where it ran for this build |
| --- | --- |
| Physics, attribution, planner, gate, bilingual brief | Local, Python standard library |
| S3, DynamoDB, Step Functions definition | LocalStack 4.14.0, run on the development machine with Docker |
| Web build and the replay page | Local Vite build, checked from a subfolder |
| Strands with Ollama extraction | Local model, same deterministic gate |
| Lambda, API Gateway, Step Functions, DynamoDB | Deployed in ap-southeast-2, see below |
| Bedrock | Not called: the deployed function has AI switched off |

### Live AWS, ap-southeast-2

```powershell
py -3.12 scripts/bootstrap_aws.py --profile solar-clerk --region ap-southeast-2 --worker-arn <solar-clerk-import-arn> --role-arn <state-machine-role-arn>
py -3.12 scripts/deploy.py --dry-run
py -3.12 scripts/deploy.py --stage demo --region ap-southeast-2 --profile solar-clerk
powershell -ExecutionPolicy Bypass -File scripts/smoke.ps1 -BaseUrl https://<api-id>.execute-api.ap-southeast-2.amazonaws.com
```

`deploy.py` builds one pure-Python archive from an explicit allowlist: the nine `backend/*.py` modules plus four pinned `data/` files. No boto3, no wheels, no native code, no SAM and no Docker. A 100 KB (102,400 byte) build gate fails the build instead of shipping a fat archive. The archive lands at `dist/solar-clerk-demo-<digest>.zip` and is uploaded with `UpdateFunctionCode` to `solar-clerk-import` and then `solar-clerk-api`, waiting for `function_updated_v2` after each. `--zip <previous.zip>` re-uploads a saved archive for rollback.

Bedrock reads one model id from `BEDROCK_MODEL_ID` and one region from `BEDROCK_REGION` (falling back to `AWS_REGION`), and calls the Converse API there. `bootstrap_aws.py` sets the model id to `apac.amazon.nova-lite-v1:0` and the region to `ap-southeast-2`. There is no second model and no fallback branch in the code: if the call fails, the AI route refuses with `AI_UNAVAILABLE` and the deterministic bilingual text stays.

Status: deployed and answering. The stack below is live in `ap-southeast-2`, and the
published page at Path A calls it:

```text
GET https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com/v1/health
{"v": 1, "ok": true, "build": "66a2e2713e4e", "ai_enabled": false,
 "workflow_enabled": true, "evidence_enabled": true}
```

What that means, switch by switch:

- `ai_enabled` is false. No request can reach Bedrock, so no token is billed. An
  uploaded screenshot is refused with `AI_UNAVAILABLE`, and the page offers the
  recorded extraction instead. Turning AI on is a separate decision and a separate
  cost.
- `workflow_enabled` is true, so `POST /v1/imports` starts one Step Functions
  execution per call. The state machine in `infra/import-state-machine.asl.json` runs
  the same gate.
- `evidence_enabled` is true, so an opted-in run writes one receipt to DynamoDB.
- `build` is the commit the running code was built from (`66a2e2713e4e` when this was
  written), so the deployed function can be matched to a commit from the outside.

The API is public and unauthenticated by design (see Security posture), so every one
of those routes is reachable by anyone with the URL. The only thing bounding the
spend today is `ai_enabled` being false.

## What is verified

Every row below is a command in this repository, run on a clean checkout, with the
number it printed. Nothing in this table is an estimate.

| Check | Result |
| --- | --- |
| `py -3.12 tests/test_physics.py` and the other four files | 112 tests pass: 13 physics, 29 planner and attribution, 55 gate and API, 8 Strands image, 7 contract gaps |
| `py -3.12 -m backend.api --selfcheck` | 34 API checks pass, with every proxy pointed at a dead port, so no AWS and no network |
| `py -3.12 scripts/deploy.py --dry-run` | archive 99,803 bytes, 2,597 bytes of headroom under the 100 KB gate |
| print to PDF of the installer sheet | one A4 page (measured through a headless browser print of the built page) |
| `npm ci` then `npm run build` | builds in under a second, 52 KB of JavaScript and 27 KB of CSS, assets referenced relatively so the page works from `/Solar_Clerk/` |
| `py -3.12 -m backend.api --emit-replay web/public/replay.json` | reproduces the committed replay byte for byte, 22,169 bytes, `run_a1d8d893f3b4` |
| the built page served locally, driven in a headless browser | first contentful paint 312 ms locally, 2.2 s at 400 kbit/s with 400 ms latency, chart drawn 154 ms after paint |
| `py -3.12 -m backend.api --serve --port 8000` from a fresh clone | answers `/v1/health`, returns a 72 hour ledger, creates `.local_data/store.json` with no manual step |

Two more checks need Docker and Windows PowerShell, so they are not part of the
portable set above:

- `scripts/bootstrap_aws.py --localstack --verify` describes the S3 bucket, the
  DynamoDB table and the state machine, creates only what is missing, then does a real
  put, get and delete round trip in each. It prints the exact PowerShell block for
  `py -3.12 -m backend.api --serve` against what it built.
- `scripts/smoke.ps1` runs six checks against a running API: health, the delhi-fog
  replay ledger, evidence save and list, cross-session isolation, the missing-session
  refusal, and an unusable image ending `REFUSED`.

Both scripts are in `scripts/` and neither is exercised by the test suite in `tests/`.

## How it is tested

`python qa/run_all.py` is the whole harness: one command, fifteen suites, about
1,135 probes. It starts the local backend on a free port, runs every suite that
exists, and writes a report folder with a `summary.md`, a `summary.json`, a
`run_meta.json` and one folder per suite, plus a zip of that folder.

- **What it covers.** The API surface, the planner and the physics, the model
  parser and its refusal path, the page in a real browser with one wire field
  mutated at a time, the deployed stack field by field, the judge's path end to
  end, and a mutation set over the source.
- **A verdict cannot be reworded.** Every probe writes its claim, input, expected
  value and pass condition to disk before it runs, and adds the verdict after. The
  expectation is on record before the output exists.
- **Every suite can fail.** Each one carries meta-probes that deliberately break
  the thing under test and show the assertion catching it. A probe that cannot be
  shown to fail is reported as flawed, not green.
- **The judge path passes end to end** against the deployed page, 21 of 21 probes,
  from the link a judge opens to the printed installer sheet.
- **The tests are tested.** 34 of the 38 deliberate mutations of the source are
  caught, up from 14 before the gap tests were written from the survivors.
  `qa/README.md` documents the contract and how to add a suite.

## Security posture

This is a demo with no account and no login, and that is a decision, not an oversight.
What it means, stated here so nobody has to find it themselves:

- **The API is public and unauthenticated.** `X-Solar-Session` and `Idempotency-Key`
  are UUIDs the caller invents. They isolate one browser's receipts from another's;
  they are not credentials and they prove nothing about who is calling.
- **The rate limit is an allowance, not a login.** A run or an import spends one unit:
  a caller may burst 30 and then sustain two a second, and the address behind them
  carries a second, larger allowance. A refusal is refunded and cheap reads are never
  counted, so the limit tracks work done. The state is per process, so the deployed
  stack's real ceiling is the gateway's stage throttle.
- **The AI path is off on the deployment.** `ai_enabled` is false, so no request can
  reach Bedrock and no token is billed. If it were on, the only limit would be a global
  daily budget of 66 calls and a lifetime budget of 200, and that budget is not keyed to
  a caller: the first 66 requests of the day spend it, whoever sends them.
- **The evidence store is append only, and writes are capped.** Any invented session
  can write a receipt, but a session holds at most 24 in its 7-day window and the next
  write is refused with `LIMIT`; the list shows the 20 newest.
- **The upload path is bounded by the contract.** 1 MiB decoded, 14 rows, PNG or JPEG,
  magic bytes sniffed before the declared type is trusted. A body larger than that is
  still read into memory before the contract sees it, so the cap protects the planner,
  not the process.
- **No secret is in the page or the history.** The built bundle carries no key, the
  code has no `eval` and no `innerHTML`, and the git history holds only the LocalStack
  dummy credentials from the bootstrap examples.
- **The page carries a Content-Security-Policy in a meta tag.** GitHub Pages sends no
  headers, so it cannot be a response header, and `frame-ancestors` is ignored in a meta
  tag, so the page still cannot forbid framing. Every API response does carry
  `X-Content-Type-Options`, `Referrer-Policy` and `X-Frame-Options`, errors included.

## Data and formula provenance

Weather and air quality:

| Source | Used for | Licence |
| --- | --- | --- |
| [Open-Meteo forecast API](https://open-meteo.com/en/docs) | the 72-hour projection | [CC BY 4.0](https://open-meteo.com/en/license) |
| [Open-Meteo archive API](https://open-meteo.com/en/docs/historical-weather-api) | the two pinned weeks, Delhi 11 to 18 Jan 2024 and 3 to 10 Jun 2024 | [CC BY 4.0](https://open-meteo.com/en/license) |
| [Open-Meteo air quality API](https://open-meteo.com/en/docs/air-quality-api), CAMS global and European forecasts | PM10 and PM2.5 for the HSU scenario | [Copernicus licence](https://www.copernicus.eu/en/access-data/copyright-and-licences) |

Weather data is attributed as "Weather data by Open-Meteo.com", linked on the page.

Formulas:

| Model | Reference |
| --- | --- |
| NOAA solar position equations | [NOAA Global Monitoring Laboratory](https://gml.noaa.gov/grad/solcalc/solareqns.PDF) |
| Haurwitz clear-sky GHI | [pvlib clearsky source](https://pvlib-python.readthedocs.io/en/stable/_modules/pvlib/clearsky.html) |
| Erbs diffuse fraction and decomposition | [pvlib.irradiance.erbs](https://pvlib-python.readthedocs.io/en/latest/reference/generated/pvlib.irradiance.erbs.html) and the [Sandia coefficients](https://github.com/sandialabs/MATLAB_PV_LIB/blob/master/pvl_erbs.m) |
| Sandia SAPM cell temperature | [pvlib.temperature.sapm_cell](https://pvlib-python.readthedocs.io/en/stable/reference/generated/pvlib.temperature.sapm_cell.html) |
| Kimber soiling model, for the dry-day mechanism | [PV Performance Modeling Collaborative](https://pvpmc.sandia.gov/modeling-guide/1-weather-design-inputs/shading-soiling-and-reflection-losses/soiling-losses/kimber-soiling-model/) |
| HSU soiling model, for the published equations | [PV Performance Modeling Collaborative](https://pvpmc.sandia.gov/modeling-guide/1-weather-design-inputs/shading-soiling-and-reflection-losses/soiling-losses/hsu-soiling-model/) and [pvlib.soiling.hsu](https://pvlib-python.readthedocs.io/en/stable/reference/generated/pvlib.soiling.hsu.html) |

pvlib is cited as a formula reference only. Nothing from pvlib is imported, and the Lambda archive contains no third-party package.

Disclosure: the presets replay archived weather on a fixed clock. Their inverter readings are declared synthetic values, not a meter export, and the engine labels them that way in the result and on screen. The unexplained residual is an arithmetic gap, not a diagnosis, and the healthy-reference rank is not a fault probability. `py -3.12 scripts/fixtures.py --dry-run` re-derives every fixture from the pinned raw payloads with no network.

## AI disclosure

Development was assisted by Google Gemini and by Instinct. At runtime, AI is restricted to two jobs: extracting candidate rows from a screenshot of an inverter table, and choosing allowlisted phrase IDs for the bilingual brief. Every number is formatted by code. Deterministic validation decides the outcome, which can only be REVIEW_REQUIRED or REFUSED with a reason code, and any model error, unknown phrase ID or truncated answer falls back to the fixed templates. The model never invents a number and never changes a decision.

## Repository layout

| Path | What it holds |
| --- | --- |
| `backend/` | the engine: `api.py` routes, `solar_pv.py`, `weather.py`, `attribution.py`, `planner.py`, `ai_gate.py`, `import_worker.py`, `store.py`, `contract.py` |
| `web/` | the page: `index.html`, `src/*.ts`, `styles.css`, and `public/replay.json`, the committed replay |
| `data/` | pinned fixtures, the untouched raw payloads, and `manifest.json` with URLs and hashes |
| `infra/` | `import-state-machine.asl.json`, three states |
| `scripts/` | `bootstrap_aws.py`, `deploy.py`, `smoke.ps1`, `fixtures.py` |
| `tests/` | the 112 tests |
| `docs/screenshots/` | the page screenshots; `tonight.png` is used above |
| `SUBMISSION.md` | the hackathon writeup: problem, build, where AWS fits, what is real |
| `ROADMAP.md` | the build spec and the frozen contracts |

## Publishing the replay on GitHub Pages

`.github/workflows/pages.yml` builds `web/` with `npm ci` and `npm run build` and publishes `web/dist` on every push to `main`. One setting is needed once: Settings, then Pages, then Source: GitHub Actions. GitHub Pages is available for a private repository on a paid plan, and for a public repository on the Free plan.
