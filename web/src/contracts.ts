// Solar_Clerk/web/src/contracts.ts
// npm run check            (tsc --noEmit)
/**
 * Frozen v1 wire contract and the thin HTTP client.
 *
 * Spec: ROADMAP.md section 5 ("Modular repo blueprint and frozen data contracts",
 * "Frontend <-> HTTP API"). This file is the only place the browser learns the wire
 * shape: every type below mirrors a JSON object the API emits, and every field name
 * is the wire name. Nothing here computes physics, and nothing here decides what the
 * advice means: `action.code` arrives decided, and the UI only renders it.
 *
 * Two inputs, one client. A preset run sends `v`, `source`, `save_evidence` and
 * `tariff_inr_kwh` only; a CSV or reviewed-import run sends its own site, battery,
 * load and soil blocks; a live run sends its own site block inside `source` and no
 * rows at all. The types below make that split impossible to get wrong by accident.
 *
 * Privacy: `X-Solar-Session` is a bearer capability, not a login. It is created once
 * with `crypto.randomUUID()`, kept in `sessionStorage`, sent only as a header and
 * never put in a request body. `Idempotency-Key` is minted per import and per
 * opt-in evidence write; the same key on a retry never re-compares payloads.
 *
 * Wire conventions (section 5): `v` is the integer 1, no unknown keys, UTF-8, finite
 * numbers only, `null` only where the contract allows it, timestamps are RFC 3339
 * with an offset, dates are `YYYY-MM-DD`, and enum strings are case-sensitive.
 */

/** The only accepted `v`. A body or result with any other value is not ours. */
export const CONTRACT_VERSION = 1 as const;

/** Session storage key for the bearer capability. Scoped per tab by design. */
export const SESSION_STORAGE_KEY = "solar-clerk.session.v1";

/** Default backend for `npm run dev`; override with VITE_API_BASE_URL at build time. */
export const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";

/** Bounded import polling window, section 5: retry for 30 seconds, then stop. */
export const IMPORT_POLL_BUDGET_MS = 30_000;

/** Per-request network bound. Shorter than the poll budget so a poll can retry. */
export const REQUEST_TIMEOUT_MS = 12_000;

export const PRESET_IDS = ["delhi-fog", "delhi-dust", "fault-sim", "clear-control"] as const;
export type PresetId = (typeof PRESET_IDS)[number];

export const ACTION_CODES = [
  "LOAD_REDUCE",
  "PRECHARGE_ADVISED",
  "UNEXPLAINED_REPEAT",
  "WASH_QUOTE",
  "RAIN_WAIT",
  "SHIFT_LOAD",
  "NO_URGENT_ACTION",
  "NEEDS_INPUT",
] as const;
export type ActionCode = (typeof ACTION_CODES)[number];

export type ActionSeverity = "urgent" | "watch" | "info";
export type WeatherSource = "live" | "archive" | "replay";
export type TelemetrySource = "observed" | "simulated" | "none";
export type BriefStyle = "fixed" | "nova_ids";
export type EvidenceStatus = "saved" | "disabled" | "unavailable";
export type SoilMode = "static" | "hsu" | "unknown";
export type MountCase = "open_rack_glass_polymer" | "close_mount_glass_glass";
/**
 * Statuses the browser accepts on `GET /v1/imports/{id}`. `PROCESSING` is the
 * internal state a worker writes when it claims a job; the wire may carry it while
 * a worker holds the claim, so the client accepts it and polls on, exactly as for
 * `PENDING`. `REVIEW_REQUIRED` and `REFUSED` are the only terminal values.
 */
export type ImportStatusValue = "PENDING" | "PROCESSING" | "REVIEW_REQUIRED" | "REFUSED";

/** Stable codes the UI turns into its own strings; never a raw provider message. */
export const WARNING_CODES = [
  "REPLAY",
  "SIMULATED_TELEMETRY",
  "ASSUMED_MOUNT",
  "SOILING_UNKNOWN",
  "SOILING_STATIC",
  "PM_FORECAST_HELD",
  "PARTIAL_HOUR_EXCLUDED",
  "MISSING_WEATHER",
  "UNMATCHED_REFERENCE",
  "DEPOSIT_SENSITIVITY",
  "INITIAL_SOC_BELOW_FLOOR",
  "NO_CHARGE_WINDOW",
] as const;
export type WarningCode = (typeof WARNING_CODES)[number];

