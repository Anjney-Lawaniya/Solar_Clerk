# Solar Clerk

Winter Hacks, WeMakeDevs with AWS Builder Center, 17 to 20 December 2026.

- Live page: https://anjney-lawaniya.github.io/Solar_Clerk/
- Repository: https://github.com/Anjney-Lawaniya/Solar_Clerk
- Demo video: https://youtu.be/dBpJF0v0EOY
- Built by: Anjney Lawaniya, IIT Patna

I built Solar Clerk as my Winter Hacks entry: a rooftop solar ledger for a home or hostel in India. You give it a week of daily generation readings. It tells you one thing to do tonight, with the evidence behind that advice and the conditions that would change it.

## The problem

Winter is the hard season for a rooftop array in north India, and the most confusing one for its owner. Fog and low cloud sit over the Indo-Gangetic plain for days at a time, so the inverter chart goes flat while nothing is broken. Three different causes look identical on that chart: the weather, a dirty array, and a panel that is failing. Two expensive decisions follow. Do I pay someone to wash the panels, or wait? And how much battery backup should I hold for the evening outage?

Most rooftop systems sold in India come with an app that shows generation and explains nothing. The owner is left guessing at the one question that costs money: how much of this gap did the weather already explain?

## What it does

One page, one ledger, five decisions:

1. Explain the shortfall. Clear sky down to the measured reading, in four steps: weather, temperature, soiling, unexplained. The four steps add up exactly to measured minus clear sky, so the leftover is arithmetic, not a guess.
2. Wash or wait. A wash quote in rupees, set against water, labour, the tariff and the energy the wash would recover, with a break-even date.
3. Reserve backup for tonight. A charge target for a stated outage window, the grid energy and cost to reach it, and whether the target is reachable at all.
4. Shift a deferrable load. The window with the most headroom in the next 72 hours.
5. Export the evidence. One receipt per opted-in run, plus a printable installer sheet.

Every answer is labelled with where its numbers came from: replay or live weather, measured or simulated readings, and every warning that applies. The advice is advisory. Solar Clerk does not diagnose a fault and it never tells you to open the inverter.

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

I deploy with a script rather than clicking through the console. `scripts/deploy.py` builds one pure-Python archive from an explicit allowlist: nine backend modules plus four pinned data files. It refuses to ship if the archive crosses 100 KB, then calls `UpdateFunctionCode` on both functions. There is no SAM or Docker step, and the archive holds no third-party package. It comes to 99,803 bytes today, which leaves 2,597 bytes under the gate.

## What is real, and what is not

What is real:

- The weather. Archived hourly data from the Open-Meteo archive API covers Delhi for two weeks: 11 to 18 January 2024, the fog week, and 3 to 10 June 2024, the dust window. Live forecasts come from the Open-Meteo forecast API for a run at your own coordinates. Every pinned payload records its URL and SHA-256 in `data/manifest.json`.
- The physics. NOAA solar position, Haurwitz clear sky, Erbs diffuse decomposition, plane-of-array transposition, Sandia SAPM cell temperature, a PVWatts-style DC model and a constant inverter efficiency. All of it is Python standard library. Checked against reference values in `tests/test_physics.py`.
- The AWS stack. Deployed, answering, and reachable from the published page without a sign-in. I ran the demo, the evidence write and the import workflow against the live deployment.
- The tests. 112 of them, plus a 34-check self check, all runnable with no network and no AWS.

What is not real, and is labelled as such on screen:

- The inverter readings in every preset are declared synthetic values, not a meter export. The result carries `SIMULATED_TELEMETRY` and the page shows it.
- The demo plant (3 kWp, 25 degree tilt, 180 degree azimuth, 3 kW inverter) is a declared example. It is not my roof.
- The presets run on a pinned clock (14 January 2024, 13:00 IST) because they replay archived weather. The page says "Recorded", not "today".
- The AI extraction is off in the deployed function. An uploaded screenshot comes back `REFUSED` with `AI_UNAVAILABLE`, and the page then offers a recorded extraction from a local run, labelled as recorded.
- The API is public and unauthenticated by design. There is no account and no login. `X-Solar-Session` is a UUID the caller invents: it separates one browser's receipts from another's and proves nothing about who is calling.
- The unexplained residual is an arithmetic gap, not a diagnosis. The healthy-reference exceedance is a rank against 14 declared reference days, not a fault probability.

