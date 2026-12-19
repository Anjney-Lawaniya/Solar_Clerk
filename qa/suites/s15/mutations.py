"""The mutations: small, semantically meaningful breaks of shipped code.

Each entry is one line-level change that a careful reviewer would call a bug, not a
typo: a flipped comparison, a dropped clamp, a changed unit, a removed guard, two
status values swapped, an off-by-one horizon, a bound widened. Nothing here is a
syntax error, because a syntax error proves nothing about the tests.

`anchor` must appear exactly once in the file. The runner checks that before it applies
anything and reports an anchor that has moved as its own result rather than silently
doing nothing, so a refactor in shipped code cannot turn a mutation into a no-op that
looks like a survivor.

The `why` field is the sentence that goes in the report when a mutation survives: what
a real user would see if this bug shipped and no test noticed.
"""

from __future__ import annotations

MUTATIONS = [
    # --- the 72-hour horizon and the stress path ------------------------------
    {"id": "planner_horizon_71", "file": "backend/planner.py",
     "anchor": "FORECAST_HOURS = 72", "replace": "FORECAST_HOURS = 71",
     "label": "off-by-one horizon",
     "why": "the plan would stop one hour short of the outage window it is planning for"},
    {"id": "planner_low_sun_085", "file": "backend/planner.py",
     "anchor": "LOW_SUN_FACTOR = 0.75", "replace": "LOW_SUN_FACTOR = 0.85",
     "label": "stress path weakened",
     "why": "a dull day would look brighter than it is, and the pre-charge target would be "
            "set too low for the evening it is meant to cover"},
    {"id": "planner_outage_start_19", "file": "backend/planner.py",
     "anchor": "OUTAGE_START_HOUR = 18", "replace": "OUTAGE_START_HOUR = 19",
     "label": "outage window moved",
     "why": "the evening block would start an hour late, so the plan would miss the first "
            "hour of the outage"},
    {"id": "planner_outage_end_7", "file": "backend/planner.py",
     "anchor": "OUTAGE_END_HOUR = 6", "replace": "OUTAGE_END_HOUR = 7",
     "label": "outage window extended",
     "why": "the block would claim an hour of grid the house actually has"},
    {"id": "planner_rain_probability_50", "file": "backend/planner.py",
     "anchor": "RAIN_PROBABILITY_MIN_PCT = 60.0", "replace": "RAIN_PROBABILITY_MIN_PCT = 50.0",
     "label": "threshold moved",
     "why": "a wash would be postponed on a forecast that is less likely to rain"},
    {"id": "planner_soc_tolerance_half", "file": "backend/planner.py",
     "anchor": "SOC_MATCH_TOLERANCE_PCT = 1.0", "replace": "SOC_MATCH_TOLERANCE_PCT = 0.5",
     "label": "tolerance tightened",
     "why": "a plan that matches the measured state within the documented tolerance would "
            "be reported as a mismatch"},
    {"id": "planner_drop_upper_clamp", "file": "backend/planner.py",
     "anchor": "return min(100.0, max(0.0, value))", "replace": "return max(0.0, value)",
     "label": "clamp removed",
     "why": "state of charge could be reported above 100% and the chart would leave its axis"},
    {"id": "planner_floor_warn_guard", "file": "backend/planner.py",
     "anchor": "if self.floor_pct > self.warn_pct:", "replace": "if self.floor_pct >= self.warn_pct:",
     "label": "guard boundary flipped",
     "why": "a battery whose floor equals its warning line would be refused as malformed"},
    {"id": "planner_reserve_guard_flip", "file": "backend/planner.py",
     "anchor": "if reserve_cross_at is None and b_next < b_warn - FLOAT_SLACK:",
     "replace": "if reserve_cross_at is None and b_next <= b_warn - FLOAT_SLACK:",
     "label": "comparison flipped",
     "why": "the reserve crossing would be stamped at a different hour than the one the "
            "battery actually crosses"},
    {"id": "planner_target_tie_break", "file": "backend/planner.py",
     "anchor": "or low_target > nominal.target_pct:", "replace": "or low_target >= nominal.target_pct:",
     "label": "tie-break flipped",
     "why": "on an equal target the low-sun note would claim the target, changing what the "
            "user is told set it"},
    {"id": "planner_shift_window_guard", "file": "backend/planner.py",
     "anchor": "if earliest + duration_h > end_by:", "replace": "if earliest + duration_h >= end_by:",
     "label": "window guard off by one",
     "why": "an appliance that exactly fits its window would be refused, and no shift advice "
            "would be given"},
    {"id": "planner_low_sun_guard", "file": "backend/planner.py",
     "anchor": "if not 0.0 < low_sun_factor <= 1.0:", "replace": "if not 0.0 < low_sun_factor < 1.0:",
     "label": "guard narrowed",
     "why": "a stress factor above 1 would be accepted and the low path could exceed nominal"},

    # --- physics -------------------------------------------------------------
    {"id": "physics_gamma", "file": "backend/solar_pv.py",
     "anchor": "DEFAULT_GAMMA_C = -0.0047", "replace": "DEFAULT_GAMMA_C = -0.0045",
     "label": "temperature coefficient changed",
     "why": "every modelled kWh would shift by a fraction of a percent and the residual "
            "would absorb it silently"},
    {"id": "physics_reference_temp", "file": "backend/solar_pv.py",
     "anchor": "REFERENCE_CELL_TEMP_C = 25.0", "replace": "REFERENCE_CELL_TEMP_C = 20.0",
     "label": "reference temperature changed",
     "why": "the cell-temperature correction would be computed against the wrong reference, "
            "biasing every clear-sky estimate"},
    {"id": "physics_albedo", "file": "backend/solar_pv.py",
     "anchor": "GROUND_ALBEDO = 0.20", "replace": "GROUND_ALBEDO = 0.25",
     "label": "albedo changed",
     "why": "plane-of-array irradiance would be overstated on every tilted array"},
    {"id": "physics_model_rev", "file": "backend/solar_pv.py",
     "anchor": 'MODEL_REV = "noaa-haurwitz-erbs-sapm-static:v1"',
     "replace": 'MODEL_REV = "noaa-haurwitz-erbs-sapm-static:v2"',
     "label": "engine tag changed",
     "why": "every saved receipt would name an engine revision that does not exist"},

    # --- attribution and soiling --------------------------------------------
    {"id": "attr_rain_threshold", "file": "backend/attribution.py",
     "anchor": "HSU_RAIN_THRESHOLD_MM = 3.0", "replace": "HSU_RAIN_THRESHOLD_MM = 5.0",
     "label": "unit/threshold changed",
     "why": "a 4 mm day would no longer reset the soiling estimate, so the panel would look "
            "dirtier than the rain left it"},
    {"id": "attr_escalation_residual", "file": "backend/attribution.py",
     "anchor": "ESCALATION_RESIDUAL = 0.25", "replace": "ESCALATION_RESIDUAL = 0.30",
     "label": "escalation threshold moved",
     "why": "a real 27% shortfall would stop being escalated to the installer"},
    {"id": "attr_min_reference_days", "file": "backend/attribution.py",
     "anchor": "MIN_REFERENCE_DAYS = 14", "replace": "MIN_REFERENCE_DAYS = 10",
     "label": "minimum evidence lowered",
     "why": "a score would be published from ten reference days while the writeup claims "
            "fourteen"},
    {"id": "attr_eligibility", "file": "backend/attribution.py",
     "anchor": "ELIGIBILITY_KWH_PER_KWP = 0.5", "replace": "ELIGIBILITY_KWH_PER_KWP = 0.4",
     "label": "eligibility bound changed",
     "why": "a day with too little generation would be scored instead of excluded"},

    # --- request bounds ------------------------------------------------------
    {"id": "contract_csv_rows", "file": "backend/contract.py",
     "anchor": "CSV_MAX_ROWS = 31", "replace": "CSV_MAX_ROWS = 30",
     "label": "bound off by one",
     "why": "a month of readings plus a spare would be refused as too long"},
    {"id": "contract_import_rows", "file": "backend/contract.py",
     "anchor": "IMPORT_MAX_ROWS = 14", "replace": "IMPORT_MAX_ROWS = 13",
     "label": "bound off by one",
     "why": "a fourteen-row screenshot would be refused as too long"},
    {"id": "contract_import_bytes", "file": "backend/contract.py",
     "anchor": "IMPORT_MAX_BYTES = 1024 * 1024", "replace": "IMPORT_MAX_BYTES = 1024 * 512",
     "label": "size bound halved",
     "why": "a 700 KB phone screenshot would be refused although the page promises 1 MiB"},
    {"id": "contract_ac_cap_hours", "file": "backend/contract.py",
     "anchor": "PHYSICAL_AC_CAP_HOURS = 24", "replace": "PHYSICAL_AC_CAP_HOURS = 25",
     "label": "physical bound widened",
     "why": "a row claiming more than 24 hours of output in a day would be accepted"},
    {"id": "contract_max_kwp", "file": "backend/contract.py",
     "anchor": "MAX_KWP = 100.0", "replace": "MAX_KWP = 1000.0",
     "label": "bound widened tenfold",
     "why": "a typo of 300 kWp would be accepted and every figure would be nonsense"},

    # --- status mapping and evidence ----------------------------------------
    {"id": "api_limit_status", "file": "backend/api.py",
     "anchor": '"LIMIT": 429', "replace": '"LIMIT": 400',
     "label": "two statuses swapped",
     "why": "an exhausted AI budget would be reported as a client mistake instead of a "
            "rate limit, and the page would tell the user to fix their input"},
    {"id": "api_processing_mapping", "file": "backend/api.py",
     "anchor": 'body = dict(body, status="PENDING")',
     "replace": 'body = dict(body, status="REVIEW_REQUIRED")',
     "label": "two status values swapped",
     "why": "a job still being read would look finished, and the page would show an empty "
            "review table as if it were the answer"},
    {"id": "api_warning_order", "file": "backend/api.py",
     "anchor": '"ASSUMED_MOUNT", "SOILING_UNKNOWN"',
     "replace": '"SOILING_UNKNOWN", "ASSUMED_MOUNT"',
     "label": "documented order swapped",
     "why": "the warning order is part of the frozen wire shape and a receipt would record a "
            "different order for the same run"},
    {"id": "api_evidence_guard", "file": "backend/api.py",
     "anchor": "if not request.save_evidence or not evidence_enabled():",
     "replace": "if not request.save_evidence and not evidence_enabled():",
     "label": "boolean operator flipped",
     "why": "a run that did not ask for a receipt would try to write one, and a deployment "
            "with evidence off would write anyway"},

    # --- store bounds and deadlines -----------------------------------------
    {"id": "store_evidence_limit", "file": "backend/store.py",
     "anchor": "EVIDENCE_QUERY_LIMIT = 20", "replace": "EVIDENCE_QUERY_LIMIT = 25",
     "label": "documented cap moved",
     "why": "the twenty-receipt cap in the writeup would silently become twenty-five"},
    {"id": "store_deadline", "file": "backend/store.py",
     "anchor": "IMPORT_DEADLINE_S = 60", "replace": "IMPORT_DEADLINE_S = 90",
     "label": "deadline moved",
     "why": "a stuck extraction would be reported as still processing for thirty seconds "
            "longer than documented"},
    {"id": "store_import_ttl", "file": "backend/store.py",
     "anchor": "IMPORT_TTL_S = 15 * 60", "replace": "IMPORT_TTL_S = 30 * 60",
     "label": "unit/ttl changed",
     "why": "a staged screenshot would live twice as long as the documented fifteen minutes"},
    {"id": "store_review_bytes", "file": "backend/store.py",
     "anchor": "REVIEW_ROWS_MAX_BYTES = 2048", "replace": "REVIEW_ROWS_MAX_BYTES = 4096",
     "label": "bound doubled",
     "why": "a review row set larger than the documented compact limit would be stored and "
            "could not be re-read by the page"},

    # --- worker and gate -----------------------------------------------------
    {"id": "worker_min_remaining", "file": "backend/import_worker.py",
     "anchor": "MIN_REMAINING_MS = 4000", "replace": "MIN_REMAINING_MS = 0",
     "label": "guard removed",
     "why": "the worker would start a model call with no time left and be killed by the "
            "Lambda timeout instead of refusing cleanly"},
    {"id": "worker_status_swap", "file": "backend/import_worker.py",
     "anchor": 'store.finish_import(import_id, "REVIEW_REQUIRED", rows=result.rows)',
     "replace": 'store.finish_import(import_id, "REFUSED", rows=result.rows)',
     "label": "two status values swapped",
     "why": "a good extraction would be recorded as a refusal and the rows would never reach "
            "the review table"},
    {"id": "gate_cumulative_mode", "file": "backend/ai_gate.py",
     "anchor": 'MODES = ("interval", "cumulative", None)',
     "replace": 'MODES = ("interval", None)',
     "label": "accepted value dropped",
     "why": "a cumulative meter table would be refused as an invalid schema even though the "
            "gate supports it"},

    # --- weather -------------------------------------------------------------
    {"id": "weather_forecast_days", "file": "backend/weather.py",
     "anchor": "FORECAST_DAYS = 5", "replace": "FORECAST_DAYS = 4",
     "label": "horizon off by one",
     "why": "the last day of the 72-hour forecast would be missing from the provider request"},
    {"id": "weather_timeout", "file": "backend/weather.py",
     "anchor": "DEFAULT_TIMEOUT_S = 8.0", "replace": "DEFAULT_TIMEOUT_S = 15.0",
     "label": "timeout changed",
     "why": "two attempts at fifteen seconds each would consume the whole Lambda budget and "
            "the run would die at the gateway"},
]