export const REFUSAL_REASONS = [
  "NOT_TABLE",
  "INVALID_SCHEMA",
  "UNIT_OR_METER",
  "DATE_OR_ORDER",
  "COUNTER_RESET",
  "PHYSICAL_BOUND",
  "MANUAL_CHECK",
  "AI_UNAVAILABLE",
  "LIMIT",
  "TIMEOUT",
] as const;
export type RefusalReason = (typeof REFUSAL_REASONS)[number];

/** The five codes the API uses for a failed request (section 5, browser APIs). */
export const ERROR_CODES = ["BAD_REQUEST", "NOT_FOUND", "TOO_LARGE", "LIMIT", "UNAVAILABLE"] as const;
export type ErrorCode = (typeof ERROR_CODES)[number];

// --------------------------------------------------------------------------- //
// Request blocks
// --------------------------------------------------------------------------- //

export interface SiteBlock {
  lat: number;
  lon: number;
  /** Nullable in custom input; the provider elevation or 0 m is disclosed instead. */
  alt_m: number | null;
  tilt_deg: number;
  /** Degrees clockwise from north, [0, 360). */
  az_north_deg: number;
  dc_kwp: number;
  ac_kw: number;
  mount: MountCase;
  gamma_c: number;
  inverter_eff: number;
}

export interface BatteryBlock {
  capacity_kwh: number;
  soc_pct: number;
  floor_pct: number;
  warn_pct: number;
  charge_kw: number;
  discharge_kw: number;
  eta_charge: number;
  eta_discharge: number;
  grid_charge_allowed: boolean;
}

export interface FlexBlock {
  kw: number;
  duration_h: number;
  earliest_start_hour: number;
  end_by_hour: number;
  baseline_start_hour: number;
}

export interface LoadBlock {
  /** Exactly 24 hourly kWh values, local hours 00:00 to 23:00. */
  base_hour_kwh: number[];
  flex: FlexBlock | null;
}

export interface SoilBlock {
  mode: SoilMode;
  /** RFC 3339 timestamp, or null to force the unknown state (SR=1, no wash advice). */
  known_clean_at: string | null;
  rate_per_day: number;
  cap: number;
  rain_mm: number;
  rain_probability_pct: number;
}

/** One normalized daily AC reading: interval energy, never a cumulative counter. */
export interface ReadingRow {
  date: string;
  energy_kwh: number;
}

export interface PresetSource {
  kind: "preset";
  preset_id: PresetId;
}

export interface CsvSource {
  kind: "csv";
  rows: ReadingRow[];
}

export interface ReviewedImportSource {
  kind: "reviewed_import";
  import_id: string;
  rows: ReadingRow[];
}

/** A live source: the caller's own geometry, and today's forecast for it. */
export interface LiveSource {
  kind: "live";
  site: SiteBlock;
}

/** A preset run: the locked preset supplies every block but these four properties. */
export interface PresetRunRequest {
  v: typeof CONTRACT_VERSION;
  source: PresetSource;
  save_evidence: boolean;
  tariff_inr_kwh: number | null;
}

/** A custom run: the caller's own blocks, revalidated by the backend. */
export interface CustomRunRequest {
  v: typeof CONTRACT_VERSION;
  source: CsvSource | ReviewedImportSource;
  site: SiteBlock;
  battery: BatteryBlock | null;
  load: LoadBlock | null;
  soil: SoilBlock | null;
  tariff_inr_kwh: number | null;
  wash_cost_inr: number | null;
  save_evidence: boolean;
}

/**
 * A live run: the caller's own site block and today's forecast for that geometry.
 * No battery, load or soil travels with it, because a live run has no measured day
 * to calibrate them against. Same four body properties as a preset run.
 */
export interface LiveRunRequest {
  v: typeof CONTRACT_VERSION;
  source: LiveSource;
  save_evidence: boolean;
  tariff_inr_kwh: number | null;
}

export type RunRequest = PresetRunRequest | CustomRunRequest | LiveRunRequest;

// --------------------------------------------------------------------------- //
// Result (section 5, "POST /v1/runs result keys")
// --------------------------------------------------------------------------- //

export interface SourceBlock {
  weather: WeatherSource;
  telemetry: TelemetrySource;
  /** Null only when the fetch time was not captured. */
  weather_fetched_at: string | null;
  /** Approved inputs only; never an arbitrary URL. */
  urls: string[];
  clock: string;
}

