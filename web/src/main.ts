// Solar_Clerk/web/src/main.ts
// npm run check            (tsc --noEmit)
/**
 * App state and wiring. This is the only module that calls the API: the views render
 * what it hands them, and it hands them only a v1 `RunResult` or the sentence that
 * says why there is none.
 *
 * Startup runs the delhi-fog preset. `submitRunOrReplay` falls back to the bundled
 * `replay.json` only when nothing answered at all, so an unreachable backend leaves a
 * real, previously computed ledger on screen with the offline banner up. A contract
 * error is the backend answering, and it is shown as an error instead of being
 * papered over with a different run.
 *
 * A custom run sends the caller's own readings with the site block below, completed
 * with the declared demo plant further down: a CSV carries generation and nothing
 * else, and this build is a demo, so the battery, the appliance load and the dust
 * scenario are declared rather than left null. The page says which values those are
 * in one line inside Data info. A live run still carries none of them, because a
 * live run has no measured day behind it and the contract has no place for them.
 *
 * Location. Nothing is asked of the browser on load. The visitor presses the location
 * button, and only then does this module call `getCurrentPosition`, resolve the
 * coordinates to a place name, and run today's forecast for that geometry as a live
 * source. Until that happens every request uses the pinned Delhi geometry exactly as
 * before, and if the live route is refused the page falls back to the demo run with
 * the reason written where the visitor can read it.
 */

import {
  API_BASE_URL,
  CONTRACT_VERSION,
  SolarClerkError,
  health,
  isUnreachable,
  listEvidence,
  pollImport,
  startImport,
  submitRun,
  submitRunOrReplay,
} from "./contracts";
import type {
  BatteryBlock,
  CustomRunRequest,
  EvidenceItem,
  LiveRunRequest,
  LoadBlock,
  PresetId,
  PresetRunRequest,
  ReadingRow,
  RefusalReason,
  RunRequest,
  RunResult,
  SiteBlock,
  SoilBlock,
} from "./contracts";
import { mountInputWhy } from "./view_input_why";
import type { InputEvent, SiteRatings } from "./view_input_why";
import { mountActions, actionLabel } from "./view_actions";

/**
 * The site block a custom run uses. Geometry and the SAPM case come from the locked
 * delhi-fog preset in `data/presets.json`; the DC and AC ratings are the user's own,
 * from the Start panel. Nothing else is borrowed: battery, load and soil go as null.
 * Once the visitor grants a location, `located` replaces the pinned geometry.
 */
const SITE_PROFILE = {
  lat: 28.61,
  lon: 77.21,
  alt_m: 217,
  tilt_deg: 25,
  az_north_deg: 180,
  mount: "open_rack_glass_polymer",
  gamma_c: -0.0047,
  inverter_eff: 0.96,
} as const;

/** The sentence the page ships with: the pinned Delhi demo geometry. */
const DEFAULT_PROFILE_SENTENCE =
  "Your own readings run on this site: 28.61 N, 77.21 E, 217 m, 25 tilt, 180 azimuth, " +
  "open-rack glass/polymer, and the DC and AC ratings you set.";

/**
 * The declared demo plant a readings-only run is completed with.
 *
 * A CSV carries generation and nothing else: no battery, no appliance load and no
 * soiling record. Left null, the contract is honest and every panel that needs one
 * says it has nothing, which is the right answer for a real owner's first upload but
 * a dead end on a demo page: the action came out NEEDS_INPUT and the Tonight, wash
 * and shift panels stayed empty. So the readings-only path is completed with the same
 * declared values the delhi-fog preset runs on, and the page names them in one line
 * inside Data info.
 */
const DEMO_BATTERY: BatteryBlock = {
  capacity_kwh: 7,
  soc_pct: 90,
  floor_pct: 20,
  warn_pct: 30,
  charge_kw: 2,
  discharge_kw: 2,
  eta_charge: 0.95,
  eta_discharge: 0.95,
  grid_charge_allowed: true,
};

