# Solar Clerk: submission checklist

Winter Hacks (WeMakeDevs with AWS Builder Center). Build and submit between 17 and 20
December 2026; the form closes at midnight IST on Sunday 20 December.
Audited on 20 December 2026, 01:50 to 02:00 IST, against the live repo, the live page
and the live API.

**This file is not part of the repository.** Do not commit it.

## 1. The four required artifacts

| Artifact | Status | Who | Detail |
| --- | --- | --- | --- |
| Event check-in on WeMakeDevs | **Unverified** | Anjney | I cannot see your WeMakeDevs or Builder Center account. Check in on the Winter Hacks page, and confirm your Builder Center student verification shows verified. Rules: student verification is mandatory, before or after you submit. |
| Public repository | **Done** | Anjney | https://github.com/Anjney-Lawaniya/Solar_Clerk is public, MIT, 30 commits, all dated 17 to 20 December, so the history matches the event window. |
| Short writeup | **Done, needs pasting** | Anjney | `SUBMISSION.md`, in this zip. Covers the problem, the build, where AWS fits, what is real, what was hard, what is next, and the AI tools used (the rules require listing them). Paste it into the form field, or link it. |
| Demo video, YouTube, public or unlisted, under 3 minutes, showing AWS running | **MISSING** | Anjney | The one hard blocker. It is a recording, so it is out of my scope. Script suggestion below. |

## 2. What I changed in the repo

| File | Change |
| --- | --- |
| `README.md` | New opening: live demo link, writeup link, hackathon line, a real screenshot, and the winter framing (fog weeks in north India) in the first screen. A two-line local run right below it. The live-link and local-run details were already in the file, 100 lines down. |
| `README.md` | Fixed a stale claim: the health block said `"build": "git-commit"` and the text said the deployed code cannot be matched to a commit. The live API returns `66a2e2713e4e`, so both now say that. A judge who curls `/v1/health` would have caught the old text. |
| `SUBMISSION.md` | New. The writeup. |
| `docs/screenshots/tonight.png` | New. Captured from the live page after a Delhi fog run: the advice in English and Hindi, then the attribution waterfall. |
| `docs/screenshots/start.png` | New. Captured from the live page: the demo buttons, the site fields, the CSV and screenshot inputs. |
| `.github/workflows/tests.yml` | New. Runs the 112 tests and the self check on Python 3.10 and 3.12. Stdlib only, nothing to install. |

**Commit them together.** The README now references `docs/screenshots/tonight.png`. If
you commit the README without the image, the top of your repo shows a broken image.

```powershell
cd Solar_Clerk
# copy SUBMISSION.md, README.md, docs/ and .github/workflows/tests.yml from the zip
git add README.md SUBMISSION.md docs .github/workflows/tests.yml
git commit -m "docs: submission writeup, screenshots and a CI test workflow"
git push
```

## 3. Repo hygiene, checked

| Check | Status | Evidence |
| --- | --- | --- |
| README says what it is in the first three lines | **Fixed** | It opened with the title and one paragraph, but no live link and no image until line 100. |
| Live link near the top | **Fixed** | First line under the title now. |
| How to run it locally | **Pass** | Verified on a fresh clone with Python 3.10: the five test files pass (13, 29, 55, 8, 7 = 112), `--selfcheck` prints 34 checks passed, `npm ci` and `npm run build` succeed, `deploy.py --dry-run` builds 99,803 bytes with 2,597 to spare. |
| Licence suits a public entry | **Pass** | MIT, 2026, his name. Nothing in the repo is GPL or unlicensed. Third-party data is attributed (Open-Meteo CC BY 4.0, Copernicus). |
| `.gitignore` | **Pass** | Covers `.env`, `*.pem`, `*credentials*`, `web/node_modules/`, `web/dist/`, `dist/`, `.local_data/`, `__pycache__/`. Nothing generated is tracked: `git ls-files` has no `__pycache__`, `node_modules` or `dist`. |
| No secrets that look real | **Pass with a note** | No live key anywhere. `qa/suites/s14/meta.py` contains `AKIAIOSFODNN7EXAMPLE` and `wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY`, which are AWS's published documentation example key, planted on purpose to test the repo's own secret scanner. `scripts/show_execution.py` uses `test` and `test` for LocalStack. Both are safe. A judge who greps for `AKIA` will find the example string; worth knowing before he is asked about it. |
| No large binaries | **Pass** | Largest file is `qa/fixtures/s03/very_dark.png` at 234 KB. No zip, no model, no video, no notebook output. |
| No dead links | **Pass** | All 13 external links in the README return 200 (Open-Meteo, NOAA, pvlib, Sandia PVPMC, Copernicus, GitHub). |
| Every image the README references is present | **Pass once committed** | The only image reference is `docs/screenshots/tonight.png`, which is in this zip. Before this change the README had no images at all, which is why a judge scrolling the repo page saw a wall of text. |
| Repo description and topics | **Missing** | The GitHub description is empty, so the repo card and every link preview read "Anjney-Lawaniya/Solar_Clerk" and nothing else. Set it: "Rooftop solar ledger: explains a shortfall in winter fog, and says what to charge tonight. Python on Lambda, Step Functions, DynamoDB and S3." Add topics: `aws`, `lambda`, `step-functions`, `dynamodb`, `solar`, `hackathon`, `typescript`. Two minutes, only he can do it. |
| Stray files a judge may notice | **Recommend deleting** | `solar-clerk-recorded/` is a six-file duplicate of an older `web/` (index.html, main.ts, view_input_why.ts, styles.css, one image, one CSV). It looks like scaffolding left behind. `dump_extraction.py` at the root is an older copy of `scripts/dump_extraction.py`. Neither is referenced by the README, the build, the tests or the deploy. |