export interface HistoryDay {
  date: string;
  obs_kwh: number;
  clear_kwh: number;
  wx25_kwh: number;
  wx_temp_kwh: number;
  expected_kwh: number;
  residual_kwh: number;
  /** Null when the day is not eligible for a fractional residual. */
  residual_fraction: number | null;
  /** Healthy-reference exceedance, labelled with `reference_n`. Never a probability. */
  healthy_tail: number | null;
  reference_n: number;
}

export interface ForecastHour {
  /** Interval right edge, RFC 3339 with offset. */
  end: string;
  nominal_kwh: number;
  /** The 0.75 x GTI stress path, not a confidence interval. */
  low_kwh: number;
  soc_pct: number | null;
  low_soc_pct: number | null;
  visibility_m: number | null;
  rain_mm: number | null;
  rain_probability_pct: number | null;
}

export interface BackupBlock {
  from: string;
  until: string;
  /** Null when no target is achievable; `reachable` is then false. */
  target_pct: number | null;
  reachable: boolean;
  grid_kwh: number | null;
  grid_inr: number | null;
  unmet_low_kwh: number;
  reserve_cross_at: string | null;
}

export interface WashBlock {
  wash_at: string;
  effective_rain_at: string | null;
  gain_kwh: number;
  valued_kwh: number | null;
  net_inr: number | null;
  no_rain_net_inr: number | null;
  break_even_inr: number | null;
}

export interface ShiftBlock {
  start: string;
  end: string;
  direct_kwh: number;
  grid_savings_inr: number | null;
  upper_bound_inr: number | null;
}

export interface ActionBlock {
  code: ActionCode;
  severity: ActionSeverity;
}

export interface BriefBlock {
  en: string;
  hi: string;
  style: BriefStyle;
}

export interface EvidenceBlock {
  status: EvidenceStatus;
  record_id: string | null;
}

export interface RunResult {
  v: typeof CONTRACT_VERSION;
  run_id: string;
  model_rev: string;
  as_of: string;
  source: SourceBlock;
  /** May be empty; never padded with invented days. */
  history_days: HistoryDay[];
  /** Null, or exactly 72 ordered contiguous rows. */
  forecast: ForecastHour[] | null;
  backup: BackupBlock | null;
  wash: WashBlock | null;
  shift: ShiftBlock | null;
  action: ActionBlock;
  brief: BriefBlock;
  evidence: EvidenceBlock;
  warnings: WarningCode[];
}

export interface HealthResponse {
  v: typeof CONTRACT_VERSION;
  ok: boolean;
  build: string;
  ai_enabled: boolean;
  workflow_enabled: boolean;
  evidence_enabled: boolean;
}

// --------------------------------------------------------------------------- //
// Imports and evidence
// --------------------------------------------------------------------------- //

export interface ImportRequest {
  v: typeof CONTRACT_VERSION;
  mime: string;
  data_b64: string;
  /** Explicit upload consent; the backend refuses without it. */
  consent: true;
  site_ratings: { dc_kwp: number; ac_kw: number };
}

export interface ImportAccepted {
  v: typeof CONTRACT_VERSION;
  import_id: string;
  /**
   * The status the job had when the upload was answered. `PENDING` is the usual
   * value, and `REFUSED` arrives on the same 202 when the gate refused at once, so
   * this is the same union a poll can carry rather than a single literal.
   */
  status: ImportStatusValue;
}

export interface ImportStatus {
  v: typeof CONTRACT_VERSION;
  import_id: string;
  /** PROCESSING is not terminal: keep polling until REVIEW_REQUIRED or REFUSED. */
  status: ImportStatusValue;
  /** Null while PENDING or PROCESSING and for REVIEW_REQUIRED; a reason code when REFUSED. */
  reason: RefusalReason | null;
  /** Normalized rows for REVIEW_REQUIRED; empty otherwise. */
  rows: ReadingRow[];
}

export interface EvidenceItem {
  record_id: string;
  recorded_at: string;
  run_id: string;
  weather: WeatherSource;
  telemetry: TelemetrySource;
  model_rev: string;
  action_code: ActionCode;
}

export interface EvidenceList {
  v: typeof CONTRACT_VERSION;
  items: EvidenceItem[];
}