/** A house with a morning start, a midday plateau and an evening peak, in kWh per hour. */
const DEMO_LOAD: LoadBlock = {
  base_hour_kwh: [
    0.2, 0.2, 0.2, 0.2, 0.2, 0.2, 0.3, 0.5, 0.4, 0.3, 0.3, 0.4,
    0.5, 0.5, 0.4, 0.4, 0.5, 0.6, 0.7, 0.8, 0.7, 0.5, 0.4, 0.3,
  ],
  flex: {
    kw: 1.5,
    duration_h: 1,
    earliest_start_hour: 8,
    end_by_hour: 17,
    baseline_start_hour: 19,
  },
};

/** What a wash is quoted at in the demo, in rupees. */
const DEMO_WASH_COST_INR = 150;

/** The demo dust scenario's rate and cap, as the preset declares them. */
const DEMO_SOIL_RATE_PER_DAY = 0.002;
const DEMO_SOIL_CAP = 0.1;

/** A free reverse geocoder that answers with CORS headers, so a browser may call it. */
const GEOCODE_URL = "https://api.bigdatacloud.net/data/reverse-geocode-client";
/** Open-Meteo's own elevation for a coordinate, used when the browser gives none. */
const ELEVATION_URL = "https://api.open-meteo.com/v1/elevation";
const LOCATION_TIMEOUT_MS = 12_000;
const LOOKUP_TIMEOUT_MS = 6_000;

interface LocatedSite {
  lat: number;
  lon: number;
  /** Metres: the browser's altitude first, the provider's elevation second. */
  alt_m: number | null;
  /** Null when the reverse lookup failed; the page then shows coordinates only. */
  place: string | null;
}

/** The visitor's own site, or null until they grant a location. */
let located: LocatedSite | null = null;

interface AppState {
  result: RunResult | null;
  provenance: "api" | "static" | null;
  /** The request that produced the current result, so a re-run repeats the same input. */
  request: RunRequest | null;
  preset: PresetId | null;
  rows: ReadingRow[] | null;
  reviewedImportId: string | null;
  /** What the rows in use are, for the line that reports the run: an upload or the recording. */
  rowsLabel: string;
  evidence: EvidenceItem[];
  evidenceAvailable: boolean;
  busy: boolean;
}

const state: AppState = {
  result: null,
  provenance: null,
  request: null,
  preset: null,
  rows: null,
  reviewedImportId: null,
  rowsLabel: "your own readings",
  evidence: [],
  evidenceAvailable: false,
  busy: false,
};

/**
 * Which deployment this build talks to. The one refusal that names the AWS Free Plan
 * is only true for the public Lambda; a backend on this machine can be told apart by
 * its address, and says something else instead of borrowing that sentence.
 */
const CLOUD_DEPLOYMENT: "cloud" | "local" = API_BASE_URL.includes("execute-api.") ? "cloud" : "local";

const offlineBanner = document.getElementById("offline-banner");
const offlineDetail = document.getElementById("offline-detail");
const offlineRetry = document.getElementById("offline-retry");

/** The location button and its one line of feedback; the markup belongs to the view. */
const useLocationButton = document.getElementById("use-location");
const locationStatus = document.getElementById("location-status");
/** Either element may carry the site sentence: the span inside it, or the paragraph. */
const siteProfile =
  document.getElementById("site-profile-text") ?? document.getElementById("site-profile");

const inputView = mountInputWhy({
  onEvent: (event: InputEvent): void => {
    void handleInput(event);
  },
});

const actionView = mountActions({
  onCopyBrief: (): void => {
    void copyBrief();
  },
  onSaveReceipt: (): void => {
    void saveReceipt();
  },
  onPrint: (): void => {
    window.print();
  },
});

// --------------------------------------------------------------------------- //
// Requests
// --------------------------------------------------------------------------- //

function presetRequest(preset: PresetId): PresetRunRequest {
  return {
    v: CONTRACT_VERSION,
    source: { kind: "preset", preset_id: preset },
    save_evidence: false,
    tariff_inr_kwh: inputView.tariff(),
  };
}

function siteBlock(ratings: SiteRatings): SiteBlock {
  return siteBlockFor(ratings, located);
}

