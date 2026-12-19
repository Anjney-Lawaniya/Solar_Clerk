// Solar_Clerk/web/src/view_input_why.ts
// npm run check            (tsc --noEmit)
/**
 * The input and attribution view: Start (presets, tariff, ratings, CSV, the
 * screenshot slot) and Why (the waterfall, the daily ledger, the reference empty
 * state).
 *
 * This module owns DOM and words only. It parses a CSV far enough to give instant
 * feedback and it re-encodes a screenshot in the browser, but every number it shows
 * comes from a wire field of the frozen v1 result, and every submission goes back
 * through `onEvent` to `main.ts`, which owns the API calls.
 *
 * Why the CSV parser lives here: the feedback appears under the textarea the moment
 * a row changes, and the backend revalidates the same rows anyway. The parser is a
 * convenience, never the authority.
 */

import { PRESET_IDS } from "./contracts";
import type {
  HistoryDay,
  PresetId,
  ReadingRow,
  RefusalReason,
  RunResult,
  TelemetrySource,
  WeatherSource,
} from "./contracts";

/** The 31-row ceiling the contract applies to a CSV run. */
const CSV_MAX_ROWS = 31;
/** The same plain decimal the contract accepts: digits, then at most three places. */
const PLAIN_DECIMAL = /^\d+(\.\d{1,3})?$/;
/** The decoded image ceiling for POST /v1/imports. */
const IMPORT_MAX_BYTES = 1024 * 1024;
/** Longest canvas edge kept when re-encoding: enough for a table, small enough to send. */
const IMPORT_MAX_EDGE_PX = 1600;

/**
 * The recorded extraction shipped with the build: one table read on a local run with
 * Strands and qwen3-vl, kept as a fixture beside the page. The CSV is the seven rows
 * that run produced and the PNG is the table it read. Both are fetched relative to the
 * page, so the same build works from a project path and from the domain root.
 */
const RECORDED_CSV_PATH = "lab/sample.csv";
const RECORDED_IMAGE_PATH = "lab/image-table-ok.png";

/**
 * The one line that says a readings-only run was completed with declared demo values.
 * It lives inside the collapsed Data info panel: the page has to be full, and a reader
 * still has to be able to tell which numbers were declared and which came from the
 * rows they uploaded. It never reaches the printed sheet.
 */
const DECLARED_DEMO_LINE =
  "Battery, load and soiling are demo values, not yours: 7 kWh at 90%, a house with an " +
  "evening peak, and dust counted from a clean two days before the first row. Your rows " +
  "supply the generation.";

/** Which backend this page is talking to, for the one refusal that depends on it. */
export type Deployment = "cloud" | "local";

export interface SiteRatings {
  dc_kwp: number;
  ac_kw: number;
}

/** Everything the view can ask the app to do. */
export type InputEvent =
  | { kind: "preset"; preset: PresetId }
  | { kind: "tariff" }
  | { kind: "csv"; rows: ReadingRow[]; label: string }
  | { kind: "import-submit"; mime: "image/jpeg"; dataB64: string; byteSize: number }
  | { kind: "import-reviewed"; importId: string; rows: ReadingRow[] }
  /** The recorded rows, confirmed: they run as an ordinary CSV run, with no import id. */
  | { kind: "recorded-confirm"; rows: ReadingRow[] }
  | { kind: "import-reset" };

export type ImportUi =
  | { kind: "idle" }
  | { kind: "pending"; note: string }
  | { kind: "review"; importId: string; rows: ReadingRow[] }
  /** The shipped fixture on the review grid: a recording, never the visitor's upload. */
  | { kind: "recorded"; rows: ReadingRow[] }
  | { kind: "refused"; reason: RefusalReason; deployment: Deployment }
  | { kind: "error"; message: string };

export type StatusTone = "idle" | "ok" | "warn" | "error";

export interface InputWhyView {
  ratings(): SiteRatings;
  tariff(): number | null;
  setBusy(busy: boolean): void;
  setStatus(text: string, tone: StatusTone): void;
  setImport(state: ImportUi): void;
  /** Another source took over (a preset or a reviewed screenshot): say so, keep the rows. */
  noteSourceInUse(label: string): void;
  /**
   * Provenance badge, run caption and the preset chip that is in force.
   * `declaredDemo` is true when the run is the readings-only path, which this build
   * completes with declared demo values; the line that says so lives in Data info.
   */
  renderProvenance(
    result: RunResult | null,
    provenance: "api" | "static" | null,
    preset: PresetId | null,
    declaredDemo: boolean,
  ): void;
  renderWhy(result: RunResult | null): void;
}

export interface CsvParse {
  rows: ReadingRow[];
  mode: "interval" | "cumulative";
  /** One line describing what was understood, for the feedback line. */
  summary: string;
  /** Empty when the rows are usable. */
  problems: string[];
}

// --------------------------------------------------------------------------- //
// Small formatting helpers (kept local so the two view modules stay independent)
// --------------------------------------------------------------------------- //

/** How each wire value reads in the header strip, and which badge tone it takes. */
const WEATHER_BADGE: Record<WeatherSource, { label: string; word: string; tone: string }> = {
  live: { label: "Live", word: "live", tone: "badge--live" },
  archive: { label: "Archive", word: "archive", tone: "badge--replay" },
  replay: { label: "Replay", word: "replay", tone: "badge--replay" },
};