## 4. Anything a judge clicks, checked live today

| Check | Result |
| --- | --- |
| Live page loads | 200. Title, hero, six sections, no console errors. |
| Demo route works without sign-in | Pass. Pressed **Delhi fog** in a browser: the badge reads `API run`, the offline banner stays hidden, the run is `run_a1d8d893f3b4`, action `PRECHARGE_ADVISED`. That result came from the deployed API, not the bundled replay. |
| API health | `GET /v1/health` returns 200 with `build: 66a2e2713e4e`, `ai_enabled: false`, `workflow_enabled: true`, `evidence_enabled: true`. |
| CORS from the Pages origin | Preflight returns 204 with `access-control-allow-origin: https://anjney-lawaniya.github.io`, methods `GET,OPTIONS,POST`. |
| Import workflow (the AWS path) | `POST /v1/imports` with a real PNG returns 202 `PENDING`; the first poll returns `REFUSED` with `AI_UNAVAILABLE` in about 4 seconds. So the Step Functions execution runs and reaches a terminal state. This is the honest demo of the workflow with AI switched off. |
| Evidence write | A run with `save_evidence: true` returns `evidence.status: saved`, `record_id: ev_f457a47d9347`, and the same receipt comes back from `GET /v1/evidence` for that session. DynamoDB write confirmed end to end. |
| Live weather run | A run at 28.61 N, 77.21 E returned 200 in 1.9 s, fetched today's forecast from Open-Meteo from inside the Lambda (`weather: live`), 72 forecast rows, action `NEEDS_INPUT` because there are no measured readings. The "Use my location" path works. |
| Fresh-clone commands | All pass, listed in section 3. |

**One thing to know before recording.** On a cold page load the ledger is empty until a
demo is pressed: the header badge says "No run yet". That is by design, but it means the
first frame of your video should be a demo that has already run, not the empty page.
Auto-running `delhi-fog` on load would fix it properly; that is a code change, and I
have not made it.

## 5. Standard artifacts: what a judge notices, and what is noise

| Artifact | Verdict |
| --- | --- |
| CI workflow running the tests | **Worth adding, added.** A green tick next to the latest commit on the repo page is the cheapest proof that "112 tests pass" is true. This is the only one of the five that a judge can see without opening a file. |
| `CONTRIBUTING.md` | **Noise here.** A solo, four-day entry. Nothing to contribute to and no time for anyone to try. |
| `CODE_OF_CONDUCT.md` | **Noise.** Standard for a project with a community. This has none. |
| `SECURITY.md` | **Skip.** The README already has a longer, more specific Security posture section than a stub file would hold, and a judge who cares about the unauthenticated API will read that. A separate file would only point at it. |
| Issue templates | **Noise.** Zero issues, zero contributors, one author. |

## 6. The video: what has to be in it

Rules: public or unlisted YouTube, under three minutes, and it has to show AWS running.
A feature that appears only in the writeup does not count.

Suggested 100 seconds, screen recording, no face needed:

1. **0:00 to 0:15, the problem.** A Delhi inverter chart going flat in January fog. One
   sentence: "This is not a broken panel, it is a fog week, and the owner cannot tell."
2. **0:15 to 0:45, the live page.** Open https://anjney-lawaniya.github.io/Solar_Clerk/,
   press Delhi fog, point at the `API run` badge, read tonight's action and the waterfall.
3. **0:45 to 1:10, AWS actually running.** Open
   `https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com/v1/health` in a tab so the
   JSON with `ok: true` and `build: 66a2e2713e4e` is on screen. Then the AWS console: the
   Step Functions executions list for `solar-clerk-import-demo` showing your execution, or
   the DynamoDB table with the evidence item. One of these, on camera.
4. **1:10 to 1:30, what is real.** Say the readings are simulated and the AI is off, and
   that the page says so. This scores better than pretending.
5. **1:30 to 1:40, close.** Repo URL on screen.

Check the link opens in a signed-out browser before submitting, and paste the same link
in the form.

## 7. Order of work from here

1. Set the repo description and topics (2 minutes, GitHub settings).
2. Commit `README.md`, `SUBMISSION.md`, `docs/` and `.github/workflows/tests.yml` together and push. Watch the Tests workflow go green.
3. Optionally delete `solar-clerk-recorded/` and root `dump_extraction.py`.
4. Record the video against the live page and the live API. Upload unlisted.
5. Confirm the event check-in and the Builder Center verification.
6. Fill the form: repo URL, video URL, writeup. Submit before midnight IST.