/** The site block for a custom run: the pinned demo geometry until a location lands. */
function siteBlockFor(ratings: SiteRatings, site: LocatedSite | null): SiteBlock {
  return {
    lat: site === null ? SITE_PROFILE.lat : site.lat,
    lon: site === null ? SITE_PROFILE.lon : site.lon,
    alt_m: site === null ? SITE_PROFILE.alt_m : site.alt_m,
    tilt_deg: SITE_PROFILE.tilt_deg,
    az_north_deg: SITE_PROFILE.az_north_deg,
    dc_kwp: ratings.dc_kwp,
    ac_kw: ratings.ac_kw,
    mount: SITE_PROFILE.mount,
    gamma_c: SITE_PROFILE.gamma_c,
    inverter_eff: SITE_PROFILE.inverter_eff,
  };
}

/** A live run: the caller's geometry and today's forecast, with no readings behind it. */
function liveRequest(ratings: SiteRatings, site: LocatedSite): LiveRunRequest {
  return {
    v: CONTRACT_VERSION,
    source: { kind: "live", site: siteBlockFor(ratings, site) },
    save_evidence: false,
    tariff_inr_kwh: inputView.tariff(),
  };
}

/** One local calendar day shifted by whole days, as YYYY-MM-DD. */
function shiftDay(isoDate: string, days: number): string {
  const base = new Date(`${isoDate}T00:00:00Z`);
  base.setUTCDate(base.getUTCDate() + days);
  return base.toISOString().slice(0, 10);
}

/**
 * The dust scenario a readings-only run carries: a linear dry-day rate counted from a
 * clean two days before its first row. Anchored to the rows rather than to a fixed
 * date, so a visitor's own week reads as a week of dust, not three years of it.
 */
function demoSoil(rows: ReadingRow[]): SoilBlock | null {
  const first = rows[0];
  if (first === undefined) return null;
  return {
    mode: "static",
    known_clean_at: `${shiftDay(first.date, -2)}T08:00:00+05:30`,
    rate_per_day: DEMO_SOIL_RATE_PER_DAY,
    cap: DEMO_SOIL_CAP,
    rain_mm: 3,
    rain_probability_pct: 60,
  };
}

/** True when the request is the readings-only path the declared demo plant completes. */
function usesDeclaredDemo(request: RunRequest | null): boolean {
  if (request === null) return false;
  return request.source.kind === "csv" || request.source.kind === "reviewed_import";
}

function customRequest(rows: ReadingRow[], importId: string | null): CustomRunRequest {
  const ratings = inputView.ratings();
  return {
    v: CONTRACT_VERSION,
    source:
      importId === null
        ? { kind: "csv", rows }
        : { kind: "reviewed_import", import_id: importId, rows },
    site: siteBlock(ratings),
    battery: DEMO_BATTERY,
    load: DEMO_LOAD,
    soil: demoSoil(rows),
    tariff_inr_kwh: inputView.tariff(),
    wash_cost_inr: DEMO_WASH_COST_INR,
    save_evidence: false,
  };
}

// --------------------------------------------------------------------------- //
// Rendering
// --------------------------------------------------------------------------- //

function setBusy(busy: boolean): void {
  state.busy = busy;
  inputView.setBusy(busy);
}

function saveAvailability(): { available: boolean; reason: string } {
  if (state.request === null) return { available: false, reason: "no run yet" };
  if (state.provenance !== "api") return { available: false, reason: "offline replay" };
  if (!state.evidenceAvailable) return { available: false, reason: "no evidence store" };
  return { available: true, reason: "Save receipt" };
}

function paint(result: RunResult | null, provenance: "api" | "static" | null): void {
  inputView.renderProvenance(result, provenance, state.preset, usesDeclaredDemo(state.request));
  inputView.renderWhy(result);
  actionView.render(result, provenance);
  const save = saveAvailability();
  actionView.setSaveAvailable(save.available, save.reason);
}

function showOffline(show: boolean, result: RunResult | null): void {
  if (offlineBanner === null) return;
  offlineBanner.hidden = !show;
  if (show && offlineDetail !== null && result !== null) {
    offlineDetail.textContent = `The API could not be reached, so this is the result saved from ${friendlyClock(result.as_of)}. It is real engine output, not a live run. This static preview carries only the Delhi fog replay; run the local backend to switch presets or upload readings, then press Try the API again.`;
  }
}

