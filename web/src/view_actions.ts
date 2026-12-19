// Solar_Clerk/web/src/view_actions.ts
// npm run check            (tsc --noEmit)
/**
 * The decision views: Headline (the action and the bilingual brief), Tonight (the
 * pre-charge block and the 72-hour chart), Wash and shift, Evidence (the receipt
 * list, the copy and print actions) and the installer sheet.
 *
 * Everything here is a renderer. The action code arrives decided, the blocks arrive
 * computed, and a block that arrived null is shown as the sentence that says why it
 * is missing rather than as a zero, a dash or an invented value.
 *
 * The installer sheet is rendered twice from the same DOM: once in place on screen,
 * and once as a clone inside the print root, so the printed page can never drift from
 * what the page shows.
 */

import type {
  ActionCode,
  BackupBlock,
  EvidenceItem,
  ForecastHour,
  HistoryDay,
  RunResult,
  ShiftBlock,
  TelemetrySource,
  WashBlock,
  WarningCode,
  WeatherSource,
} from "./contracts";

export type StatusTone = "idle" | "ok" | "warn" | "error";

export interface ActionHandlers {
  onCopyBrief: () => void;
  onSaveReceipt: () => void;
  onPrint: () => void;
}

export interface ActionsView {
  render(result: RunResult | null, provenance: "api" | "static" | null): void;
  renderEvidence(items: EvidenceItem[]): void;
  setStatus(message: string, tone: StatusTone): void;
  /** Save is offered only when this deployment can actually store a receipt. */
  setSaveAvailable(available: boolean, reason: string): void;
}

// --------------------------------------------------------------------------- //
// Formatting (kept local so the two view modules stay independent)
// --------------------------------------------------------------------------- //

const IST = "Asia/Kolkata";

function byId<T extends Element>(id: string): T {
  const found = document.getElementById(id);
  if (found === null) throw new Error(`Missing element #${id}`);
  return found as unknown as T;
}

function text(node: Element, value: string): void {
  if (node.textContent !== value) node.textContent = value;
}

function kwh(value: number): string {
  if (!Number.isFinite(value)) return "n/a";
  const abs = Math.abs(value);
  const digits = abs >= 10 ? 1 : abs >= 1 ? 2 : 3;
  return `${value.toFixed(digits)} kWh`;
}

function rupees(value: number): string {
  if (!Number.isFinite(value)) return "n/a";
  // en-IN formats a negative as "₹-149.86"; a reader wants the sign before the unit.
  const amount = new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(Math.abs(value));
  return value < 0 ? `-${amount}` : amount;
}

/**
 * The calendar day of a wire timestamp.
 *
 * `Date` rolls an impossible date forward (29 February 2023 becomes 1 March), which
 * would silently move the run by a day, so the wire's own date is checked against a
 * real calendar first. A day that cannot exist is printed as the wire wrote it and
 * flagged, never as the next day.
 */
function day(value: string): string {
  if (typeof value !== "string" || value === "") return "n/a";
  const wireDay = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
  if (wireDay !== null) {
    const year = Number(wireDay[1]);
    const month = Number(wireDay[2]);
    const date = Number(wireDay[3]);
    const probe = new Date(Date.UTC(year, month - 1, date));
    const real = probe.getUTCFullYear() === year && probe.getUTCMonth() === month - 1
      && probe.getUTCDate() === date;
    if (!real) return `${wireDay[0]} (not a real date)`;
  }
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: IST,
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(parsed);
}

function clock(value: string): string {
  if (typeof value !== "string" || value === "") return "n/a";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return `${new Intl.DateTimeFormat("en-IN", {
    timeZone: IST,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed)} IST`;
}

function dayClock(value: string): string {
  return `${day(value)}, ${clock(value)}`;
}

function hour(value: string): number {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return 0;
  return Number(
    new Intl.DateTimeFormat("en-GB", {
      timeZone: IST,
      hour: "2-digit",
      hourCycle: "h23",
    }).format(parsed),
  );
}

