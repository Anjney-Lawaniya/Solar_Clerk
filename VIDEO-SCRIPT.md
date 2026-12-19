# Video script: Solar Clerk, Winter Hacks

For the Winter Hacks submission form (WeMakeDevs with AWS Builder Center, 17 to 20 December 2026).

The form's requirement, quoted: the demo video must be published or unlisted on YouTube, not more than three minutes, and must cover "about the project", "tech stack and architecture", "how AWS was used", and optionally "learning and growth". Screen recording only, no face, solo, Windows.

Planned length 2:40. Hard limit 3:00. Read at about 2.4 words a second, which is normal speaking pace, and do not rush the numbers. If you fall behind, the cut is the second sentence of the learning section.

Everything you say is checkable from the repository or the live deployment. The last section of this file lists where each number comes from.

## Recording setup in one line

Four browser tabs in this order, so Ctrl+1 to Ctrl+4 always lands on the right one: 1 the live page, 2 the repo, 3 the health URL, 4 the AWS console on the Step Functions executions list.

## Section 1, "About the project" (0:00 to 0:40)

| Time | What is on screen | What you say (exact words) | What it proves to a judge |
| --- | --- | --- | --- |
| 0:00 to 0:20 | Tab 1, the live page at https://anjney-lawaniya.github.io/Solar_Clerk/, already loaded and already showing the Delhi fog result. The top bar with the REPLAY and SIMULATED badges, the date "Recorded 14 Jan 2024, 13:00 IST", and section 2 "What to do tonight" with the English and Hindi advice. | "Solar Clerk is a rooftop solar ledger for a home in India. Fog flattens the inverter chart for days, and the owner cannot tell a bad week from a failing panel. This demo replays a real fog week, Delhi, 11 to 18 January 2024, on archived weather." | The problem is concrete and the page is real: it loads with no sign-in and already has a computed result on screen. |
| 0:20 to 0:40 | Scroll to section 3, "Why solar output changed". The waterfall for 13 Jan 2024: Clear sky 16.0 kWh, Weather, Temperature, Soiling, Expected 9.16, Unexplained minus 0.258, Measured 8.90. Keep the day-by-day table partly visible under it. | "For each day it splits the gap from clear sky to the measured reading into weather, temperature, soiling, and what it cannot explain. On 13 January, clear sky 16.0 kWh, measured 8.9, unexplained 0.26. The parts add up exactly, so the residual is arithmetic, not a guess." | The core claim is visible and arithmetic: four terms that telescope to measured minus clear sky, with the unexplained part printed rather than explained away. |

## Section 2, "Tech stack and architecture" (0:40 to 1:00)

| Time | What is on screen | What you say (exact words) | What it proves to a judge |
| --- | --- | --- | --- |
| 0:40 to 1:00 | Ctrl+2, the repo at https://github.com/Anjney-Lawaniya/Solar_Clerk, scrolled to the "Repository layout" table in the README. The rows for backend/, web/, data/, infra/, scripts/, tests/ are the architecture in one glance. | "The page is TypeScript built with Vite, served from GitHub Pages. The engine is Python with no third party package: NOAA solar position, Haurwitz clear sky, Erbs, Sandia cell temperature, a PVWatts style DC model. Every number is formatted by code, and the model only proposes rows." | A real split between a static front end and a Python engine, and the unusual constraint stated as a choice: no dependencies, formulas re-derived. |

## Section 3, "How AWS was used" (1:00 to 2:06)

| Time | What is on screen | What you say (exact words) | What it proves to a judge |
| --- | --- | --- | --- |
| 1:00 to 1:34 | Ctrl+1, back to the live page, section 1. Click "Upload inverter screenshot" and pick the saved copy of qa/fixtures/s03/clean_table.png. Tick the consent box, click "Read the daily rows". After about four seconds the panel "The screenshot was refused" appears. Then click "Load the recorded extraction" and let the row table show. | "A screenshot goes in as a candidate. The page stages it in a private S3 bucket, and API Gateway starts a Step Functions execution. On this deployment the AI reader is off, because Bedrock calls are blocked on this account, so the gate refuses the upload and the image is discarded. What follows is the recorded extraction from a real local run. And the readings in the presets are declared synthetic values, labelled Simulated on screen." | The AWS import path runs from the live page, and the limits are stated by the product itself, not hidden. This is the honest line the form rewards: what is not real, said out loud. |
| 1:34 to 1:51 | Ctrl+3, the health URL in the address bar: https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com/v1/health. The JSON on screen: v 1, ok true, build 66a2e2713e4e, ai_enabled false, workflow_enabled true, evidence_enabled true. | "The health route names the code that is running. Build 66a2e2713e4e, ai_enabled false, workflow_enabled true, evidence_enabled true. That build id is the commit the Lambda was deployed from, so the running function can be matched to a commit from outside." | The deployment is not a claim: a public route returns the commit it was built from, and the three switches that bound what it can do. |
| 1:51 to 2:06 | Ctrl+4, the AWS console already on Step Functions, State machines, solar-clerk-import-demo, Executions tab. Press refresh above the table. The newest row is the execution the upload just started, named imp_... Click it. The graph shows ExtractAndGate into Refused, status Failed, error ImportNotReady. | "This is the execution that upload started. Three states: ExtractAndGate, ReviewReady, Refused. It ended in Refused, which is a Fail state on purpose, because the gate refused with no model attached." | AWS actually ran: the console shows a fresh execution of your own state machine, with the three states from infra/import-state-machine.asl.json, ending where the design says it ends. |