const TELEMETRY_BADGE: Record<TelemetrySource, { label: string; word: string; tone: string }> = {
  observed: { label: "Observed", word: "measured", tone: "badge--live" },
  simulated: { label: "Simulated", word: "simulated", tone: "badge--simulated" },
  none: { label: "No readings", word: "none", tone: "badge--idle" },
};

/**
 * A source the contract does not list, or a missing source block, is named Unknown
 * rather than thrown over: the badge is the only place the page says where a run came
 * from, and a run with an unreadable source is still a run a reader can look at.
 */
const UNKNOWN_SOURCE = { label: "Unknown", word: "unknown", tone: "badge--idle" } as const;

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

function isIsoDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00+05:30`);
  if (Number.isNaN(parsed.getTime())) return false;
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: IST,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(parsed) === value;
}

function todayIst(): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: IST,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

// --------------------------------------------------------------------------- //
// CSV: quick feedback only, the backend still revalidates every row
// --------------------------------------------------------------------------- //

function splitCsvLine(line: string): string[] {
  return line.split(",").map((cell) => cell.trim().replace(/^"|"$/g, ""));
}

/** Parse a two-column daily table into interval AC energy rows. */
export function parseCsvText(source: string): CsvParse {
  const lines = source
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line !== "");
  const empty: CsvParse = { rows: [], mode: "interval", summary: "No rows read.", problems: [] };
  if (lines.length === 0) return { ...empty, problems: ["Nothing to read yet."] };

  const header = splitCsvLine(lines[0] ?? "").map((cell) => cell.toLowerCase().replace(/\s+/g, "_"));
  const dateAt = header.indexOf("date");
  const energyAt = header.indexOf("energy_kwh");
  const cumulativeAt = header.indexOf("cumulative_kwh");
  const valueAt = energyAt >= 0 ? energyAt : cumulativeAt;
  const mode: "interval" | "cumulative" = energyAt >= 0 ? "interval" : "cumulative";
  if (dateAt < 0 || valueAt < 0) {
    return {
      ...empty,
      problems: [
        "The first row must name a date column and either energy_kwh or cumulative_kwh.",
      ],
    };
  }

  const problems: string[] = [];
  const dated: { date: string; value: number }[] = [];
  for (const [index, line] of lines.slice(1).entries()) {
    const cells = splitCsvLine(line);
    const rowNumber = index + 2;
    const rawDate = cells[dateAt] ?? "";
    const rawValue = cells[valueAt] ?? "";
    if (!isIsoDate(rawDate)) {
      problems.push(`Row ${rowNumber}: "${rawDate}" is not a date written as YYYY-MM-DD.`);
      break;
    }
    if (cells.length > 2) {
      // Two spare digits after the date are a decimal comma, not a third column.
      const spare = cells.slice(2).join(",");
      if (/^\d+$/.test(rawValue) && /^\d+$/.test(spare)) {
        problems.push(
          `Row ${rowNumber}: "${rawValue},${spare}" reads as a decimal comma. Write ${rawValue}.${spare}, not ${rawValue},${spare}.`,
        );
      } else {
        problems.push(
          `Row ${rowNumber} has ${cells.length} columns. A row is one date and one value, separated by a comma.`,
        );
      }
      break;
    }
    if (!PLAIN_DECIMAL.test(rawValue)) {
      problems.push(
        rawValue.startsWith("-")
          ? `The reading for ${rawDate} is negative, and generation cannot be.`
          : `The reading for ${rawDate} is not a plain decimal number, like 11.6.`,
      );
      break;
    }
    const value = Number(rawValue);
    if (rawDate > todayIst()) {
      problems.push(`${rawDate} is in the future, and a reading cannot be.`);
      break;
    }
    dated.push({ date: rawDate, value });
  }

  if (problems.length === 0 && dated.length === 0) problems.push("The table has a header but no rows.");
  if (dated.length > CSV_MAX_ROWS) {
    problems.push(`That is ${dated.length} rows. A CSV run takes at most ${CSV_MAX_ROWS} days.`);
  }
  for (let index = 1; index < dated.length; index += 1) {
    const previous = dated[index - 1];
    const current = dated[index];
    if (previous === undefined || current === undefined) continue;
    if (current.date <= previous.date) {
      problems.push("The dates must strictly increase, one row per local day.");
      break;
    }
  }

  let rows: ReadingRow[] = dated.map((row) => ({ date: row.date, energy_kwh: row.value }));
  if (mode === "cumulative" && problems.length === 0) {
    const intervals: ReadingRow[] = [];
    for (let index = 1; index < dated.length; index += 1) {
      const previous = dated[index - 1];
      const current = dated[index];
      if (previous === undefined || current === undefined) continue;
      const difference = current.value - previous.value;
      if (difference < 0) {
        problems.push(`The cumulative reading falls at ${current.date}, which a meter cannot do.`);
        break;
      }
      intervals.push({ date: current.date, energy_kwh: Number(difference.toFixed(3)) });
    }
    rows = intervals;
    if (problems.length === 0 && rows.length === 0) {
      problems.push("A cumulative table needs at least two rows to give one interval.");
    }
  }

  const first = rows[0];
  const last = rows[rows.length - 1];
  const summary =
    first === undefined || last === undefined
      ? "No usable rows."
      : `${rows.length} ${rows.length === 1 ? "day" : "days"}, ${day(first.date)} to ${day(last.date)}, ${
          mode === "cumulative" ? "cumulative readings turned into daily intervals" : "daily interval energy"
        }.`;

  return { rows: problems.length === 0 ? rows : [], mode, summary, problems };
}

// --------------------------------------------------------------------------- //
// Screenshot re-encode: strip metadata, bound the bytes, keep the table legible
// --------------------------------------------------------------------------- //

interface Encoded {
  dataB64: string;
  byteSize: number;
  previewUrl: string;
}

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("The image could not be decoded."));
    image.src = url;
  });
}

function canvasToBlob(canvas: HTMLCanvasElement, quality: number): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => {
        if (blob === null) reject(new Error("This browser could not re-encode the image."));
        else resolve(blob);
      },
      "image/jpeg",
      quality,
    );
  });
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const comma = result.indexOf(",");
      if (comma < 0) reject(new Error("The image could not be read."));
      else resolve(result.slice(comma + 1));
    };
    reader.onerror = () => reject(new Error("The image could not be read."));
    reader.readAsDataURL(blob);
  });
}

/**
 * Draw the screenshot onto a canvas and export JPEG, which drops the EXIF block a
 * phone camera writes. Quality steps down until the decoded image fits 1 MiB, so the
 * request never has to be refused for size after the user has consented.
 */
async function reencodeImage(file: File): Promise<Encoded> {
  const objectUrl = URL.createObjectURL(file);
  try {
    const image = await loadImage(objectUrl);
    const longest = Math.max(image.naturalWidth, image.naturalHeight);
    const scale = longest > IMPORT_MAX_EDGE_PX ? IMPORT_MAX_EDGE_PX / longest : 1;
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    const context = canvas.getContext("2d");
    if (context === null) throw new Error("This browser cannot re-encode the image.");
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);

    let best: Blob | null = null;
    for (const quality of [0.85, 0.7, 0.55, 0.42, 0.3]) {
      const blob = await canvasToBlob(canvas, quality);
      best = blob;
      if (blob.size <= IMPORT_MAX_BYTES) break;
    }
    if (best === null) throw new Error("This browser could not re-encode the image.");
    const dataB64 = await blobToBase64(best);
    return { dataB64, byteSize: best.size, previewUrl: canvas.toDataURL("image/jpeg", 0.6) };
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

// --------------------------------------------------------------------------- //
// Refusal wording: one plain sentence per contract reason code
// --------------------------------------------------------------------------- //

/** Every refusal except the one that depends on where the page is running. */
type PlainRefusal = Exclude<RefusalReason, "AI_UNAVAILABLE">;

const REFUSAL_TEXT: Record<PlainRefusal, string> = {
  NOT_TABLE: "That image is not a table of daily readings.",
  INVALID_SCHEMA:
    "The table was not in the shape this reader accepts, or the image was too large or not a real PNG or JPEG.",
  UNIT_OR_METER:
    "The unit or the meter is not right. The table has to be daily AC generation in kWh, not kW, Wh, export or a bill.",
  DATE_OR_ORDER: "The dates are not in order, not real dates, or one of them is in the future.",
  COUNTER_RESET: "A cumulative reading goes backwards, which a meter cannot do.",
  PHYSICAL_BOUND: "A reading is outside what this array could physically produce in a day.",
  MANUAL_CHECK: "A value could not be read with confidence, so a person has to check it.",
  LIMIT: "The daily limit for reading screenshots has been reached on this deployment.",
  TIMEOUT: "Extraction took too long and was stopped.",
};

const REFUSAL_HELP: Record<PlainRefusal, string> = {
  NOT_TABLE: "Photograph or crop the printed table so only the rows and header are in frame.",
  INVALID_SCHEMA: "Crop to the table itself, or save it again as a plain PNG or JPEG.",
  UNIT_OR_METER: "Use the AC generation column of the inverter app or the meter, in kWh per day.",
  DATE_OR_ORDER: "Check the dates read left to right, oldest first, one row per day.",
  COUNTER_RESET: "Use the daily generation column instead of the lifetime counter.",
  PHYSICAL_BOUND: "Check the reading against the inverter display for that day.",
  MANUAL_CHECK: "Type the two or three uncertain rows as CSV and run them that way.",
  LIMIT:
    "The image was discarded and nothing was read from it. Type the rows as CSV, or " +
    "try the screenshot again after midnight India time.",
  TIMEOUT: "Try again with a smaller crop, or type the rows as CSV.",
};

/**
 * AI_UNAVAILABLE says what is actually wrong at that moment, so the reader knows the
 * file was thrown away and that what follows is a recording. The public build runs on
 * the AWS Free Plan, which refuses every Bedrock call; a backend on this machine may
 * simply have no model started, and saying so there would be the same kind of lie in
 * the other direction.
 */
const AI_UNAVAILABLE_TEXT: Record<Deployment, { reason: string; help: string }> = {
  cloud: {
    reason:
      "This public deployment runs without a model. The AWS Free Plan refuses every " +
      "Bedrock call, so no screenshot can be read here.",
    help:
      "The image you chose was discarded and nothing was read from it. The extraction " +
      "below is a recorded one from a local run.",
  },
  local: {
    reason: "This backend has no model attached, so the screenshot could not be read.",
    help:
      "The image you chose was discarded and nothing was read from it. Open the " +
      "recorded extraction below, or type the rows as CSV.",
  },
};

/** The one line above the review grid when the rows are a recording, not an upload. */
const RECORDED_LINE =
  "Recorded extraction from a local run with Strands and qwen3-vl, not from the file " +
  "you uploaded.";

const RECORDED_NOTE =
  "Left is the recorded screenshot from that run. Right is what was read out of it " +
  "there. Confirming runs these rows as a CSV run against the live API.";

const LIVE_NOTE =
  "Left is the screenshot you sent. Right is what was read out of it. If a date or a " +
  "number is wrong, go back to the CSV and type the rows.";

// --------------------------------------------------------------------------- //
// Mount
// --------------------------------------------------------------------------- //

export interface MountOptions {
  onEvent: (event: InputEvent) => void;
}

export function mountInputWhy(options: MountOptions): InputWhyView {
  const presetButtons = Array.from(
    document.querySelectorAll<HTMLButtonElement>("button[data-preset]"),
  );
  const tariffInput = byId<HTMLInputElement>("tariff");
  const dcInput = byId<HTMLInputElement>("ratings-dc");
  const acInput = byId<HTMLInputElement>("ratings-ac");
  const csvFile = byId<HTMLInputElement>("csv-file");
  const csvPaste = byId<HTMLTextAreaElement>("csv-paste");
  const csvFeedback = byId<HTMLParagraphElement>("csv-feedback");
  const runStatus = byId<HTMLParagraphElement>("run-status");

  const importSlot = byId<HTMLDivElement>("import-slot");
  const importBody = byId<HTMLDivElement>("import-body");
  const importColumns = byId<HTMLDivElement>("import-columns");
  const importFile = byId<HTMLInputElement>("import-file");
  const importConsent = byId<HTMLInputElement>("import-consent");
  const importPreview = byId<HTMLImageElement>("import-preview");
  const importPreviewCaption = byId<HTMLParagraphElement>("import-preview-caption");
  const importNote = byId<HTMLParagraphElement>("import-note");
  const importUpload = byId<HTMLButtonElement>("import-upload");
  const importClear = byId<HTMLButtonElement>("import-clear");
  const importStatus = byId<HTMLParagraphElement>("import-status");
  const importReview = byId<HTMLDivElement>("import-review");
  const importReviewProvenance = byId<HTMLParagraphElement>("import-review-provenance");
  const importReviewTitle = byId<HTMLHeadingElement>("import-review-title");
  const importReviewNote = byId<HTMLParagraphElement>("import-review-note");
  const importReviewImage = byId<HTMLImageElement>("import-review-image");
  const importReviewRows = byId<HTMLTableSectionElement>("import-review-rows");
  const importConfirm = byId<HTMLButtonElement>("import-confirm");
  const importCancel = byId<HTMLButtonElement>("import-cancel");
  const importRecorded = byId<HTMLButtonElement>("import-recorded");
  const importRecordedLoad = byId<HTMLButtonElement>("import-recorded-load");
  const importRefusal = byId<HTMLDivElement>("import-refusal");
  const importRefusalTitle = byId<HTMLHeadingElement>("import-refusal-title");
  const importRefusalReason = byId<HTMLParagraphElement>("import-refusal-reason");
  const importRefusalHelp = byId<HTMLParagraphElement>("import-refusal-help");
  const importBackCsv = byId<HTMLButtonElement>("import-back-csv");
  const importBackPreset = byId<HTMLButtonElement>("import-back-preset");

  const demoInputs = byId<HTMLParagraphElement>("demo-inputs");
  const runBadge = byId<HTMLSpanElement>("run-badge");
  const runCaption = byId<HTMLSpanElement>("run-caption");
  const runToday = byId<HTMLSpanElement>("run-today");
  const runDetail = byId<HTMLSpanElement>("run-detail");
  const provWeather = byId<HTMLSpanElement>("prov-weather");
  const provTelemetry = byId<HTMLSpanElement>("prov-telemetry");

  const setSourceBadge = (node: HTMLSpanElement, label: string, tone: string): void => {
    node.className = `badge ${tone}`;
    text(node, label);
  };

  const waterfallList = byId<HTMLOListElement>("waterfall-list");
  const waterfallCaption = byId<HTMLElement>("waterfall-caption");
  const historyRows = byId<HTMLTableSectionElement>("history-rows");
  const historyNote = byId<HTMLParagraphElement>("history-note");

  let encoded: Encoded | null = null;
  let importState: ImportUi = { kind: "idle" };
  let pendingImportId: string | null = null;
  let pendingImportRows: ReadingRow[] = [];
  /** Where the rows on the review grid came from: the upload, or the shipped recording. */
  let reviewMode: "live" | "recorded" = "live";
  let lastCsvKey = "";

  const setFeedback = (node: HTMLElement, message: string, tone: StatusTone): void => {
    text(node, message);
    node.dataset["tone"] = tone;
  };

  /** The recorded fixture, addressed relative to the page so a project path works. */
  const recordedImageUrl = (): string => new URL(RECORDED_IMAGE_PATH, document.baseURI).href;

  const setImportState = (next: ImportUi): void => {
    importState = next;
    const expanded = encoded !== null || next.kind !== "idle";
    const showingReview = next.kind === "review" || next.kind === "recorded";
    importSlot.dataset["state"] =
      next.kind === "idle"
        ? "collapsed"
        : showingReview
          ? "review"
          : next.kind === "refused"
            ? "refused"
            : "expanded";
    importBody.hidden = !expanded;
    importColumns.hidden = next.kind === "recorded";
    importReview.hidden = !showingReview;
    importRefusal.hidden = next.kind !== "refused";
    importUpload.disabled = encoded === null || !importConsent.checked || next.kind === "pending";

    if (next.kind === "pending") setFeedback(importStatus, next.note, "warn");
    if (next.kind === "idle") setFeedback(importStatus, "", "idle");
    if (next.kind === "error") setFeedback(importStatus, next.message, "error");

    if (next.kind === "review" || next.kind === "recorded") {
      const recorded = next.kind === "recorded";
      reviewMode = recorded ? "recorded" : "live";
      text(importReviewProvenance, recorded ? RECORDED_LINE : "");
      importReviewProvenance.hidden = !recorded;
      text(importReviewTitle, "Check every row before it is used");
      text(importReviewNote, recorded ? RECORDED_NOTE : LIVE_NOTE);
      text(importCancel, recorded ? "Close the recorded extraction" : "Discard the screenshot");
      if (recorded) {
        importReviewImage.src = recordedImageUrl();
        importReviewImage.alt = "The recorded generation table from a local run";
        setFeedback(
          importStatus,
          `Recorded extraction loaded: ${next.rows.length} rows to check. Nothing was read from an upload.`,
          "idle",
        );
      } else {
        importReviewImage.src = encoded?.previewUrl ?? "";
        importReviewImage.alt = "The screenshot that was extracted";
        setFeedback(importStatus, `Extraction finished: ${next.rows.length} rows to check.`, "ok");
      }
      importReviewRows.replaceChildren();
      for (const row of next.rows) {
        const tr = document.createElement("tr");
        const dateCell = document.createElement("td");
        dateCell.textContent = day(row.date);
        const valueCell = document.createElement("td");
        valueCell.textContent = Number.isFinite(row.energy_kwh)
          ? `${row.energy_kwh.toFixed(2)} kWh`
          : "n/a";
        tr.append(dateCell, valueCell);
        importReviewRows.append(tr);
      }
      pendingImportId = recorded ? null : next.importId;
      pendingImportRows = next.rows;
    }

    if (next.kind === "refused") {
      text(importRefusalTitle, `The screenshot was refused: ${next.reason}`);
      if (next.reason === "AI_UNAVAILABLE") {
        const words = AI_UNAVAILABLE_TEXT[next.deployment];
        text(importRefusalReason, words.reason);
        text(importRefusalHelp, words.help);
      } else {
        text(importRefusalReason, REFUSAL_TEXT[next.reason]);
        text(importRefusalHelp, REFUSAL_HELP[next.reason]);
      }
      // The recording is only offered when the model is the thing that is missing.
      importRecordedLoad.hidden = next.reason !== "AI_UNAVAILABLE";
      setFeedback(importStatus, "Nothing from that image was used.", "error");
    }
  };

  /**
   * Read the recorded table that ships with the build. The rows come from the CSV
   * beside the PNG, so the grid and the fixture cannot drift apart, and a failure here
   * says so instead of showing an empty review.
   */
  const openRecorded = async (): Promise<void> => {
    let rows: ReadingRow[];
    try {
      const response = await fetch(new URL(RECORDED_CSV_PATH, document.baseURI).href, {
        headers: { Accept: "text/csv" },
        cache: "no-store",
      });
      if (!response.ok) {
        setImportState({
          kind: "error",
          message: `The recorded table answered HTTP ${response.status}. Type the rows as CSV instead.`,
        });
        return;
      }
      const parsed = parseCsvText(await response.text());
      if (parsed.problems.length > 0 || parsed.rows.length === 0) {
        setImportState({
          kind: "error",
          message: "The recorded table could not be read. Type the rows as CSV instead.",
        });
        return;
      }
      rows = parsed.rows;
    } catch {
      setImportState({
        kind: "error",
        message: "The recorded table could not be fetched. Type the rows as CSV instead.",
      });
      return;
    }
    setImportState({ kind: "recorded", rows });
  };

  const resetImportFile = (): void => {
    encoded = null;
    importFile.value = "";
    importConsent.checked = false;
    importPreview.removeAttribute("src");
    text(importPreviewCaption, "No image chosen.");
    text(
      importNote,
      "The image is re-encoded in this browser before it leaves, which drops the metadata a phone camera writes, and it must be 1 MiB or smaller.",
    );
    importUpload.disabled = true;
  };

  // ---- preset chips -------------------------------------------------------
  for (const button of presetButtons) {
    const id = button.dataset["preset"];
    if (id === undefined) continue;
    if (!(PRESET_IDS as readonly string[]).includes(id)) continue;
    button.addEventListener("click", () => {
      options.onEvent({ kind: "preset", preset: id as PresetId });
    });
  }

  // ---- tariff and ratings -------------------------------------------------
  tariffInput.addEventListener("change", () => {
    options.onEvent({ kind: "tariff" });
  });
  dcInput.addEventListener("change", () => {
    options.onEvent({ kind: "tariff" });
  });
  acInput.addEventListener("change", () => {
    options.onEvent({ kind: "tariff" });
  });

  // ---- CSV ----------------------------------------------------------------
  //
  // Two ways in, one state. The button applies on demand; the debounce applies when
  // typing stops, so a paste does not need a click. `csvInUse` records which source
  // the last run came from: after a preset, the same rows must be applicable again
  // instead of being swallowed by the duplicate guard.
  const csvApply = byId<HTMLButtonElement>("csv-apply");
  let csvInUse = false;
  let pasteTimer: number | null = null;

  const setCsvApplyEnabled = (enabled: boolean): void => {
    csvApply.disabled = !enabled;
  };

  const applyCsv = (source: string, label: string): void => {
    const parsed = parseCsvText(source);
    if (parsed.problems.length > 0) {
      setFeedback(csvFeedback, parsed.problems[0] ?? "Those rows could not be read.", "error");
      setCsvApplyEnabled(false);
      return;
    }
    const key = parsed.rows.map((row) => `${row.date}:${row.energy_kwh}`).join("|");
    if (key === lastCsvKey && csvInUse) {
      setFeedback(csvFeedback, `${parsed.summary} Already in use.`, "ok");
      return;
    }
    lastCsvKey = key;
    csvInUse = true;
    setCsvApplyEnabled(true);
    setFeedback(csvFeedback, parsed.summary, "ok");
    options.onEvent({ kind: "csv", rows: parsed.rows, label });
  };

  csvApply.addEventListener("click", () => {
    if (pasteTimer !== null) window.clearTimeout(pasteTimer);
    const source = csvPaste.value;
    if (source.trim() === "") {
      setFeedback(csvFeedback, "Nothing to use yet: paste the rows or choose a file.", "idle");
      return;
    }
    applyCsv(source, "pasted rows");
  });

  csvFile.addEventListener("change", () => {
    const file = csvFile.files?.[0];
    if (file === undefined) return;
    const reader = new FileReader();
    reader.onload = () => {
      const source = typeof reader.result === "string" ? reader.result : "";
      csvPaste.value = source;
      applyCsv(source, file.name);
    };
    reader.onerror = () => setFeedback(csvFeedback, "That file could not be read.", "error");
    reader.readAsText(file);
  });

  csvPaste.addEventListener("input", () => {
    if (pasteTimer !== null) window.clearTimeout(pasteTimer);
    const source = csvPaste.value;
    if (source.trim() === "") {
      setFeedback(csvFeedback, "No readings loaded. A preset needs nothing from you.", "idle");
      lastCsvKey = "";
      csvInUse = false;
      setCsvApplyEnabled(false);
      return;
    }
    const parsed = parseCsvText(source);
    if (parsed.problems.length > 0) {
      setFeedback(csvFeedback, parsed.problems[0] ?? "Those rows could not be read.", "error");
      setCsvApplyEnabled(false);
      return;
    }
    setCsvApplyEnabled(true);
    setFeedback(csvFeedback, `${parsed.summary} Sending when you pause, or press Use these rows.`, "warn");
    pasteTimer = window.setTimeout(() => {
      applyCsv(source, "pasted rows");
    }, 700);
  });

  // ---- screenshot slot ----------------------------------------------------
  importFile.addEventListener("change", () => {
    const file = importFile.files?.[0];
    if (file === undefined) {
      resetImportFile();
      setImportState({ kind: "idle" });
      return;
    }
    const allowed = file.type === "image/png" || file.type === "image/jpeg";
    if (!allowed) {
      resetImportFile();
      importSlot.dataset["state"] = "expanded";
      importBody.hidden = false;
      setImportState({ kind: "error", message: "Only a PNG or JPEG screenshot can be read." });
      return;
    }
    setImportState({ kind: "pending", note: "Re-encoding the image in this browser." });
    void reencodeImage(file)
      .then((result) => {
        encoded = result;
        importPreview.src = result.previewUrl;
        text(
          importPreviewCaption,
          `${file.name} re-encoded to ${Math.round(result.byteSize / 1024)} KB, metadata stripped.`,
        );
        if (result.byteSize > IMPORT_MAX_BYTES) {
          setImportState({
            kind: "error",
            message: "Still larger than 1 MiB after re-encoding. Crop to the table, or type the rows as CSV.",
          });
          return;
        }
        text(
          importNote,
          `Ready to send: ${Math.round(result.byteSize / 1024)} KB of JPEG, re-encoded here so the camera metadata is gone.`,
        );
        setImportState({ kind: "idle" });
        importBody.hidden = false;
        importSlot.dataset["state"] = "expanded";
        importUpload.disabled = !importConsent.checked;
      })
      .catch((error: unknown) => {
        encoded = null;
        setImportState({
          kind: "error",
          message: error instanceof Error ? error.message : "That image could not be prepared.",
        });
        importBody.hidden = false;
        importSlot.dataset["state"] = "expanded";
      });
  });

  importConsent.addEventListener("change", () => {
    importUpload.disabled = encoded === null || !importConsent.checked || importState.kind === "pending";
  });

  importUpload.addEventListener("click", () => {
    if (encoded === null || !importConsent.checked) return;
    options.onEvent({
      kind: "import-submit",
      mime: "image/jpeg",
      dataB64: encoded.dataB64,
      byteSize: encoded.byteSize,
    });
  });

  importClear.addEventListener("click", () => {
    resetImportFile();
    pendingImportId = null;
    pendingImportRows = [];
    setImportState({ kind: "idle" });
    importBody.hidden = true;
    importSlot.dataset["state"] = "collapsed";
  });

  importConfirm.addEventListener("click", () => {
    if (pendingImportRows.length === 0) return;
    if (reviewMode === "recorded") {
      options.onEvent({ kind: "recorded-confirm", rows: pendingImportRows });
      return;
    }
    if (pendingImportId === null) return;
    options.onEvent({ kind: "import-reviewed", importId: pendingImportId, rows: pendingImportRows });
  });

  // Two ways into the same recording: the header link, for a reader who would rather
  // not upload a file, and the button the refusal offers when the model is missing.
  importRecorded.addEventListener("click", () => {
    void openRecorded();
  });
  importRecordedLoad.addEventListener("click", () => {
    void openRecorded();
  });

  importCancel.addEventListener("click", () => {
    resetImportFile();
    pendingImportId = null;
    pendingImportRows = [];
    setImportState({ kind: "idle" });
    importBody.hidden = true;
    importSlot.dataset["state"] = "collapsed";
  });

  importBackCsv.addEventListener("click", () => {
    resetImportFile();
    setImportState({ kind: "idle" });
    importBody.hidden = true;
    importSlot.dataset["state"] = "collapsed";
    csvPaste.focus();
    setFeedback(csvFeedback, "Type or paste the rows here instead. The screenshot was discarded.", "idle");
  });

  importBackPreset.addEventListener("click", () => {
    resetImportFile();
    setImportState({ kind: "idle" });
    importBody.hidden = true;
    importSlot.dataset["state"] = "collapsed";
    options.onEvent({ kind: "import-reset" });
  });

  // ---- render -------------------------------------------------------------
  const renderProvenance: InputWhyView["renderProvenance"] = (
    result,
    provenance,
    preset,
    declaredDemo,
  ) => {
    // The declared-demo note is about the run's input, not about where it came from,
    // so it is written before the provenance branches and cleared with them.
    if (result === null || !declaredDemo) {
      text(demoInputs, "");
      demoInputs.hidden = true;
    } else {
      text(demoInputs, DECLARED_DEMO_LINE);
      demoInputs.hidden = false;
    }
    for (const button of presetButtons) {
      const id = button.dataset["preset"];
      button.setAttribute("aria-pressed", id !== undefined && id === preset ? "true" : "false");
    }
    if (result === null) {
      runBadge.className = "badge badge--idle";
      text(runBadge, "No run loaded");
      text(runCaption, "No run yet");
      text(runToday, "");
      runToday.hidden = true;
      text(runDetail, "Pick a demo or upload your readings.");
      setSourceBadge(provWeather, "Replay", "badge--replay");
      setSourceBadge(provTelemetry, "Simulated", "badge--simulated");
      return;
    }
    runBadge.className = provenance === "api" ? "badge badge--api" : "badge badge--static";
    text(runBadge, provenance === "api" ? "API run" : "Offline replay");
    const weather = WEATHER_BADGE[result.source?.weather] ?? UNKNOWN_SOURCE;
    const telemetry = TELEMETRY_BADGE[result.source?.telemetry] ?? UNKNOWN_SOURCE;
    setSourceBadge(provWeather, weather.label, weather.tone);
    setSourceBadge(provTelemetry, telemetry.label, telemetry.tone);
    // A run whose clock is today is today. Anything else is a recorded run, and the
    // strip says so in the same breath as the current date, so no reader has to guess
    // whether "14 Jan 2024" is the day they are looking at the page.
    const runClock = dayClock(result.as_of);
    const onToday = isoDay(result.as_of) === todayIst();
    const when = onToday ? `Today, ${runClock}` : `Recorded ${runClock}`;
    text(runCaption, when);
    if (onToday) {
      text(runToday, "");
      runToday.hidden = true;
    } else {
      text(runToday, `Today is ${day(new Date().toISOString())}`);
      runToday.hidden = false;
    }
    text(
      runDetail,
      `${when} · Weather ${weather.word}, readings ${telemetry.word} · ${result.run_id}`,
    );
  };

  const renderWhy: InputWhyView["renderWhy"] = (result) => {
    waterfallList.replaceChildren();
    historyRows.replaceChildren();

    if (result === null) {
      const empty = document.createElement("li");
      empty.className = "waterfall__empty";
      empty.textContent = "No run loaded.";
      waterfallList.append(empty);
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 6;
      cell.className = "empty";
      cell.textContent = "No run loaded.";
      row.append(cell);
      historyRows.append(row);
      return;
    }

    const days: HistoryDay[] = Array.isArray(result.history_days) ? result.history_days : [];
    const latest = days[days.length - 1];
    if (latest === undefined) {
      const empty = document.createElement("li");
      empty.className = "waterfall__empty";
      empty.textContent = "This run has no measured days, so there is nothing to attribute.";
      waterfallList.append(empty);
      text(waterfallCaption, "Where the modelled energy went, from clear sky to the measured reading.");
      text(
        historyNote,
        "No measured day came back with this run, so there is no gap to show. The ledger fills in as soon as a reading arrives.",
      );
    } else {
      text(waterfallCaption, `${day(latest.date)}: from clear sky to the measured reading, in kWh.`);
      const scale = Math.max(latest.clear_kwh, latest.obs_kwh, latest.expected_kwh, 0.001);
      const weatherLoss = latest.clear_kwh - latest.wx25_kwh;
      const temperatureLoss = latest.wx25_kwh - latest.wx_temp_kwh;
      const soilingLoss = latest.wx_temp_kwh - latest.expected_kwh;

      const step = (
        label: string,
        value: number,
        kind: "total" | "loss" | "residual",
        from: number,
        to: number,
      ): void => {
        const item = document.createElement("li");
        item.className = `waterfall__step waterfall__step--${kind}`;
        const labelNode = document.createElement("span");
        labelNode.className = "waterfall__label";
        labelNode.textContent = label;
        const track = document.createElement("span");
        track.className = "waterfall__track";
        const bar = document.createElement("span");
        bar.className = "waterfall__bar";
        const low = Math.min(from, to);
        const high = Math.max(from, to);
        bar.style.setProperty("--from", `${(low / scale) * 100}%`);
        bar.style.setProperty("--width", `${((high - low) / scale) * 100}%`);
        track.append(bar);
        const valueNode = document.createElement("span");
        valueNode.className = "waterfall__value";
        valueNode.textContent =
          kind === "total" ? kwh(value) : `${value >= 0 ? "−" : "+"}${kwh(Math.abs(value))}`;
        item.append(labelNode, track, valueNode);
        waterfallList.append(item);
      };

      step("Clear sky", latest.clear_kwh, "total", 0, latest.clear_kwh);
      step("Weather", weatherLoss, "loss", latest.clear_kwh, latest.wx25_kwh);
      step("Temperature", temperatureLoss, "loss", latest.wx25_kwh, latest.wx_temp_kwh);
      step("Soiling", soilingLoss, "loss", latest.wx_temp_kwh, latest.expected_kwh);
      step("Expected", latest.expected_kwh, "total", 0, latest.expected_kwh);
      step("Unexplained", latest.residual_kwh, "residual", latest.expected_kwh, latest.obs_kwh);
      step("Measured", latest.obs_kwh, "total", 0, latest.obs_kwh);
    }

    let anyReference = false;
    for (const row of days) {
      if (row.healthy_tail !== null) anyReference = true;
      const tr = document.createElement("tr");
      // A figure the wire did not carry is a stated gap, never a NaN or a throw: the
      // three cells below are the only ones built by hand rather than through kwh().
      const fraction = row.residual_fraction;
      const tail = row.healthy_tail;
      const referenceN = row.reference_n;
      const cells: string[] = [
        day(row.date),
        kwh(row.obs_kwh),
        kwh(row.expected_kwh),
        kwh(row.residual_kwh),
        typeof fraction === "number" && Number.isFinite(fraction)
          ? `${(fraction * 100).toFixed(1)}%`
          : "Not eligible",
        typeof tail === "number" && Number.isFinite(tail)
          ? `${tail.toFixed(2)} (n = ${
              typeof referenceN === "number" && Number.isFinite(referenceN)
                ? referenceN
                : "n/a"
            })`
          : "No matching 14-day reference",
      ];
      for (const [index, value] of cells.entries()) {
        const cell = document.createElement("td");
        cell.textContent = value;
        if (index > 0) cell.className = "num";
        tr.append(cell);
      }
      historyRows.append(tr);
    }
    if (days.length === 0) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 6;
      cell.className = "empty";
      cell.textContent = "This run carried no measured days.";
      row.append(cell);
      historyRows.append(row);
    }

    text(
      historyNote,
      anyReference
        ? "Healthy-reference exceedance is a rank against the declared reference days: how many of them did at least as badly. It is not a fault probability."
        : "No matching 14-day reference for this run, so no exceedance figure is shown. An unexplained gap is not a diagnosis.",
    );
  };

  const noteSourceInUse = (label: string): void => {
    // Another source is now the ledger's input: the rows stay on screen, but they are
    // no longer in use, and the same rows must be applicable again afterwards.
    if (pasteTimer !== null) window.clearTimeout(pasteTimer);
    const hadRows = csvPaste.value.trim() !== "";
    csvInUse = false;
    lastCsvKey = "";
    csvFile.value = "";
    if (hadRows) {
      setFeedback(
        csvFeedback,
        `Rows above are not in use: ${label} is the current input. Press Use these rows to go back to them.`,
        "idle",
      );
    }
  };

  return {
    noteSourceInUse,
    ratings(): SiteRatings {
      const dc = Number(dcInput.value);
      const ac = Number(acInput.value);
      return {
        dc_kwp: Number.isFinite(dc) && dc > 0 ? dc : 3,
        ac_kw: Number.isFinite(ac) && ac > 0 ? ac : 3,
      };
    },
    tariff(): number | null {
      const raw = tariffInput.value.trim();
      if (raw === "") return null;
      const value = Number(raw);
      return Number.isFinite(value) && value >= 0 ? value : null;
    },
    setBusy(busy: boolean): void {
      for (const button of presetButtons) button.disabled = busy;
      importUpload.disabled = busy || encoded === null || !importConsent.checked;
    },
    setStatus(message: string, tone: StatusTone): void {
      setFeedback(runStatus, message, tone);
    },
    setImport(state: ImportUi): void {
      setImportState(state);
    },
    renderProvenance,
    renderWhy,
  };
}