/** The clock on the wire is RFC 3339 with an offset; a reader wants the wall time. */
function friendlyClock(value: string): string {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return `${new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(parsed)} IST`;
}

function describeError(error: unknown): string {
  if (error instanceof SolarClerkError) {
    const field = error.field === null ? "" : ` (${error.field})`;
    return `${error.code}${field}: ${error.message}`;
  }
  return error instanceof Error ? error.message : "Something went wrong.";
}

// --------------------------------------------------------------------------- //
// Evidence
// --------------------------------------------------------------------------- //

async function refreshEvidence(): Promise<void> {
  if (state.provenance !== "api" || !state.evidenceAvailable) {
    actionView.renderEvidence([]);
    return;
  }
  try {
    const items = await listEvidence();
    state.evidence = items;
    actionView.renderEvidence(items);
  } catch (error) {
    if (isUnreachable(error)) {
      actionView.renderEvidence([]);
      return;
    }
    actionView.renderEvidence([]);
    actionView.setStatus(`Receipts could not be listed: ${describeError(error)}`, "warn");
  }
}

async function saveReceipt(): Promise<void> {
  if (state.request === null || state.provenance !== "api") return;
  actionView.setStatus("Saving a receipt for this run.", "idle");
  try {
    const withReceipt: RunRequest = { ...state.request, save_evidence: true };
    const result = await submitRun(withReceipt);
    state.result = result;
    paint(result, "api");
    const status = result.evidence.status;
    if (status === "saved") {
      actionView.setStatus(
        `Receipt saved for ${result.run_id}${result.evidence.record_id === null ? "" : ` as ${result.evidence.record_id}`}.`,
        "ok",
      );
    } else if (status === "disabled") {
      actionView.setStatus("This deployment has evidence storage switched off, so no receipt was written.", "warn");
    } else {
      actionView.setStatus("The receipt could not be stored. The run itself is unaffected.", "warn");
    }
    await refreshEvidence();
  } catch (error) {
    actionView.setStatus(`The receipt was not saved: ${describeError(error)}`, "error");
  }
}

// --------------------------------------------------------------------------- //
// Copy
// --------------------------------------------------------------------------- //

async function copyBrief(): Promise<void> {
  if (state.result === null) return;
  const body = `${state.result.brief.en}\n\n${state.result.brief.hi}`;
  try {
    await navigator.clipboard.writeText(body);
    actionView.setStatus("Both languages copied to the clipboard.", "ok");
  } catch {
    actionView.setStatus(
      "This browser refused clipboard access. Select the two sentences above and copy them by hand.",
      "warn",
    );
  }
}

// --------------------------------------------------------------------------- //
// Location: the visitor's own site, resolved on a click and never on load
// --------------------------------------------------------------------------- //

function setLocationStatus(message: string, tone: "idle" | "ok" | "warn"): void {
  if (locationStatus === null) return;
  locationStatus.textContent = message;
  locationStatus.dataset["tone"] = tone;
}

function describePositionError(error: GeolocationPositionError): string {
  if (error.code === error.PERMISSION_DENIED) {
    return "Location was not shared, so the page keeps the Delhi demo site.";
  }
  if (error.code === error.POSITION_UNAVAILABLE) {
    return "The browser could not fix a position, so the page keeps the Delhi demo site.";
  }
  return "The location request timed out, so the page keeps the Delhi demo site.";
}

/** One position fix, asked for only when the visitor presses the button. */
function currentPosition(): Promise<GeolocationPosition> {
  return new Promise((resolve, reject) => {
    try {
      navigator.geolocation.getCurrentPosition(
        resolve,
        (error) => {
          reject(new Error(describePositionError(error)));
        },
        { enableHighAccuracy: false, timeout: LOCATION_TIMEOUT_MS, maximumAge: 300_000 },
      );
    } catch {
      reject(new Error("This browser does not offer a location."));
    }
  });
}

/** A JSON GET with a deadline, because a slow lookup must not hold the page. */
async function fetchJsonObject(url: string): Promise<Record<string, unknown> | null> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => {
    controller.abort();
  }, LOOKUP_TIMEOUT_MS);
  try {
    const response = await fetch(url, {
      signal: controller.signal,
      headers: { Accept: "application/json" },
    });
    if (!response.ok) return null;
    const body: unknown = await response.json();
    return typeof body === "object" && body !== null ? (body as Record<string, unknown>) : null;
  } catch {
    return null;
  } finally {
    window.clearTimeout(timer);
  }
}