## Section 4, "Learning and growth" (optional) (2:06 to 2:33)

| Time | What is on screen | What you say (exact words) | What it proves to a judge |
| --- | --- | --- | --- |
| 2:06 to 2:33 | Ctrl+2, the repo, the tests/ folder open so the five test files are listed, then the qa/ folder. | "Two things I had to learn. The Lambda archive has to stay under 100 KB, and it is 99,803 bytes, so there is no room for pvlib or a wheel: every formula is re-derived and pinned against reference values. And proving it: 112 unit tests, a 34 check self check, and 1,135 QA probes that write each expectation to disk before they run." | Growth that is specific and measurable, not a feeling. All three numbers are commands in the repo a judge can run. |

## Close (2:33 to 2:40)

| Time | What is on screen | What you say (exact words) | What it proves to a judge |
| --- | --- | --- | --- |
| 2:33 to 2:40 | Stay on the repo page, address bar readable: github.com/Anjney-Lawaniya/Solar_Clerk. | "The repo is github dot com slash Anjney dash Lawaniya slash Solar Clerk." | One place to go next, with the URL on screen for anyone watching without the description. |

## The AWS proof shot, exact clicks

Two shots carry the "AWS actually running" requirement. Do both.

1. Health payload. Tab 3, address bar: `https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com/v1/health`. Nothing to click, just Enter and let the JSON show. `build` is the commit, `workflow_enabled` is Step Functions, `evidence_enabled` is DynamoDB.
2. Step Functions execution. Before recording: sign in to the AWS console, set the region menu top right to Asia Pacific (Sydney) ap-southeast-2, open Step Functions, State machines, click solar-clerk-import-demo, open the Executions tab. Leave that tab loaded. During the take, after the upload is refused: press the refresh icon above the executions table, then click the top row (name starts imp_). The graph view shows ExtractAndGate, then Refused, status Failed, error ImportNotReady. The Failed status is the design: Refused is a Fail state in infra/import-state-machine.asl.json, so the execution ending there is the gate working.

If the console is slow or you would rather not show it, the alternate proof is the DynamoDB item. On the page, in section 6, press "Save receipt". Then console, DynamoDB, Tables, solar-clerk-demo, Explore items, Scan. The newest item has pk `SESSION#<uuid>` and sk `EV#<key>`, with a record_id starting `ev_`. That is the evidence write landing in DynamoDB.

## The honest line, in one place

Said at 1:00 to 1:34, in these words: the readings in the presets are declared synthetic values and the page labels them Simulated; the AI reader is off on the deployment because Bedrock calls are blocked on the account, so an upload is refused and the image is discarded; the extraction shown after that is a recorded one from a real local run, with Strands and qwen3-vl, and the page says so above the rows.

Do not soften this. The page already says all of it on screen, so a judge who reads the page will find the same words.

## Pre-record checklist

Window and capture:

- Screen 1920x1080, browser maximised, zoom at 100% (Ctrl+0), bookmarks bar hidden (Ctrl+Shift+B) so the page gets the height.
- Record the full screen at 30 fps with the microphone on, no webcam. OBS if it is installed, otherwise Windows Snipping Tool in record mode or Xbox Game Bar (Win+Alt+R). Do a 15 second test and play it back: your voice audible, no clipping, text legible at 100%.
- Windows notifications off: Settings, System, Notifications, turn off, or Focus assist to Alarms only.

Open, in this order, then do not touch anything else:

1. Tab 1: https://anjney-lawaniya.github.io/Solar_Clerk/ . Wait for the run to finish, open "Data info" in the top bar and confirm the badge reads "API run" with a run id. Close the Data info panel again before recording. If the badge reads "Offline replay" or the banner says "Showing a saved result", press "Try the API again" and wait.
2. Tab 2: https://github.com/Anjney-Lawaniya/Solar_Clerk , scrolled to the "Repository layout" table in the README.
3. Tab 3: the health URL above, already loaded, so the JSON is there when you switch.
4. Tab 4: the AWS console on the executions list, region ap-southeast-2, as described above.
5. Save a copy of qa/fixtures/s03/clean_table.png to your Desktop and name it inverter-table.png. That is the file you pick at 1:00. It is a small, clean generation table, 31 KB, so it is under the 1 MiB limit.
6. Notepad or a second monitor with this script, exact words only.

Close before you hit record:

- Telegram, WhatsApp, Slack, Mail, any chat app, and their notification icons.
- Every tab that is not the four above, especially anything with an account menu, an email address, or a file path you would not want on YouTube.
- The file picker after you have chosen the image, and the Windows taskbar if it shows recent apps.
- Anything that shows the AWS account email in the console header if you would rather not publish it. You can crop the frame at 1:51 to the table and graph if needed, but better to zoom the console to fit.

The three things that will ruin the take:

1. The page showing "Offline replay" or the offline banner instead of "API run". Then the video does not show AWS running, which is the requirement, and the rest of the take is wasted. Check the badge before you record, and check it again after any pause in recording.
2. The AWS console in the wrong region, or the wrong account. ap-southeast-2 is Sydney. In any other region the state machine and the table are simply not there, and the proof shot shows an empty page.
3. Running past 3:00. The form says not more than three minutes. If you are still in the learning section at 2:30, stop after the next sentence and go to the close.

## YouTube upload

Title:

    Solar Clerk: a rooftop solar ledger for winter fog weeks | Winter Hacks 2026

One line caption, for the form field if it asks for a short description:

    Solar Clerk is a rooftop solar ledger for Indian rooftops: it splits a winter shortfall into weather, temperature, soiling and the unexplained gap, then says what to charge the battery to tonight. Built on AWS Lambda, Step Functions, DynamoDB and S3.

Description, paste this under the video:

    Solar Clerk is a rooftop solar ledger for a home or hostel in India. It splits a winter shortfall into weather, temperature, soiling and an unexplained residual, then says what to charge the battery to tonight.

    Repo: https://github.com/Anjney-Lawaniya/Solar_Clerk
    Live demo: https://anjney-lawaniya.github.io/Solar_Clerk/
    Health: https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com/v1/health

    Built for Winter Hacks (WeMakeDevs with AWS Builder Center), 17 to 20 December 2026.

    AWS used: API Gateway HTTP API, two Lambda functions (solar-clerk-api and solar-clerk-import), a Step Functions Standard state machine with three states (ExtractAndGate, ReviewReady, Refused), a DynamoDB table with TTL on expires_at, a private S3 bucket with imports/ expiring after one day, and CloudWatch Logs. Bedrock is wired to the Converse API with apac.amazon.nova-lite-v1:0 and switched off on the deployment, because Bedrock calls are blocked on the account.

    What is real and what is not: the weather is archived Open-Meteo data for Delhi, 11 to 18 January 2024, and the physics is Python standard library checked against reference values. The inverter readings in the presets are declared synthetic values, and the page labels them Simulated. The AI reader is off on the deployment, so an uploaded screenshot is refused and the page offers a recorded extraction from a real local run.

    Tests: 112 unit tests, a 34 check self check, and 1,135 QA probes (python qa/run_all.py).

    Weather data by Open-Meteo (CC BY 4.0). MIT licence.

Upload settings: unlisted or public, category Science and Technology, language English, not made for kids, no age restriction. Paste the same URL into the form field.

## Where every number in this script comes from

| Said at | Number | Where it comes from |
| --- | --- | --- |
| 0:20 | clear sky 16.0 kWh, measured 8.90, unexplained minus 0.258 for 13 Jan 2024 | Live page, section 3 waterfall, from the delhi-fog run `run_a1d8d893f3b4` |
| 0:20 | 11 to 18 January 2024 | `data/` pinned fixtures, Delhi archive week, and the preset card on the page |
| 0:40 | TypeScript, Vite, GitHub Pages | `web/`, `.github/workflows/pages.yml` |
| 0:40 | Python standard library, NOAA, Haurwitz, Erbs, Sandia SAPM, PVWatts style | README "What it does", `backend/solar_pv.py`, `backend/weather.py` |
| 1:00 | private S3 bucket, Step Functions execution started by the upload | README "Built on AWS", `backend/store.py`, `infra/import-state-machine.asl.json` |
| 1:00 | Bedrock blocked, AI reader off | Live `/v1/health` shows `ai_enabled: false`; the page's own refusal text says the deployment runs without a model and Bedrock calls are refused |
| 1:34 | build 66a2e2713e4e, ai_enabled false, workflow_enabled true, evidence_enabled true | `GET https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com/v1/health`, fetched 20 Dec 2026 02:02 IST |
| 1:51 | three states ExtractAndGate, ReviewReady, Refused | `infra/import-state-machine.asl.json`, which `scripts/bootstrap_aws.py` refuses to create unless it holds exactly three states |
| 2:06 | 99,803 bytes under a 102,400 byte gate | `py -3.12 scripts/deploy.py --dry-run` |
| 2:06 | 112 tests (13 physics, 29 planner, 55 gate and API, 8 Strands image, 7 contract gaps) | `tests/`, and the CI workflow `.github/workflows/tests.yml` |
| 2:06 | 34 check self check | `py -3.12 -m backend.api --selfcheck` |
| 2:06 | 1,135 QA probes | `python qa/run_all.py`, fifteen suites |

Nothing in this script is an estimate. If a number changes before you record, change the script, not the number on screen.