## What was hard

The arithmetic came first. It is easy to draw a bar chart of "weather loss" from one formula and call everything else unexplained. That falls apart the moment the terms do not add up. Here all four estimates come from the same plant function, so they telescope to the measured reading exactly. The residual is printed, not explained away. The reference rank took me longer. It has to be stated as a rank, because a rank is what 14 days of data can support.

The 100 KB archive was the real constraint. pvlib would have given me the physics in one import, and I could not ship it. The whole package has to stay under 100 KB, with no wheels and no native code. So every formula is re-derived in the standard library and pinned against reference values.

The model has exactly two jobs. It proposes candidate rows from a screenshot, and it chooses allowlisted phrase IDs for the bilingual brief. Code validates the magic bytes, the image size, the header wording, the row count, the dates, the decimals, monotonicity and the physical bounds. Every number is formatted by code. The only outcomes are `REVIEW_REQUIRED` and `REFUSED` with a reason code, and any model error falls back to the fixed template. Getting it useful without letting it invent a number took longer than the model call itself.

With no login, the allowance is the only brake on the bill. A run or an import spends one unit, and a refusal is refunded. Cheap reads are never counted and evidence writes are capped per session. Bedrock is the one path I could not leave open. I wired Nova Lite to the Converse API, tested it, and then switched it off in the deployed function, because the daily budget is global and the first 66 requests of a day would spend it for everyone.

A replay that changes between runs is not evidence. Every fixture is pinned with a hash, and `--emit-replay` reproduces the committed `web/public/replay.json` byte for byte.

## How it was tested

I wrote a probe harness alongside the build instead of after it. `python qa/run_all.py` runs fifteen suites and about 1,135 probes. They cover the API, the planner, the physics, the model parser, the page in a real browser and the deployed stack. It writes a report folder and a zip of it. Every probe declares its expected value before it runs, so a verdict cannot be reworded once the output is in. Every suite also carries a probe that breaks the thing under test, to prove the assertion bites. Where a fix was cheap, I fixed the finding instead of writing it down.

Hand testing missed two things. The local server answered a wrong verb with an HTML page and no CORS, while the deployed API answered the JSON envelope. And one missing wire field made the page print NaN and leave the Why panel blank. Then I broke the source thirty eight ways to see what the tests would catch: the original tests caught fourteen. The gap tests I wrote from the survivors now catch thirty four.

## What is next

- Turn Bedrock on, with a budget keyed to the caller. Extraction is wired and tested, so the work left is giving each session its own allowance instead of spending one global budget.
- Take real inverter data. Screenshots are a stopgap. SolarEdge, Enphase and Growatt all expose per-day exports, and the CSV path already accepts the shape they produce.
- Give each city its own reference window. The 14 reference days are Delhi, and another city needs its own declared window before the exceedance rank means anything.
- Send alerts when a gap persists. The escalation rule is in the engine (two eligible days of unexplained residual), but nothing notifies the owner yet.
- Add languages. The brief is assembled from allowlisted phrase IDs, so a new language is a phrase table, not a model change.

## AI tools used

I used Google Gemini and Instinct while developing this. At runtime the only AI in the design is Amazon Nova Lite through Bedrock, for the two bounded jobs above. It is switched off in the deployed function. Every figure on the page is produced by code.

## Licence and credits

MIT. Weather data by Open-Meteo (CC BY 4.0), air quality from the Copernicus Atmosphere Monitoring Service. Formula references (NOAA, pvlib source, Sandia PV Performance Modeling Collaborative) are cited in the README and none of that code is vendored.