/** City or district, then state, then country. Never a made-up name. */
function placeFrom(answer: Record<string, unknown>): string | null {
  const parts: string[] = [];
  const add = (value: unknown): void => {
    if (typeof value !== "string") return;
    const trimmed = value.trim();
    if (trimmed === "" || parts.includes(trimmed)) return;
    parts.push(trimmed);
  };
  // Locality first: a town inside a district is a truer answer than the district seat.
  add(answer["locality"]);
  add(answer["city"]);
  add(answer["principalSubdivision"]);
  add(answer["countryName"]);
  return parts.length === 0 ? null : parts.join(", ");
}

function elevationFrom(answer: Record<string, unknown> | null): number | null {
  if (answer === null) return null;
  const values = answer["elevation"];
  if (!Array.isArray(values) || values.length === 0) return null;
  const first: unknown = values[0];
  return typeof first === "number" && Number.isFinite(first) ? first : null;
}

function formatLat(lat: number): string {
  return `${Math.abs(lat).toFixed(2)} ${lat < 0 ? "S" : "N"}`;
}

function formatLon(lon: number): string {
  return `${Math.abs(lon).toFixed(2)} ${lon < 0 ? "W" : "E"}`;
}

/** The site sentence above the Start panel, from the resolved place. */
function renderSiteProfile(): void {
  if (siteProfile === null) return;
  if (located === null) {
    siteProfile.textContent = DEFAULT_PROFILE_SENTENCE;
    return;
  }
  const place = located.place === null ? "" : `${located.place} `;
  const altitude = located.alt_m === null ? "" : `, ${Math.round(located.alt_m)} m`;
  siteProfile.textContent =
    `Your readings run on this site: ${place}(${formatLat(located.lat)}, ` +
    `${formatLon(located.lon)}${altitude}), ${SITE_PROFILE.tilt_deg} tilt, ` +
    `${SITE_PROFILE.az_north_deg} azimuth, open-rack glass/polymer, and the DC and AC ` +
    "ratings you set.";
}

function siteName(site: LocatedSite): string {
  return site.place === null ? "your coordinates" : site.place;
}

/**
 * Run today's forecast for the resolved site.
 *
 * The deployed backend may not carry the live route yet, so a refusal or an
 * unreachable API falls back to the demo run and says why in one line. The
 * coordinates are kept, so a CSV upload after a fallback still runs on the real site.
 */
async function runLive(site: LocatedSite): Promise<void> {
  if (state.busy) return;
  setBusy(true);
  const name = siteName(site);
  const request = liveRequest(inputView.ratings(), site);
  inputView.setStatus(`Running today's forecast for ${name}.`, "idle");
  let result: RunResult | null = null;
  let fallback: string | null = null;
  try {
    result = await submitRun(request);
  } catch (error) {
    fallback = isUnreachable(error)
      ? "The API could not be reached"
      : "The API does not accept a live run yet";
  } finally {
    setBusy(false);
  }
  if (result === null) {
    // Nothing was accepted, so the page shows the demo run and says why, once.
    if (siteProfile !== null) siteProfile.textContent = DEFAULT_PROFILE_SENTENCE;
    setLocationStatus(
      `${fallback ?? "The live run did not answer"}, so this is the Delhi demo run ` +
        `instead of today's sky for ${name}. Upload your readings as CSV to run them ` +
        "on this site.",
      "warn",
    );
    runPreset("delhi-fog");
    return;
  }
  state.result = result;
  state.provenance = "api";
  state.request = request;
  state.preset = null;
  state.rows = null;
  state.reviewedImportId = null;
  paint(result, "api");
  showOffline(false, result);
  inputView.noteSourceInUse(`today's forecast for ${name}`);
  inputView.setStatus(
    `Ran today's forecast for ${name}. Weather is live; there are no meter readings ` +
      `behind it yet, so this is a plan for the sky above the site, not a measured day. ` +
      `Action: ${actionLabel(result.action.code)}.`,
    "ok",
  );
  setLocationStatus(
    `Live run for ${name}: today's forecast, no measured readings behind it.`,
    "ok",
  );
  await refreshEvidence();
}

