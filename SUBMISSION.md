# Solar Clerk

**Winter Hacks, WeMakeDevs with AWS Builder Center, 17 to 20 December 2026.**

- Live page: https://anjney-lawaniya.github.io/Solar_Clerk/
- Repository: https://github.com/Anjney-Lawaniya/Solar_Clerk
- Built by: Anjney Lawaniya, IIT Patna

Solar Clerk is a rooftop solar ledger for a home or hostel in India. You give it a week of daily generation readings and it tells you one thing to do tonight, with the evidence behind that advice and the conditions that would change it.

## The problem

Winter is the hard season for a rooftop array in north India, and the most confusing one for its owner. Fog and low cloud sit over the Indo-Gangetic plain for days at a time, so the inverter chart goes flat while nothing is broken. Three different causes look identical on that chart: the weather, a dirty array, and a panel that is failing. Two expensive decisions follow. Pay someone to wash the panels, or wait? And how much battery backup should be held for the evening outage?

Most rooftop systems sold in India come with an app that shows generation and explains nothing. The owner is left guessing at the one question that costs money: how much of this gap did the weather already explain?

## What it does

One page, one ledger, five decisions:

1. **Explain the shortfall.** From clear sky down to the measured reading, in four steps: weather, temperature, soiling, unexplained. The four telescope exactly to measured minus clear sky, so the residual is an arithmetic fact rather than a guess.
2. **Wash or wait.** A wash quote in rupees against water, labour, the tariff and the energy it would recover, with a break-even date.
3. **Reserve backup for tonight.** A charge target for a stated outage window, the grid energy and cost to reach it, and whether the target is reachable at all.
4. **Shift a deferrable load.** The window with the most headroom in the next 72 hours.
5. **Export the evidence.** One receipt per opted-in run, plus a printable installer sheet.

Every answer is labelled with where its numbers came from: replay or live weather, measured or simulated readings, and every warning that applies. The advice is advisory. There is no fault diagnosis, no switching, and no instruction to open an inverter.

## Where AWS fits

The page itself is a static build on GitHub Pages. Everything that computes or stores runs on AWS in `ap-southeast-2`:

| Service | What it does here |
| --- | --- |
| API Gateway (HTTP API) | One `$default` route with CORS for the Pages origin, in front of the API Lambda |
| Lambda `solar-clerk-api` | The v1 JSON API: health, runs, imports, evidence |
| Lambda `solar-clerk-import` | The import worker that runs the deterministic gate on an uploaded screenshot |
| Step Functions | A Standard state machine with exactly three states, `ExtractAndGate`, `ReviewReady`, `Refused`, started once per upload |
| DynamoDB | One table holding import jobs and evidence receipts, with TTL on `expires_at` |
| S3 | A private bucket for uploads, public access blocked, SSE-S3, `imports/` expiring after one day |
| Bedrock | Wired to the Converse API with `apac.amazon.nova-lite-v1:0`, switched off in the deployed function |
| CloudWatch Logs | Both functions |

The live API answers here:

```text
GET https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com/v1/health
{"v": 1, "ok": true, "build": "66a2e2713e4e", "ai_enabled": false,
 "workflow_enabled": true, "evidence_enabled": true}
```

`build` is the commit the running code was built from. The page calls that API on load, and falls back to a bundled replay only if the API does not answer.

Deployment is a script, not a console session: `scripts/deploy.py` builds one pure-Python archive from an explicit allowlist (nine backend modules plus four pinned data files), refuses to ship if it crosses 100 KB, and then calls `UpdateFunctionCode` on both functions. There is no SAM, no Docker, no container, and no third-party package in the archive. The current archive is 99,803 bytes, which is 2,597 bytes under the gate.

## What is real, and what is not

Being precise about this matters more than looking impressive.

**Real:**
- The weather. Archived hourly data from the Open-Meteo archive API for Delhi, 11 to 18 January 2024 (the fog week) and 3 to 10 June 2024 (the dust window), plus live forecasts from the Open-Meteo forecast API for a run at your own coordinates. Every pinned payload records its URL and SHA-256 in `data/manifest.json`.
- The physics. NOAA solar position, Haurwitz clear sky, Erbs diffuse decomposition, plane-of-array transposition, Sandia SAPM cell temperature, a PVWatts-style DC model and a constant inverter efficiency, all in the Python standard library. Checked against reference values in `tests/test_physics.py`.
- The AWS stack. Deployed, answering, and reachable from the published page without a sign-in. The demo runs, the evidence write, and the import workflow were all exercised against the live deployment.
- The tests. 112 of them, plus a 34-check self check, all runnable with no network and no AWS.

