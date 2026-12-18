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
 * A custom run sends the caller's own readings with the site block below and no
 * battery, appliance or soiling model. Those blocks are nullable in the contract, and
 * sending them as null is what keeps a preset's 7 kWh battery out of a stranger's
 * ledger: the panels that need one then say so.
 */

import {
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
  CustomRunRequest,
  EvidenceItem,
  PresetId,
  PresetRunRequest,
  ReadingRow,
  RefusalReason,
  RunRequest,
  RunResult,
  SiteBlock,
} from "./contracts";
import { mountInputWhy } from "./view_input_why";
import type { InputEvent, SiteRatings } from "./view_input_why";
import { mountActions, actionLabel } from "./view_actions";

/**
 * The site block a custom run uses. Geometry and the SAPM case come from the locked
 * delhi-fog preset in `data/presets.json`; the DC and AC ratings are the user's own,
 * from the Start panel. Nothing else is borrowed: battery, load and soil go as null.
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

interface AppState {
  result: RunResult | null;
  provenance: "api" | "static" | null;
  /** The request that produced the current result, so a re-run repeats the same input. */
  request: RunRequest | null;
  preset: PresetId | null;
  rows: ReadingRow[] | null;
  reviewedImportId: string | null;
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
  evidence: [],
  evidenceAvailable: false,
  busy: false,
};

const offlineBanner = document.getElementById("offline-banner");
const offlineDetail = document.getElementById("offline-detail");
const offlineRetry = document.getElementById("offline-retry");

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
  return {
    lat: SITE_PROFILE.lat,
    lon: SITE_PROFILE.lon,
    alt_m: SITE_PROFILE.alt_m,
    tilt_deg: SITE_PROFILE.tilt_deg,
    az_north_deg: SITE_PROFILE.az_north_deg,
    dc_kwp: ratings.dc_kwp,
    ac_kw: ratings.ac_kw,
    mount: SITE_PROFILE.mount,
    gamma_c: SITE_PROFILE.gamma_c,
    inverter_eff: SITE_PROFILE.inverter_eff,
  };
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
    battery: null,
    load: null,
    soil: null,
    tariff_inr_kwh: inputView.tariff(),
    wash_cost_inr: null,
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
  inputView.renderProvenance(result, provenance, state.preset);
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
        request.source.kind === "preset" ? `preset ${request.source.preset_id}` : `your own readings`;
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
      inputView.setImport({ kind: "refused", reason });
    } else {
      inputView.setImport({
        kind: "error",
        message: "The extraction is still pending. Try again, or type the rows as CSV.",
      });
    }
  } catch (error) {
    inputView.setImport({ kind: "error", message: describeError(error) });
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
      inputView.noteSourceInUse("the reviewed screenshot rows");
      await run(customRequest(event.rows, event.importId), "Running the reviewed rows.");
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
  void run(request, "Trying the API again.");
});

void bootstrap();