function shortDay(value: string): string {
  if (typeof value !== "string" || value === "") return "n/a";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: IST,
    day: "2-digit",
    month: "short",
  }).format(parsed);
}

/** The local calendar day of a wire timestamp, as YYYY-MM-DD. */
function isoDay(value: string): string {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "undated";
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: IST,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(parsed);
}

function todayIst(): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: IST,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

/**
 * The name a browser gives the printed PDF. It comes from `document.title` at the
 * moment of printing, so the sheet sets that title first: run date, then the short
 * run id, then no spaces and no colons.
 */
function sheetFileName(result: RunResult | null): string {
  if (result === null) return "Solar-Clerk_installer-sheet";
  const short = result.run_id.replace(/^run[_-]/i, "").slice(0, 8).toLowerCase();
  const suffix = short === "" ? "unidentified" : short;
  return `Solar-Clerk_installer-sheet_${isoDay(result.as_of)}_run-${suffix}`;
}

// --------------------------------------------------------------------------- //
// Words for codes: the page never prints a raw enum where a sentence will do
// --------------------------------------------------------------------------- //

const ACTION_LABEL: Record<ActionCode, string> = {
  LOAD_REDUCE: "Load cannot be carried through the outage",
  PRECHARGE_ADVISED: "Pre-charge advised",
  UNEXPLAINED_REPEAT: "Repeated unexplained shortfall",
  WASH_QUOTE: "Get a wash quote",
  RAIN_WAIT: "Wait for rain",
  SHIFT_LOAD: "Shift the deferrable load",
  NO_URGENT_ACTION: "No urgent action",
  NEEDS_INPUT: "Needs input",
};

/** The one place a raw action code turns into words a person reads. */
export function actionLabel(code: ActionCode): string {
  return ACTION_LABEL[code];
}

const WARNING_TEXT: Record<WarningCode, string> = {
  REPLAY: "Weather is a pinned replay snapshot, not a live forecast.",
  SIMULATED_TELEMETRY: "The inverter readings are declared synthetic values.",
  ASSUMED_MOUNT: "No mount was given, so the open-rack glass/polymer case is assumed.",
  SOILING_UNKNOWN: "Soiling is unknown, so it is treated as no loss and no wash advice follows.",
  SOILING_STATIC: "Soiling is a declared static scenario, not a measured one.",
  PM_FORECAST_HELD: "The particulate forecast was held back, so the dust term is unused.",
  PARTIAL_HOUR_EXCLUDED: "The current hour is incomplete and was left out of the run.",
  MISSING_WEATHER: "Some weather hours were missing, so part of the window is unavailable.",
  UNMATCHED_REFERENCE: "No matching 14-day reference, so there is no exceedance figure.",
  DEPOSIT_SENSITIVITY: "The advice would change with no soiling loss, so read it as a scenario.",
  INITIAL_SOC_BELOW_FLOOR: "The battery starts below its own floor.",
  NO_CHARGE_WINDOW: "No whole hour is left before the outage window opens.",
};

// --------------------------------------------------------------------------- //
// The 72-hour chart
// --------------------------------------------------------------------------- //

const NS = "http://www.w3.org/2000/svg";
const PLOT = { left: 48, right: 690, top: 24, bottom: 200 } as const;