/** The general error body every failed request uses (section 5). */
export interface ErrorEnvelope {
  v: typeof CONTRACT_VERSION;
  error: {
    code: ErrorCode;
    field: string | null;
    message: string;
  };
}

// --------------------------------------------------------------------------- //
// Typed errors
// --------------------------------------------------------------------------- //

/**
 * Client-side failure kinds that have no wire envelope: the backend could not be
 * reached at all, or a bounded poll ran out. They are kept separate from `ErrorCode`
 * so nothing can mistake one for an API answer.
 */
export type TransportCode = "NETWORK" | "TIMEOUT";

export class SolarClerkError extends Error {
  /** A contract `error.code`, or a transport kind when no response arrived. */
  readonly code: ErrorCode | TransportCode;
  /** Field path from the envelope, e.g. `source.rows`; null when not about a field. */
  readonly field: string | null;
  /** HTTP status when a response arrived; null for a transport failure. */
  readonly status: number | null;
  /** The parsed envelope exactly as received, for logging and tests. */
  readonly envelope: ErrorEnvelope | null;

  constructor(
    code: ErrorCode | TransportCode,
    message: string,
    options: { field?: string | null; status?: number | null; envelope?: ErrorEnvelope | null } = {},
  ) {
    super(message);
    this.name = "SolarClerkError";
    this.code = code;
    this.field = options.field ?? null;
    this.status = options.status ?? null;
    this.envelope = options.envelope ?? null;
  }
}

/** True when no HTTP response arrived, which is when the static replay is useful. */
export function isUnreachable(error: unknown): boolean {
  return error instanceof SolarClerkError && error.code === "NETWORK";
}

function isErrorCode(value: unknown): value is ErrorCode {
  return typeof value === "string" && (ERROR_CODES as readonly string[]).includes(value);
}

/** Parse a contract error envelope without trusting its shape. */
export function parseErrorEnvelope(body: unknown): ErrorEnvelope | null {
  if (typeof body !== "object" || body === null) return null;
  const candidate = body as { v?: unknown; error?: unknown };
  if (candidate.v !== CONTRACT_VERSION) return null;
  const inner = candidate.error;
  if (typeof inner !== "object" || inner === null) return null;
  const { code, field, message } = inner as { code?: unknown; field?: unknown; message?: unknown };
  if (!isErrorCode(code) || typeof message !== "string") return null;
  if (field !== null && typeof field !== "string") return null;
  return { v: CONTRACT_VERSION, error: { code, field, message } };
}

// --------------------------------------------------------------------------- //
// Configuration and session
// --------------------------------------------------------------------------- //

interface ViteEnv {
  readonly VITE_API_BASE_URL?: string;
  readonly BASE_URL?: string;
}

/** Vite injects `import.meta.env`; a plain browser has none, so this never throws. */
function viteEnv(): ViteEnv {
  const meta = import.meta as unknown as { env?: ViteEnv };
  return meta.env ?? {};
}

function normaliseBaseUrl(value: string | undefined): string {
  const trimmed = (value ?? "").trim();
  const chosen = trimmed === "" ? DEFAULT_API_BASE_URL : trimmed;
  return chosen.endsWith("/") ? chosen.slice(0, -1) : chosen;
}

/** Backend origin for every `/v1` call. `VITE_API_BASE_URL` wins when set. */
export const API_BASE_URL = normaliseBaseUrl(viteEnv().VITE_API_BASE_URL);

/** Where the frozen fallback result is served from (`public/replay.json`). */
export const STATIC_REPLAY_URL = `${viteEnv().BASE_URL ?? "/"}replay.json`;

function randomUuid(): string {
  const source = globalThis.crypto;
  if (source && typeof source.randomUUID === "function") return source.randomUUID();
  if (source && typeof source.getRandomValues === "function") {
    const bytes = new Uint8Array(16);
    source.getRandomValues(bytes);
    bytes[6] = ((bytes[6] ?? 0) & 0x0f) | 0x40;
    bytes[8] = ((bytes[8] ?? 0) & 0x3f) | 0x80;
    const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }
  throw new SolarClerkError("UNAVAILABLE", "This browser cannot create a session id.");
}

function sessionStorageOrNull(): Storage | null {
  try {
    return globalThis.sessionStorage ?? null;
  } catch {
    return null;
  }
}

/**
 * The `X-Solar-Session` UUID for this tab: created once, reused for the tab's life.
 * It is a bearer capability. Keep it out of bodies, URLs and logs.
 */