CONTROLS = [
    {"id": "control_killed", "file": "backend/planner.py",
     "anchor": "    if not 0.0 < low_sun_factor <= 1.0:",
     "replace": '    raise RuntimeError("qa control: this line must be caught")\n'
                "    if not 0.0 < low_sun_factor <= 1.0:",
     "label": "control: a fatal change",
     "why": "a change that breaks every forecast must be caught by the tests; if it is not, "
            "the runner is not running them"},
    {"id": "control_survives", "file": "backend/planner.py",
     "anchor": "LOW_SUN_FACTOR = 0.75          # project stress knob, not a confidence interval",
     "replace": "LOW_SUN_FACTOR = 0.75          # project stress knob, not a confidence interval (qa)",
     "label": "control: a no-op change",
     "why": "a comment change must survive; if it is reported as killed, the runner is "
            "reporting something other than the tests' verdict"},
    {"id": "control_missing_anchor", "file": "backend/planner.py",
     "anchor": "THIS_ANCHOR_DOES_NOT_EXIST_IN_THE_FILE = True",
     "replace": "THIS_ANCHOR_DOES_NOT_EXIST_IN_THE_FILE = False",
     "label": "control: an anchor that is not there",
     "why": "an anchor that has moved must be reported as not applicable, never as a kill"},
]