function svgEl<K extends keyof SVGElementTagNameMap>(
  name: K,
  attrs: Record<string, string | number>,
): SVGElementTagNameMap[K] {
  const node = document.createElementNS(NS, name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

function niceMax(value: number): number {
  if (!Number.isFinite(value)) return 1;
  const steps = [0.25, 0.5, 0.75, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 12];
  for (const step of steps) if (value <= step) return step;
  return Math.ceil(value);
}

interface ChartInputs {
  rows: ForecastHour[];
  maxKw: number;
  targetPct: number | null;
}

function renderChart(result: RunResult | null): void {
  const grid = byId<SVGGElement>("chart-grid");
  const axis = byId<SVGGElement>("chart-axis");
  const series = byId<SVGGElement>("chart-series");
  const desc = byId<SVGDescElement>("chart-desc");
  grid.replaceChildren();
  axis.replaceChildren();
  series.replaceChildren();

  if (result === null) {
    desc.textContent = "No run loaded. The chart draws once a result arrives.";
    return;
  }
  const rows = result.forecast;
  if (rows === null || rows.length === 0) {
    desc.textContent =
      "This run has no 72-hour forecast, because the weather path was incomplete.";
    const note = svgEl("text", { x: PLOT.left, y: 110, class: "chart__axis-note" });
    note.textContent = "No 72-hour forecast in this run.";
    axis.append(note);
    return;
  }

  // A wire number that is missing or not a number becomes 0 here rather than NaN:
  // one NaN poisons the scale, every coordinate, and Chromium then rejects the
  // attribute, which loses the whole series instead of one bar.
  const finite = (value: number | null | undefined): number =>
    typeof value === "number" && Number.isFinite(value) ? value : 0;
  const peak = rows.reduce((most, row) => Math.max(most, finite(row.nominal_kwh),
                                                  finite(row.low_kwh)), 0);
  const wireTarget = result.backup === null ? null : result.backup.target_pct;
  const targetPct =
    typeof wireTarget === "number" && Number.isFinite(wireTarget) && wireTarget > 0
      ? wireTarget
      : null;
  const inputs: ChartInputs = { rows, maxKw: niceMax(peak), targetPct };

  const count = inputs.rows.length;
  const span = PLOT.right - PLOT.left;
  const x = (index: number): number => PLOT.left + (count === 1 ? span / 2 : (index * span) / (count - 1));
  const scale = Number.isFinite(inputs.maxKw) && inputs.maxKw > 0 ? inputs.maxKw : 1;
  const yKw = (value: number): number =>
    PLOT.bottom - (Math.max(0, finite(value)) / scale) * (PLOT.bottom - PLOT.top);
  const yPct = (value: number): number =>
    PLOT.bottom - (Math.max(0, Math.min(100, finite(value))) / 100) * (PLOT.bottom - PLOT.top);

  // Horizontal grid: two energy steps and the reserve lines the SOC axis needs.
  for (const fraction of [0, 0.5, 1]) {
    const value = inputs.maxKw * fraction;
    grid.append(
      svgEl("line", { x1: PLOT.left, y1: yKw(value), x2: PLOT.right, y2: yKw(value) }),
    );
  }

  // Midnight separators, labelled with the day that starts there.
  const separators: { index: number; label: string }[] = [];
  inputs.rows.forEach((row, index) => {
    if (hour(row.end) === 0) separators.push({ index, label: shortDay(row.end) });
  });
  for (const separator of separators) {
    grid.append(
      svgEl("line", {
        x1: x(separator.index),
        y1: PLOT.top,
        x2: x(separator.index),
        y2: PLOT.bottom,
        class: "chart__grid--day",
      }),
    );
  }

  // Axes: kW on the left, battery state on the right.
  axis.append(
    svgEl("line", { x1: PLOT.left, y1: PLOT.top, x2: PLOT.left, y2: PLOT.bottom }),
    svgEl("line", { x1: PLOT.left, y1: PLOT.bottom, x2: PLOT.right, y2: PLOT.bottom }),
    svgEl("line", { x1: PLOT.right, y1: PLOT.top, x2: PLOT.right, y2: PLOT.bottom }),
  );
  const label = (xPos: number, yPos: number, value: string, anchor: "start" | "end" = "start"): void => {
    const node = svgEl("text", { x: xPos, y: yPos, "text-anchor": anchor });
    node.textContent = value;
    axis.append(node);
  };
  label(PLOT.left - 6, yKw(inputs.maxKw) + 3, `${inputs.maxKw} kW`, "end");
  const midKw = inputs.maxKw / 2;
  label(PLOT.left - 6, yKw(midKw) + 3, `${Number.isInteger(midKw) ? midKw : midKw.toFixed(2)}`, "end");
  label(PLOT.left - 6, PLOT.bottom + 3, "0", "end");
  label(PLOT.right + 6, yPct(100) + 3, "100%");
  label(PLOT.right + 6, yPct(50) + 3, "50%");
  label(PLOT.right + 6, PLOT.bottom + 3, "0%");

  for (const separator of separators) {
    label(x(separator.index) + 3, PLOT.bottom + 14, separator.label);
  }
  const firstRow = inputs.rows[0];
  if (firstRow !== undefined) {
    // Its own row under the day labels: a run that starts mid-evening puts this
    // label close to the first midnight, and one row for both ran them together.
    // Its own row, 17 units below the day labels: at 12 units the two rows' ink boxes
    // overlap when the first midnight falls near the left edge (a run starting at
    // 23:00 or 00:00), which is a collision a reader sees as smudged text.
    label(PLOT.left, PLOT.bottom + 31, `from ${clock(firstRow.end)}`);
  }

  // Modelled energy: the area first, then the two lines.
  const areaPoints = inputs.rows.map((row, index) => `${x(index)},${yKw(row.nominal_kwh)}`);
  if (areaPoints.length > 0) {
    series.append(
      svgEl("path", {
        class: "chart__nominal-area",
        d: `M ${x(0)},${PLOT.bottom} L ${areaPoints.join(" L ")} L ${x(inputs.rows.length - 1)},${PLOT.bottom} Z`,
      }),
    );
  }
  series.append(
    svgEl("path", {
      class: "chart__nominal-line",
      d: inputs.rows.map((row, index) => `${index === 0 ? "M" : "L"} ${x(index)},${yKw(row.nominal_kwh)}`).join(" "),
    }),
    svgEl("path", {
      class: "chart__low-line",
      d: inputs.rows.map((row, index) => `${index === 0 ? "M" : "L"} ${x(index)},${yKw(row.low_kwh)}`).join(" "),
    }),
  );

  // Battery state: a gap where the row has no SOC, never a straight line across it.
  let socPath = "";
  let drawing = false;
  inputs.rows.forEach((row, index) => {
    const value = row.soc_pct;
    if (value === null) {
      drawing = false;
      return;
    }
    socPath += `${drawing ? "L" : "M"} ${x(index)},${yPct(value)} `;
    drawing = true;
  });
  if (socPath !== "") series.append(svgEl("path", { class: "chart__soc-line", d: socPath.trim() }));

  if (inputs.targetPct !== null) {
    series.append(
      svgEl("line", {
        class: "chart__target-line",
        x1: PLOT.left,
        y1: yPct(inputs.targetPct),
        x2: PLOT.right,
        y2: yPct(inputs.targetPct),
      }),
    );
    const targetLabel = svgEl("text", {
      x: PLOT.right - 4,
      y: yPct(inputs.targetPct) - 4,
      class: "chart__target-text",
      "text-anchor": "end",
    });
    targetLabel.textContent = `target ${inputs.targetPct}%`;
    series.append(targetLabel);
  }

  const lastRow = inputs.rows[inputs.rows.length - 1];
  const socEnd = typeof lastRow?.soc_pct === "number" && Number.isFinite(lastRow.soc_pct)
    ? lastRow.soc_pct
    : null;
  desc.textContent = `72 hourly intervals from ${dayClock(inputs.rows[0]?.end ?? "")} to ${
    lastRow === undefined ? "" : dayClock(lastRow.end)
  }. Modelled energy peaks at ${peak.toFixed(2)} kWh in an hour. The stress path is 0.75 of the irradiance. Battery state ${
    socEnd === null ? "is not carried in this run" : `ends at ${socEnd.toFixed(0)}%`
  }.`;
}

// --------------------------------------------------------------------------- //
// Blocks
// --------------------------------------------------------------------------- //

function backupSentences(backup: BackupBlock | null): Record<string, string> {
  if (backup === null) {
    return {
      window: "Not planned in this run",
      target: "No battery model in this run",
      grid: "Not estimated",
      cost: "Not estimated",
      unmet: "Not estimated",
      reserve: "Not estimated",
    };
  }
  // A target the wire did not carry is a stated gap, never "undefined%": the same
  // guard the ledger's cells take, at the one place a bare number is interpolated.
  const targetPct = backup.target_pct;
  const target =
    typeof targetPct !== "number" || !Number.isFinite(targetPct)
      ? backup.reachable
        ? "No target needed"
        : "Not reachable on a full battery"
      : targetPct === 0
        ? "No pre-charge needed tonight"
        : `${targetPct}%`;
  const grid =
    backup.grid_kwh === null
      ? "Not estimated"
      : backup.grid_kwh === 0
        ? "None"
        : kwh(backup.grid_kwh);
  const cost =
    backup.grid_inr === null
      ? "Not estimated"
      : backup.grid_kwh === 0
        ? "Nothing to buy"
        : rupees(backup.grid_inr);
  const unmet = backup.unmet_low_kwh === 0 ? "None" : kwh(backup.unmet_low_kwh);
  return {
    window: `${dayClock(backup.from)} to ${dayClock(backup.until)}`,
    target,
    grid,
    cost,
    unmet,
    reserve:
      backup.reserve_cross_at === null
        ? "Not crossed on the stress path"
        : dayClock(backup.reserve_cross_at),
  };
}

function washSentences(wash: WashBlock | null): Record<string, string> | null {
  if (wash === null) return null;
  return {
    at: dayClock(wash.wash_at),
    rain:
      wash.effective_rain_at === null
        ? "No qualifying rain in the 72-hour window"
        : dayClock(wash.effective_rain_at),
    gain: kwh(wash.gain_kwh),
    valued:
      wash.valued_kwh === null
        ? "Not valued: no load to displace"
        : kwh(wash.valued_kwh),
    net: wash.net_inr === null ? "Not valued" : rupees(wash.net_inr),
    breakEven: wash.break_even_inr === null ? "Not valued" : rupees(wash.break_even_inr),
  };
}

function shiftSentences(shift: ShiftBlock | null): Record<string, string> | null {
  if (shift === null) return null;
  const saving =
    shift.grid_savings_inr !== null
      ? rupees(shift.grid_savings_inr)
      : shift.upper_bound_inr !== null
        ? `up to ${rupees(shift.upper_bound_inr)} (upper bound)`
        : "No saving estimate";
  return {
    window: `${clock(shift.start)} to ${clock(shift.end)}, ${shortDay(shift.start)}`,
    direct: kwh(shift.direct_kwh),
    saving,
  };
}

function latestEligible(days: HistoryDay[]): HistoryDay | null {
  for (let index = days.length - 1; index >= 0; index -= 1) {
    const row = days[index];
    if (row === undefined) continue;
    if (row.residual_fraction !== null) return row;
  }
  return days[days.length - 1] ?? null;
}

/**
 * The one row of machine facts the page still prints: the run, the model that wrote
 * it, and the clock it ran on. It lives inside the collapsed audit panel only.
 */
function auditLine(result: RunResult | null): string {
  if (result === null) return "not loaded";
  return `${result.run_id} · ${result.model_rev || "model revision not reported"} · ${
    dayClock(result.as_of)
  }`;
}

/** How a wire source value reads to a person holding the printed sheet. */
const WEATHER_WORD: Record<WeatherSource, string> = {
  live: "live from the provider",
  archive: "from the archive",
  replay: "replay",
};

const TELEMETRY_WORD: Record<TelemetrySource, string> = {
  observed: "from your meter",
  simulated: "simulated",
  none: "none recorded",
};

/**
 * The sheet's first footer line, in plain words: when the numbers were recorded, what
 * they are, and, when that was not today, the date the sheet was printed. A printed
 * sheet leaves the house, so it has to say which day it is talking about without the
 * reader holding the browser open beside it.
 */
function provenanceLine(result: RunResult | null): string {
  if (result === null) return "Run details appear here.";
  const onToday = isoDay(result.as_of) === todayIst();
  const when = onToday ? `Today, ${dayClock(result.as_of)}` : `Recorded ${dayClock(result.as_of)}`;
  const today = onToday ? "" : ` Today is ${day(new Date().toISOString())}.`;
  // The same fallback the header badge uses: a source the contract does not list, or
  // a missing block, is "unknown" here rather than a throw on the printed sheet.
  const weather = WEATHER_WORD[result.source?.weather as WeatherSource] ?? "unknown";
  const telemetry = TELEMETRY_WORD[result.source?.telemetry as TelemetrySource] ?? "unknown";
  return `${when}. Weather ${weather}, readings ${telemetry}.${today}`;
}

// --------------------------------------------------------------------------- //
// Mount
// --------------------------------------------------------------------------- //

export function mountActions(handlers: ActionHandlers): ActionsView {
  const headlineCode = byId<HTMLSpanElement>("headline-code");
  const headlineSeverity = byId<HTMLSpanElement>("headline-severity");
  const headlineEn = byId<HTMLParagraphElement>("headline-brief-en");
  const headlineHi = byId<HTMLParagraphElement>("headline-brief-hi");
  const auditMeta = byId<HTMLElement>("audit-meta");
  const warningList = byId<HTMLDivElement>("warning-list");

  const backupEmpty = byId<HTMLParagraphElement>("backup-empty");
  const backupFields: Record<string, HTMLElement> = {
    window: byId<HTMLElement>("backup-window"),
    target: byId<HTMLElement>("backup-target"),
    grid: byId<HTMLElement>("backup-grid"),
    cost: byId<HTMLElement>("backup-cost"),
    unmet: byId<HTMLElement>("backup-unmet"),
    reserve: byId<HTMLElement>("backup-reserve"),
  };
  const chartCaption = byId<HTMLElement>("chart-caption");

  const washFields: Record<string, HTMLElement> = {
    at: byId<HTMLElement>("wash-at"),
    rain: byId<HTMLElement>("wash-rain"),
    gain: byId<HTMLElement>("wash-gain"),
    valued: byId<HTMLElement>("wash-valued"),
    net: byId<HTMLElement>("wash-net"),
    breakEven: byId<HTMLElement>("wash-break-even"),
  };
  const washEmpty = byId<HTMLParagraphElement>("wash-empty");
  const shiftFields: Record<string, HTMLElement> = {
    window: byId<HTMLElement>("shift-window"),
    direct: byId<HTMLElement>("shift-direct"),
    saving: byId<HTMLElement>("shift-saving"),
  };
  const shiftEmpty = byId<HTMLParagraphElement>("shift-empty");
  const shiftNote = byId<HTMLParagraphElement>("shift-note");

  const briefEn = byId<HTMLParagraphElement>("brief-en");
  const briefHi = byId<HTMLParagraphElement>("brief-hi");
  const evidenceRows = byId<HTMLTableSectionElement>("evidence-rows");
  const evidenceStatus = byId<HTMLParagraphElement>("evidence-status");
  const saveButton = byId<HTMLButtonElement>("save-receipt");
  const copyButton = byId<HTMLButtonElement>("copy-brief");
  const printButton = byId<HTMLButtonElement>("print-sheet-button");

  const installerSheet = byId<HTMLElement>("installer-sheet");
  const printRoot = byId<HTMLDivElement>("print-sheet");
  const sheetHeadlineEn = byId<HTMLParagraphElement>("sheet-headline-en");
  const sheetHeadlineHi = byId<HTMLParagraphElement>("sheet-headline-hi");
  const sheetCost = byId<HTMLParagraphElement>("sheet-cost");
  const sheetTarget = byId<HTMLParagraphElement>("sheet-target");
  const sheetWindow = byId<HTMLParagraphElement>("sheet-window");
  const sheetGap = byId<HTMLParagraphElement>("sheet-gap");
  const sheetAction = byId<HTMLParagraphElement>("sheet-action");
  const sheetProvenance = byId<HTMLParagraphElement>("sheet-provenance");

  /** The result on screen, so the print action can name the file it produces. */
  let currentResult: RunResult | null = null;

  copyButton.addEventListener("click", () => {
    handlers.onCopyBrief();
  });
  saveButton.addEventListener("click", () => {
    handlers.onSaveReceipt();
  });
  printButton.addEventListener("click", () => {
    // A printed sheet takes its filename from the document title, so the title is
    // the run for as long as the print dialog is open and then put back.
    const previousTitle = document.title;
    document.title = sheetFileName(currentResult);
    const restore = (): void => {
      document.title = previousTitle;
      window.removeEventListener("afterprint", restore);
    };
    window.addEventListener("afterprint", restore);
    window.setTimeout(restore, 60000);
    handlers.onPrint();
  });

  const setStatus = (message: string, tone: StatusTone): void => {
    text(evidenceStatus, message);
    evidenceStatus.dataset["tone"] = tone;
  };

  const setSaveAvailable = (available: boolean, reason: string): void => {
    saveButton.disabled = !available;
    saveButton.title = reason;
    text(saveButton, available ? "Save receipt" : `Save receipt (${reason})`);
  };

  /** Warnings as chips: the code for a technician, the sentence for everyone else. */
  const warningChips = (container: HTMLElement, warnings: WarningCode[]): void => {
    container.replaceChildren();
    if (warnings.length === 0) {
      const none = document.createElement("span");
      none.className = "fineprint";
      none.textContent = "None attached to this run.";
      container.append(none);
      return;
    }
    for (const warning of warnings) {
      const chip = document.createElement("span");
      chip.className = "warning";
      const codeNode = document.createElement("span");
      codeNode.className = "warning__code";
      codeNode.textContent = warning;
      const sentence = document.createElement("span");
      sentence.textContent = WARNING_TEXT[warning];
      chip.append(codeNode, sentence);
      container.append(chip);
    }
  };

  const renderHeadline = (result: RunResult | null): void => {
    if (result === null) {
      text(headlineCode, "No run loaded");
      headlineSeverity.className = "badge badge--idle";
      text(headlineSeverity, "Not evaluated");
      text(headlineEn, "Run a preset to see tonight's action.");
      text(headlineHi, "आज रात का सुझाव देखने के लिए कोई प्रीसेट चलाएँ।");
      text(auditMeta, auditLine(null));
      warningList.replaceChildren();
      return;
    }
    const label = ACTION_LABEL[result.action.code];
    text(headlineCode, label);
    headlineSeverity.className = `badge badge--${result.action.severity}`;
    text(headlineSeverity, result.action.severity);
    text(headlineEn, result.brief.en);
    text(headlineHi, result.brief.hi);
    text(auditMeta, auditLine(result));
    warningChips(warningList, result.warnings);
  };

  const renderTonight = (result: RunResult | null): void => {
    const sentences = backupSentences(result?.backup ?? null);
    for (const [key, node] of Object.entries(backupFields)) {
      text(node, sentences[key] ?? "Not estimated");
    }
    const hasBackup = result !== null && result.backup !== null;
    backupEmpty.hidden = hasBackup;
    if (!hasBackup) {
      text(
        backupEmpty,
        result === null
          ? "No run loaded."
          : "This run carried no battery model, so there is no pre-charge target to give. A preset run includes one.",
      );
    }
    text(
      chartCaption,
      result === null || result.forecast === null
        ? "72-hour projection: modelled AC energy per hour with the 0.75 irradiance stress path, and the battery state it implies."
        : "72-hour projection: modelled AC energy per hour with the 0.75 irradiance stress path, and the battery state it implies. The stress path is not a confidence interval.",
    );
    renderChart(result);
  };

  const renderWashShift = (result: RunResult | null): void => {
    const wash = washSentences(result?.wash ?? null);
    if (wash === null) {
      for (const node of Object.values(washFields)) text(node, "n/a");
      washEmpty.hidden = false;
      text(
        washEmpty,
        result === null
          ? "No run loaded."
          : "This run had no wash model, so there is no wash value to show.",
      );
    } else {
      for (const [key, node] of Object.entries(washFields)) text(node, wash[key] ?? "n/a");
      washEmpty.hidden = true;
    }

    const shift = shiftSentences(result?.shift ?? null);
    if (shift === null) {
      for (const node of Object.values(shiftFields)) text(node, "n/a");
      shiftEmpty.hidden = false;
      text(
        shiftEmpty,
        result === null
          ? "No run loaded."
          : "This run carried no deferrable appliance, so there is no window to shift.",
      );
    } else {
      for (const [key, node] of Object.entries(shiftFields)) text(node, shift[key] ?? "n/a");
      shiftEmpty.hidden = true;
    }
    shiftNote.hidden = result?.shift === null || result?.shift === undefined;
  };

  const renderSheet = (result: RunResult | null): void => {
    if (result === null) {
      text(sheetHeadlineEn, "Run a preset to fill this sheet.");
      text(sheetHeadlineHi, "यह पर्ची भरने के लिए कोई प्रीसेट चलाएँ।");
      text(sheetCost, "n/a");
      text(sheetTarget, "n/a");
      text(sheetWindow, "n/a");
      text(sheetGap, "n/a");
      text(sheetAction, "n/a");
      text(sheetProvenance, provenanceLine(null));
      printRoot.replaceChildren();
      return;
    }
    const sentences = backupSentences(result.backup);
    const latest = latestEligible(result.history_days);
    text(sheetHeadlineEn, result.brief.en);
    text(sheetHeadlineHi, result.brief.hi);
    text(sheetCost, sentences["cost"] ?? "Not estimated");
    text(sheetTarget, sentences["target"] ?? "Not estimated");
    text(
      sheetWindow,
      result.backup === null
        ? "Not planned in this run"
        : `${clock(result.backup.from).replace(" IST", "")} to ${clock(result.backup.until)}`,
    );
    text(
      sheetGap,
      latest === null || latest.residual_fraction === null
        ? "Not eligible"
        : `${kwh(latest.residual_kwh)} (${shortDay(latest.date)})`,
    );
    text(sheetAction, ACTION_LABEL[result.action.code]);
    text(sheetProvenance, provenanceLine(result));

    // The print root is a clone of the rendered sheet, with ids stripped so the page
    // never carries two elements with the same id.
    const clone = installerSheet.cloneNode(true) as HTMLElement;
    clone.removeAttribute("id");
    for (const node of Array.from(clone.querySelectorAll<HTMLElement>("[id]"))) {
      node.removeAttribute("id");
    }
    printRoot.replaceChildren(clone);
  };

  return {
    render(result, _provenance): void {
      currentResult = result;
      renderHeadline(result);
      renderTonight(result);
      renderWashShift(result);
      renderSheet(result);
      if (result === null) {
        text(briefEn, "No brief yet.");
        text(briefHi, "अभी कोई सारांश नहीं है।");
        copyButton.disabled = true;
        printButton.disabled = true;
      } else {
        text(briefEn, result.brief.en);
        text(briefHi, result.brief.hi);
        copyButton.disabled = false;
        printButton.disabled = false;
      }
    },
    renderEvidence(items: EvidenceItem[]): void {
      evidenceRows.replaceChildren();
      if (items.length === 0) {
        const row = document.createElement("tr");
        const cell = document.createElement("td");
        cell.colSpan = 4;
        cell.className = "empty";
        cell.textContent = "No receipts saved in this browser session.";
        row.append(cell);
        evidenceRows.append(row);
        return;
      }
      for (const item of items) {
        const row = document.createElement("tr");
        const recorded = document.createElement("td");
        recorded.textContent = dayClock(item.recorded_at);
        const action = document.createElement("td");
        action.textContent = ACTION_LABEL[item.action_code];
        const actionCode = document.createElement("span");
        actionCode.className = "mono";
        actionCode.textContent = ` ${item.action_code}`;
        action.append(actionCode);
        const run = document.createElement("td");
        run.className = "mono";
        run.textContent = item.run_id;
        const source = document.createElement("td");
        source.textContent = `${item.weather} / ${item.telemetry}`;
        row.append(recorded, action, run, source);
        evidenceRows.append(row);
      }
    },
    setStatus,
    setSaveAvailable,
  };
}

