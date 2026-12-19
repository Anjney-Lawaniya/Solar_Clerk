# Tonight's fix round, and the list that is still open

## Fixed in this zip (shipped code, three files)

1. `web/styles.css`, `.button--primary` (+ `:hover`, `:active`): the fill was
   `var(--accent)` = #d97706, so white text sat at 3.19:1. It is now #b45309 (5.0:1),
   #92400e on hover (7.1:1) and #78350f on press (9.1:1). `--accent` is unchanged, so
   borders, marks and the sun bar keep their amber. Measured after the change:
   `a11y/contrast_on_every_text_element` passes on all 62 measured elements.
2. `web/src/view_actions.ts`, `renderChart`: the "from HH:MM IST" label moved from
   `PLOT.bottom + 26` to `PLOT.bottom + 31`, so its row clears the day labels by 17
   units instead of 12. Measured after the change: all three chart label probes pass,
   and `meta/chart_collision_detector` still reports the collision when the label is
   put back on the old row.
3. `web/src/view_input_why.ts` and `web/src/view_actions.ts`, `day()`: the wire's own
   date is checked against a real calendar before `Date` is allowed to format it, so
   `2023-02-29` prints `2023-02-29 (not a real date)` instead of `01 Mar 2023`.

Also in the same three files, because they are the same formatters and the change is
one line each: `kwh()` and `rupees()` return `n/a` for a non-finite input, `niceMax()`
returns 1 for a non-finite peak, `yKw`/`yPct` clamp a non-finite value to 0 instead of
NaN, and the chart's closing sentence no longer calls `toFixed` on a non-number. That
took suite 5 from 88 fail to 31 fail without touching the render structure.

## Still open: the smallest change for each of the three missing-field causes

Every one is a guard, not a restructure.

1. `source.weather` / `source.telemetry` missing, null or unknown
   throws `Cannot read properties of undefined (reading 'label')`.
   `web/src/view_input_why.ts`, `renderProvenance`:
   `const weather = WEATHER_BADGE[result.source.weather] ?? UNKNOWN_SOURCE;` with
   `const UNKNOWN_SOURCE = { label: "Unknown", word: "unknown", tone: "badge--idle" };`
   and the same one line for `TELEMETRY_BADGE`. Two lines, one constant.

2. A missing or non-numeric number still prints `undefined` or `NaN` where the ledger
   builds a cell by hand rather than through `kwh()`:
   `web/src/view_input_why.ts`, `renderWhy`, the `cells` array: the three expressions
   `row.residual_fraction * 100`, `row.healthy_tail.toFixed(2)` and `n.reference_n`
   need one `Number.isFinite(...)` guard each, the way `kwh()` now has. Three
   expressions in one function.
   The same file, `day()`: one more line at the top,
   `if (typeof value !== "string" || value === "") return "n/a";`, covers the eight
   timestamp cases (`backup.from`, `backup.until`, `wash.wash_at`,
   `wash.effective_rain_at`, `shift.start`, `shift.end`, `reserve_cross_at`, and the
   ledger's `date`).

3. `web/src/view_actions.ts`, `auditLine`: `result.model_rev` in the template string
   prints `undefined`. `text(auditMeta, auditLine(result))` needs
   `result.model_rev || "model revision not reported"`. One line.

Nothing above changes a computed value, a wire field or a decision: each one replaces a
thrown error or a printed `undefined`/`NaN` with a stated placeholder.