export function sessionId(): string {
  const store = sessionStorageOrNull();
  const existing = store?.getItem(SESSION_STORAGE_KEY);
  if (existing !== null && existing !== undefined && existing !== "") return existing;
  const created = randomUuid();
  store?.setItem(SESSION_STORAGE_KEY, created);
  return created;
}

/** Fresh `Idempotency-Key` for one import or one opt-in evidence write. */
export function newIdempotencyKey(): string {
  return randomUuid();
}

// --------------------------------------------------------------------------- //
// Transport
// --------------------------------------------------------------------------- //

interface RequestOptions {
  method: "GET" | "POST";
  path: string;
  body?: unknown;
  /** Sent as `Idempotency-Key` when present; never put in the body. */
  idempotencyKey?: string;
  /** Send the session header; health does not need it, everything else does. */
  withSession: boolean;
  signal?: AbortSignal;
}

async function readJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (text === "") return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new SolarClerkError("UNAVAILABLE", "The server answered with something that is not JSON.", {
      status: response.status,
    });
  }
}

async function requestJson(options: RequestOptions): Promise<unknown> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (options.withSession) headers["X-Solar-Session"] = sessionId();
  if (options.idempotencyKey !== undefined) headers["Idempotency-Key"] = options.idempotencyKey;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  const forwardAbort = (): void => controller.abort();
  options.signal?.addEventListener("abort", forwardAbort, { once: true });

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${options.path}`, {
      method: options.method,
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: controller.signal,
      // The session header makes this a credentialed-looking request; never a wildcard.
      mode: "cors",
      credentials: "omit",
      cache: "no-store",
    });
  } catch (error) {
    if (options.signal?.aborted === true) {
      throw new SolarClerkError("TIMEOUT", "The request was cancelled.", {});
    }
    const reason = error instanceof Error ? error.message : "network error";
    throw new SolarClerkError("NETWORK", `Cannot reach the Solar Clerk API (${reason}).`, {});
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", forwardAbort);
  }

  const parsed = await readJson(response);
  if (!response.ok) {
    const envelope = parseErrorEnvelope(parsed);
    if (envelope !== null) {
      throw new SolarClerkError(envelope.error.code, envelope.error.message, {
        field: envelope.error.field,
        status: response.status,
        envelope,
      });
    }
    // A failed status without our envelope is still a failure; never show the body.
    throw new SolarClerkError("UNAVAILABLE", `The server answered HTTP ${response.status}.`, {
      status: response.status,
    });
  }
  return parsed;
}

function asRecord(value: unknown, what: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new SolarClerkError("UNAVAILABLE", `${what} is not a JSON object.`, {});
  }
  return value as Record<string, unknown>;
}

// --------------------------------------------------------------------------- //
// Endpoints
// --------------------------------------------------------------------------- //

/** `GET /v1/health`. A false capability means this deployment cannot serve that path. */
export async function health(signal?: AbortSignal): Promise<HealthResponse> {
  const body = asRecord(
    await requestJson({ method: "GET", path: "/v1/health", withSession: false, signal }),
    "health",
  );
  if (body["v"] !== CONTRACT_VERSION || typeof body["ok"] !== "boolean") {
    throw new SolarClerkError("UNAVAILABLE", "The health response does not match contract v1.", {});
  }
  return body as unknown as HealthResponse;
}

/**
 * `POST /v1/runs`. Sends an `Idempotency-Key` only when the run writes evidence, and
 * accepts a caller's key so a retry reuses it instead of minting a second receipt.
 */
export async function submitRun(
  body: RunRequest,
  options: { idempotencyKey?: string; signal?: AbortSignal } = {},
): Promise<RunResult> {
  const needsKey = body.save_evidence;
  const key = options.idempotencyKey ?? (needsKey ? newIdempotencyKey() : undefined);
  const result = await requestJson({
    method: "POST",
    path: "/v1/runs",
    body,
    withSession: true,
    ...(key === undefined ? {} : { idempotencyKey: key }),
    ...(options.signal === undefined ? {} : { signal: options.signal }),
  });
  return assertRunResult(result);
}

/** `POST /v1/imports`: 202 with the job id. One key per image, reused on retry. */
export async function startImport(
  body: ImportRequest,
  options: { idempotencyKey?: string; signal?: AbortSignal } = {},
): Promise<ImportAccepted> {
  const key = options.idempotencyKey ?? newIdempotencyKey();
  const parsed = asRecord(
    await requestJson({
      method: "POST",
      path: "/v1/imports",
      body,
      withSession: true,
      idempotencyKey: key,
      ...(options.signal === undefined ? {} : { signal: options.signal }),
    }),
    "import",
  );
  if (parsed["v"] !== CONTRACT_VERSION || typeof parsed["import_id"] !== "string") {
    throw new SolarClerkError("UNAVAILABLE", "The import response does not match contract v1.", {});
  }
  return { v: CONTRACT_VERSION, import_id: parsed["import_id"], status: "PENDING" };
}

/**
 * `GET /v1/imports/{id}`. A refused import is a successful status read. The body may
 * report `PROCESSING` while a worker holds the claim, which is a valid poll answer.
 */
export async function readImport(importId: string, signal?: AbortSignal): Promise<ImportStatus> {
  const parsed = asRecord(
    await requestJson({
      method: "GET",
      path: `/v1/imports/${encodeURIComponent(importId)}`,
      withSession: true,
      ...(signal === undefined ? {} : { signal }),
    }),
    "import status",
  );
  const status = parsed["status"];
  if (parsed["v"] !== CONTRACT_VERSION || typeof status !== "string") {
    throw new SolarClerkError("UNAVAILABLE", "The import status does not match contract v1.", {});
  }
  if (
    status !== "PENDING" &&
    status !== "PROCESSING" &&
    status !== "REVIEW_REQUIRED" &&
    status !== "REFUSED"
  ) {
    throw new SolarClerkError("UNAVAILABLE", "The import status is not a v1 status.", {});
  }
  const rows = Array.isArray(parsed["rows"]) ? (parsed["rows"] as ReadingRow[]) : [];
  const reason = parsed["reason"];
  return {
    v: CONTRACT_VERSION,
    import_id: typeof parsed["import_id"] === "string" ? parsed["import_id"] : importId,
    status,
    reason: typeof reason === "string" ? (reason as RefusalReason) : null,
    rows,
  };
}

/**
 * Poll an import for at most 30 seconds with backoff, then stop and say so.
 *
 * REVIEW_REQUIRED and REFUSED are terminal: the extraction finished and the browser
 * must show the review grid or the refusal, not keep polling. PENDING and PROCESSING
 * are both answers that mean "not yet": the worker claims a job by writing PROCESSING
 * before it calls the AI gate, so a poll can land in that window and must continue on
 * the same backoff and budget instead of failing. Running out of budget is a client
 * timeout, reported as such so the UI can offer a manual resume.
 */
export async function pollImport(
  importId: string,
  options: {
    budgetMs?: number;
    onStatus?: (status: ImportStatus) => void;
    signal?: AbortSignal;
    now?: () => number;
  } = {},
): Promise<ImportStatus> {
  const budget = options.budgetMs ?? IMPORT_POLL_BUDGET_MS;
  const now = options.now ?? ((): number => Date.now());
  const started = now();
  let delay = 600;

  for (;;) {
    const status = await readImport(importId, options.signal);
    options.onStatus?.(status);
    if (status.status !== "PENDING" && status.status !== "PROCESSING") return status;

    const elapsed = now() - started;
    if (elapsed + delay > budget) {
      throw new SolarClerkError(
        "TIMEOUT",
        "Still pending after 30 seconds. Resume the import when you are ready.",
        {},
      );
    }
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(resolve, delay);
      options.signal?.addEventListener(
        "abort",
        () => {
          clearTimeout(timer);
          reject(new SolarClerkError("TIMEOUT", "The import poll was cancelled.", {}));
        },
        { once: true },
      );
    });
    delay = Math.min(Math.round(delay * 1.6), 4000);
  }
}

/** `GET /v1/evidence`: only this session's receipts, newest first. */
export async function listEvidence(signal?: AbortSignal): Promise<EvidenceItem[]> {
  const parsed = asRecord(
    await requestJson({
      method: "GET",
      path: "/v1/evidence",
      withSession: true,
      ...(signal === undefined ? {} : { signal }),
    }),
    "evidence",
  );
  if (parsed["v"] !== CONTRACT_VERSION || !Array.isArray(parsed["items"])) {
    throw new SolarClerkError("UNAVAILABLE", "The evidence list does not match contract v1.", {});
  }
  return parsed["items"] as EvidenceItem[];
}

// --------------------------------------------------------------------------- //
// Static fallback
// --------------------------------------------------------------------------- //

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/**
 * Validate a run result well enough to render it: identity, the action, the brief and
 * the containers the panels read. Deeper numeric checks belong to the backend.
 */
export function assertRunResult(value: unknown): RunResult {
  const body = asRecord(value, "run result");
  const action = asRecord(body["action"], "action");
  const brief = asRecord(body["brief"], "brief");
  const code = action["code"];
  if (body["v"] !== CONTRACT_VERSION) {
    throw new SolarClerkError("UNAVAILABLE", "The result is not contract v1.", {});
  }
  if (typeof body["run_id"] !== "string" || typeof body["as_of"] !== "string") {
    throw new SolarClerkError("UNAVAILABLE", "The result has no run identity.", {});
  }
  if (typeof code !== "string" || !(ACTION_CODES as readonly string[]).includes(code)) {
    throw new SolarClerkError("UNAVAILABLE", "The result carries an unknown action code.", {});
  }
  if (typeof brief["en"] !== "string" || typeof brief["hi"] !== "string") {
    throw new SolarClerkError("UNAVAILABLE", "The result has no bilingual brief.", {});
  }
  if (!Array.isArray(body["history_days"])) {
    throw new SolarClerkError("UNAVAILABLE", "The result has no history_days array.", {});
  }
  const forecast = body["forecast"];
  if (forecast !== null) {
    if (!Array.isArray(forecast) || forecast.length !== 72) {
      throw new SolarClerkError("UNAVAILABLE", "A present forecast must be exactly 72 rows.", {});
    }
    if (!forecast.every((row) => typeof asRecord(row, "forecast row")["end"] === "string")) {
      throw new SolarClerkError("UNAVAILABLE", "A forecast row has no interval end.", {});
    }
  }
  if (!Array.isArray(body["warnings"])) {
    throw new SolarClerkError("UNAVAILABLE", "The result has no warnings array.", {});
  }
  // A block may be null when it was unavailable; a present one must carry its numbers.
  const backup = body["backup"];
  if (backup !== null && !isFiniteNumber(asRecord(backup, "backup")["unmet_low_kwh"])) {
    throw new SolarClerkError("UNAVAILABLE", "The backup block is missing unmet_low_kwh.", {});
  }
  return body as unknown as RunResult;
}

export interface StaticReplay {
  result: RunResult;
  /** Always "static": this result did not come from the live API. */
  provenance: "static";
  /** The URL it was read from, so the UI can show where the numbers came from. */
  url: string;
}

/**
 * Load `/replay.json`, the frozen v1 result committed with the build.
 *
 * This is what the page shows when the backend cannot be reached: a real, previously
 * computed run labelled Replay, never an invented one. It is not a substitute for a
 * live run, and the caller must keep the Replay badge visible.
 */
export async function loadStaticReplay(signal?: AbortSignal): Promise<StaticReplay> {
  let response: Response;
  try {
    response = await fetch(STATIC_REPLAY_URL, {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      ...(signal === undefined ? {} : { signal }),
    });
  } catch {
    throw new SolarClerkError("NETWORK", "Cannot reach the API or the bundled replay.", {});
  }
  if (!response.ok) {
    throw new SolarClerkError("UNAVAILABLE", `The bundled replay answered HTTP ${response.status}.`, {
      status: response.status,
    });
  }
  const parsed = await readJson(response);
  return { result: assertRunResult(parsed), provenance: "static", url: STATIC_REPLAY_URL };
}

/**
 * Run against the API, and fall back to the bundled replay only when nothing answered.
 *
 * A contract error is the backend answering, so it is raised: showing a different run
 * in place of a validation failure would tell the user something untrue.
 */
export async function submitRunOrReplay(
  body: RunRequest,
  options: { idempotencyKey?: string; signal?: AbortSignal } = {},
): Promise<{ result: RunResult; provenance: "api" | "static"; url: string }> {
  try {
    const result = await submitRun(body, options);
    return { result, provenance: "api", url: `${API_BASE_URL}/v1/runs` };
  } catch (error) {
    if (!isUnreachable(error)) throw error;
    const fallback = await loadStaticReplay(options.signal);
    return { result: fallback.result, provenance: "static", url: fallback.url };
  }
}