**Not real, and labelled as such on screen:**
- The inverter readings in every preset are declared synthetic values, not a meter export. The result carries `SIMULATED_TELEMETRY` and the page shows it.
- The demo plant (3 kWp, 25 degree tilt, 180 degree azimuth, 3 kW inverter) is a declared example, not the author's roof.
- The presets run on a pinned clock (14 January 2024, 13:00 IST) because they replay archived weather. The page says "Recorded", not "today".
- The AI extraction is off in the deployed function. An uploaded screenshot comes back `REFUSED` with `AI_UNAVAILABLE`, and the page then offers a recorded extraction from a local run, labelled as recorded.
- The API is public and unauthenticated by design. There is no account and no login. `X-Solar-Session` is a UUID the caller invents: it separates one browser's receipts from another's and proves nothing about who is calling.
- The unexplained residual is an arithmetic gap, not a diagnosis. The healthy-reference exceedance is a rank against 14 declared reference days, not a fault probability.

## What was hard

**Making the arithmetic honest.** The easy version of this project draws a bar chart of "weather loss" from a single formula and calls the rest unexplained. That breaks the moment the terms do not add up. Here all four estimates come from the same plant function, so the terms telescope to the measured reading exactly, and the residual is printed rather than explained away. The reference rank was the harder part: it has to be stated as a rank, because a rank is what 14 days of data can support.

**A 100 KB Lambda with no dependencies.** pvlib would have solved the physics in an import. It is not in the archive: every formula is re-derived in the standard library and pinned against reference values, because the whole package has to stay under 100 KB with no wheels and no native code. That constraint is what makes the deploy a two-minute script instead of a container build.

**Keeping the model out of the numbers.** The model has exactly two jobs: propose candidate rows from a screenshot, and choose allowlisted phrase IDs for the bilingual brief. Code validates magic bytes, image size, header wording, row count, dates, decimals, monotonicity and physical bounds, and every number is formatted by code. The only outcomes are `REVIEW_REQUIRED` and `REFUSED` with a reason code, and any model error falls back to the fixed template. Getting the model to be useful while making it unable to invent a number took longer than the model call itself.

**A public API that cannot be used to run up a bill.** No login means the allowance is the only brake. A run or an import spends one unit, refusals are refunded, cheap reads are never counted, evidence writes are capped per session, and the AI path ships switched off so no request can reach Bedrock at all.

**Reproducibility.** A replay that changes between runs is not evidence. Every fixture is pinned with a hash, and `--emit-replay` reproduces the committed `web/public/replay.json` byte for byte.

## How it was tested

A probe harness was written alongside the build rather than after it. `python qa/run_all.py` runs fifteen suites and about 1,135 probes against the API, the planner and the physics, the model parser, the page in a real browser and the deployed stack, then writes a report folder and a zip of it. Every probe declares its expected value before it runs, so a verdict cannot be reworded once the output is in, and every suite carries a probe that breaks the thing under test to prove the assertion bites. Findings were fixed rather than documented wherever the fix was cheap. Two that hand testing had missed: the local server answered a wrong verb with an HTML page and no CORS while the deployed API answered the JSON envelope, and one missing wire field made the page print NaN and leave the Why panel blank. Breaking the source thirty eight ways then showed the original tests caught only fourteen of the breaks, and the gap tests written from those survivors now catch thirty four.

## What is next

- **Turn Bedrock on, with a budget keyed to the caller.** Nova Lite extraction is wired and tested; the deployed function has it off because the current budget is global, so the first 66 requests of a day would spend it for everyone.
- **Real inverter data.** Screenshots are a stopgap. SolarEdge, Enphase and Growatt all expose per-day exports, and the CSV path already accepts the shape they produce.
- **A per-city reference window.** The 14 reference days are Delhi. Another city needs its own declared window before the exceedance rank means anything.
- **Alerts on persistence.** The escalation rule exists in the engine (two eligible days of unexplained residual) but nothing notifies the owner yet.
- **More languages.** The brief is assembled from allowlisted phrase IDs, so adding a language is a phrase table, not a model change.

## AI tools used

Development was assisted by Google Gemini and by Instinct. At runtime, the only AI in the design is Amazon Nova Lite through Bedrock for two bounded jobs, and it is switched off in the deployed function. Every figure on the page is produced by code.

## Licence and credits

MIT. Weather data by Open-Meteo (CC BY 4.0), air quality from the Copernicus Atmosphere Monitoring Service. Formula references (NOAA, pvlib source, Sandia PV Performance Modeling Collaborative) are cited in the README and none of that code is vendored.
