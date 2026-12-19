# Suite 5: frontend breakage

A real browser, the built page, and one wire field mutated at a time.

- `meta` proves each detector can fail (console, uncaught error, undefined/NaN scan,
  the per-section render check, the mutation plumbing, the refusal path).
- `wire_mutations` walks every field in `qa/fixtures/s05/wire_fields.json` with every
  mutation that applies to its type, then every enum value the contract lists, then
  the body as a whole and the array bounds (0 rows, 10000 rows).
- `environment` covers offline, a 350 ms link, a refresh mid flight, corrupt
  localStorage, a full localStorage during a receipt save, and storage that throws.
- `print_sheet` judges the print stylesheet as the PDF Chromium produces: one page,
  nothing clipped, the Hindi line present, no demo label, no duplicated ids.

Run it through `python qa/run_all.py`. First run installs playwright and chromium.

`browser.py` is the rig the three front-end suites share (s06 and s13 import it), so
the three folders travel together.

Not covered: one browser engine, no pixel comparison, no screen reader, no deployed
API and no live model.