/** The whole click: one fix, one place name, one live run. */
async function locateAndRun(): Promise<void> {
  if (state.busy) return;
  setLocationStatus("Asking the browser for your location.", "idle");
  let position: GeolocationPosition;
  try {
    position = await currentPosition();
  } catch (error) {
    setLocationStatus(
      error instanceof Error
        ? error.message
        : "Location was not shared, so the page keeps the Delhi demo site.",
      "warn",
    );
    return;
  }
  const { latitude, longitude, altitude } = position.coords;
  if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) {
    setLocationStatus(
      "The browser returned no usable coordinates, so the page keeps the Delhi demo site.",
      "warn",
    );
    return;
  }
  setLocationStatus(
    `Location fixed at ${formatLat(latitude)}, ${formatLon(longitude)}. Looking up the place name.`,
    "idle",
  );
  const browserAltitude = altitude !== null && Number.isFinite(altitude) ? altitude : null;
  const coords = `latitude=${latitude.toFixed(4)}&longitude=${longitude.toFixed(4)}`;
  const [geocode, providerElevation] = await Promise.all([
    fetchJsonObject(`${GEOCODE_URL}?${coords}&localityLanguage=en`),
    browserAltitude === null
      ? fetchJsonObject(`${ELEVATION_URL}?${coords}`)
      : Promise.resolve(null),
  ]);
  const metres = browserAltitude ?? elevationFrom(providerElevation);
  located = {
    lat: latitude,
    lon: longitude,
    alt_m: metres === null ? null : Math.round(metres),
    place: geocode === null ? null : placeFrom(geocode),
  };
  renderSiteProfile();
  await runLive(located);
}

// --------------------------------------------------------------------------- //
// Running
// --------------------------------------------------------------------------- //

async function run(request: RunRequest, note: string): Promise<void> {
  if (state.busy) return;
  setBusy(true);
  inputView.setStatus(note, "idle");
  try {
    const outcome = await submitRunOrReplay(request);
    state.result = outcome.result;
    state.provenance = outcome.provenance;
    state.request = request;
    paint(outcome.result, outcome.provenance);
    showOffline(outcome.provenance === "static", outcome.result);
    if (outcome.provenance === "api") {
      const source =
        request.source.kind === "preset"
          ? `preset ${request.source.preset_id}`
          : request.source.kind === "live"
            ? "today's forecast for your site"
            : state.rowsLabel;
      inputView.setStatus(
        `Ran ${source}. Action: ${actionLabel(outcome.result.action.code)}, clock ${friendlyClock(outcome.result.as_of)}.`,
        "ok",
      );
      await refreshEvidence();
    } else {
      inputView.setStatus(
        `The API did not answer, so this is the saved result from ${friendlyClock(outcome.result.as_of)}. It is real engine output, not a live run. This static preview carries only the Delhi fog replay; run the local backend to switch presets or upload readings.`,
        "warn",
      );
    }
  } catch (error) {
    inputView.setStatus(describeError(error), "error");
    if (state.result === null) paint(null, null);
  } finally {
    setBusy(false);
    const save = saveAvailability();
    actionView.setSaveAvailable(save.available, save.reason);
  }
}

function runPreset(preset: PresetId): void {
  state.preset = preset;
  state.rows = null;
  state.reviewedImportId = null;
  inputView.noteSourceInUse(`the ${preset} preset`);
  void run(presetRequest(preset), `Running the ${preset} preset.`);
}

// --------------------------------------------------------------------------- //
// Screenshot import
// --------------------------------------------------------------------------- //

async function submitImport(dataB64: string, mime: "image/jpeg", byteSize: number): Promise<void> {
  if (state.busy) return;
  setBusy(true);
  const ratings = inputView.ratings();
  inputView.setImport({
    kind: "pending",
    note: `Uploading ${Math.round(byteSize / 1024)} KB for extraction.`,
  });
  try {
    const accepted = await startImport({
      v: CONTRACT_VERSION,
      mime,
      data_b64: dataB64,
      consent: true,
      site_ratings: { dc_kwp: ratings.dc_kwp, ac_kw: ratings.ac_kw },
    });
    inputView.setImport({ kind: "pending", note: "Reading the table. This can take a few seconds." });
    const status = await pollImport(accepted.import_id, {
      onStatus: (current) => {
        if (current.status === "PENDING") {
          inputView.setImport({ kind: "pending", note: "Still reading the table." });
        }
      },
    });
    if (status.status === "REVIEW_REQUIRED") {
      inputView.setImport({ kind: "review", importId: status.import_id, rows: status.rows });
    } else if (status.status === "REFUSED") {
      const reason: RefusalReason = status.reason ?? "INVALID_SCHEMA";
      inputView.setImport({ kind: "refused", reason, deployment: CLOUD_DEPLOYMENT });
    } else {
      inputView.setImport({
        kind: "error",
        message: "The extraction is still pending. Try again, or type the rows as CSV.",
      });
    }
  } catch (error) {
    if (error instanceof SolarClerkError && error.code === "LIMIT") {
      // A spent AI budget answers 429 before any job exists, so it is shown with the
      // same refusal wording as a refused job rather than as a broken upload.
      inputView.setImport({ kind: "refused", reason: "LIMIT", deployment: CLOUD_DEPLOYMENT });
    } else {
      inputView.setImport({ kind: "error", message: describeError(error) });
    }
  } finally {
    setBusy(false);
  }
}

// --------------------------------------------------------------------------- //
// Input events
// --------------------------------------------------------------------------- //

async function handleInput(event: InputEvent): Promise<void> {
  switch (event.kind) {
    case "preset":
      runPreset(event.preset);
      return;
    case "tariff": {
      if (state.request === null) return;
      if (state.request.source.kind === "live" && located !== null) {
        void runLive(located);
        return;
      }
      if (state.preset !== null) {
        void run(presetRequest(state.preset), "Re-running with the new numbers.");
        return;
      }
      if (state.rows !== null) {
        void run(customRequest(state.rows, state.reviewedImportId), "Re-running your readings with the new numbers.");
      }
      return;
    }
    case "csv": {
      state.preset = null;
      state.rows = event.rows;
      state.reviewedImportId = null;
      state.rowsLabel = event.label;
      await run(customRequest(event.rows, null), `Running ${event.label}.`);
      return;
    }
    case "import-submit":
      await submitImport(event.dataB64, event.mime, event.byteSize);
      return;
    case "import-reviewed": {
      state.preset = null;
      state.rows = event.rows;
      state.reviewedImportId = event.importId;
      state.rowsLabel = "the reviewed screenshot rows";
      inputView.noteSourceInUse("the reviewed screenshot rows");
      await run(customRequest(event.rows, event.importId), "Running the reviewed rows.");
      return;
    }
    case "recorded-confirm": {
      // The recording runs as an ordinary CSV run: no import id, so nothing about it
      // depends on the import path that refused the upload.
      state.preset = null;
      state.rows = event.rows;
      state.reviewedImportId = null;
      state.rowsLabel = "the recorded extraction rows";
      inputView.noteSourceInUse("the recorded extraction");
      await run(customRequest(event.rows, null), "Running the recorded extraction rows as a CSV run.");
      return;
    }
    case "import-reset":
      runPreset("delhi-fog");
      return;
  }
}

// --------------------------------------------------------------------------- //
// Startup
// --------------------------------------------------------------------------- //

async function bootstrap(): Promise<void> {
  paint(null, null);
  actionView.renderEvidence([]);
  try {
    const status = await health();
    state.evidenceAvailable = status.evidence_enabled;
  } catch {
    state.evidenceAvailable = false;
  }
  runPreset("delhi-fog");
}

offlineRetry?.addEventListener("click", () => {
  const request = state.request;
  if (request === null) {
    runPreset("delhi-fog");
    return;
  }
  if (request.source.kind === "live" && located !== null) {
    void runLive(located);
    return;
  }
  void run(request, "Trying the API again.");
});

useLocationButton?.addEventListener("click", () => {
  void locateAndRun();
});

void bootstrap();

