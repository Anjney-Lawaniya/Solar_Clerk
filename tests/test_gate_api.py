# Solar_Clerk/tests/test_gate_api.py
# python -m pytest tests/test_gate_api.py -q
"""Gate, store, worker and HTTP route tests for Solar Clerk (ROADMAP.md 3, 5, 8).

Run from the repository root:
    python -m pytest tests/test_gate_api.py -q
Also runs with no pytest installed:
    python tests/test_gate_api.py

Every case here is a section 8 edge case or a section 5 rule. Nothing reaches AWS
or the network: the store uses its file backend in a temporary directory, the gate
is driven by an injected model response, and the API's archive fetch is replaced.
The preset routes read the real pinned ``data/`` fixtures, so a preset regression
shows up here rather than in the demo.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import types
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import ai_gate, api, import_worker, store as store_module, weather
from backend.contract import IMPORT_MAX_BYTES
from backend.store import Store, StoreError

IST = timezone(timedelta(hours=5, minutes=30))
TODAY = date(2026, 12, 18)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 40
PNG_B64 = base64.b64encode(PNG).decode("ascii")

SITE = {"lat": 28.61, "lon": 77.21, "alt_m": 217, "tilt_deg": 25, "az_north_deg": 180,
        "dc_kwp": 3, "ac_kw": 3, "mount": "open_rack_glass_polymer",
        "gamma_c": -0.0047, "inverter_eff": 0.96}
BATTERY = {"capacity_kwh": 5, "soc_pct": 60, "floor_pct": 20, "warn_pct": 30,
           "charge_kw": 2, "discharge_kw": 2, "eta_charge": 0.95,
           "eta_discharge": 0.95, "grid_charge_allowed": True}
LOAD = {"base_hour_kwh": [0.2] * 24, "flex": None}
SOIL = {"mode": "static", "known_clean_at": "2024-01-09T08:00:00+05:30",
        "rate_per_day": 0.002, "cap": 0.1, "rain_mm": 3, "rain_probability_pct": 60}
TABLE = {"kind": "table", "unit": "kWh", "meter": "ac_generation", "mode": "interval",
         "header_text": "Daily AC Generation (kWh)",
         "rows": [{"date": "2026-12-10", "value": "12.4",
                   "source_text": "2026-12-10 12.4"},
                  {"date": "2026-12-11", "value": "11.9",
                   "source_text": "2026-12-11 11.9"}]}
LEDGER = {
    "as_of": "2024-01-14T13:00:00+05:30",
    "source": {"weather": "replay", "telemetry": "simulated"},
    "history_days": [{"date": "2024-01-13", "residual_kwh": 1.2,
                      "residual_fraction": 0.13, "reference_n": 14}],
    "backup": {"from": "2024-01-14T18:00:00+05:30",
               "until": "2024-01-15T06:00:00+05:30", "target_pct": 82},
    "wash": {"wash_at": "2024-01-15T08:00:00+05:30", "net_inr": -145.2},
    "shift": {"start": "2024-01-15T12:00:00+05:30", "end": "2024-01-15T13:00:00+05:30"},
    "action": {"code": "PRECHARGE_ADVISED", "severity": "watch"},
    "tariff_inr_kwh": 8.0,
    "warnings": ["REPLAY", "SIMULATED_TELEMETRY"],
}


class _Caught:
    value = None


@contextmanager
def raises(error_type):
    """Minimal ``pytest.raises`` stand-in so this file runs without pytest."""
    caught = _Caught()
    try:
        yield caught
    except error_type as error:
        caught.value = error
        return
    raise AssertionError(f"expected {error_type.__name__}")


@contextmanager
def local_store():
    """File backend in a temporary directory, with the AWS paths switched off."""
    names = ("STORE_LOCAL_DIR", "STORE_BACKEND", "WORKFLOW_ENABLED", "AI_ENABLED",
             "EVIDENCE_ENABLED")
    saved = {name: os.environ.get(name) for name in names}
    with tempfile.TemporaryDirectory() as directory:
        os.environ.update({"STORE_LOCAL_DIR": directory, "STORE_BACKEND": "file"})
        for name in ("WORKFLOW_ENABLED", "AI_ENABLED"):
            os.environ.pop(name, None)
        os.environ.pop("EVIDENCE_ENABLED", None)
        try:
            yield directory
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


@contextmanager
def offline():
    """Replace the two network readers with a refusal, as on a blocked laptop."""
    originals = (weather.fetch_archive, weather.fetch_forecast)

    def refuse(*args, **kwargs):
        raise weather.WeatherError("UNAVAILABLE", "offline")

    weather.fetch_archive, weather.fetch_forecast = refuse, refuse
    try:
        yield
    finally:
        weather.fetch_archive, weather.fetch_forecast = originals


def call(method, path, body=None, session=None, key=None) -> dict:
    """One request through the Lambda handler, as API Gateway would deliver it."""
    headers = {}
    if session is not None:
        headers["X-Solar-Session"] = session
    if key is not None:
        headers["Idempotency-Key"] = key
    event = {"requestContext": {"http": {"method": method, "path": path}},
             "rawPath": path, "headers": headers,
             "body": None if body is None else json.dumps(body)}
    return api.handler(event, None)


def payload(response) -> dict:
    return json.loads(response["body"])


def preset(preset_id, **extra) -> dict:
    body = {"v": 1, "source": {"kind": "preset", "preset_id": preset_id},
            "save_evidence": False, "tariff_inr_kwh": None}
    body.update(extra)
    return body


def csv_body(rows, **extra) -> dict:
    body = {"v": 1, "source": {"kind": "csv", "rows": rows}, "site": SITE,
            "battery": BATTERY, "load": LOAD, "soil": SOIL, "tariff_inr_kwh": 8,
            "wash_cost_inr": 150, "save_evidence": False}
    body.update(extra)
    return body


def gated(mutate, dc=3.0, ac=3.0):
    candidate = json.loads(json.dumps(TABLE))
    mutate(candidate)
    return ai_gate.gate_candidate(candidate, dc_kwp=dc, ac_kw=ac, today=TODAY)


def refused(callable_, reason):
    with raises(ai_gate.GateError) as caught:
        callable_()
    return caught.value.reason == reason


def model_answer(text, stop="end_turn") -> dict:
    """The Converse envelope a model returns, for the fakes below."""
    return {"stopReason": stop,
            "output": {"message": {"content": [{"text": text}]}}}


def fake_model(text, stop="end_turn"):
    return lambda prompt, max_tokens, schema=None: model_answer(text, stop)


@contextmanager
def fake_bedrock(answer, *, error=None, seen=None):
    """Stand in for boto3's bedrock-runtime; the SDK is not a test dependency."""
    seen = {} if seen is None else seen
    boto3 = types.ModuleType("boto3")
    botocore = types.ModuleType("botocore")
    config_module = types.ModuleType("botocore.config")

    class FakeConfig:
        def __init__(self, **settings):
            seen["config"] = settings

    class FakeClient:
        def converse(self, **payload):
            seen["payload"] = payload
            if error is not None:
                raise error
            return answer

    def client(name, **settings):
        seen["client"] = dict(settings, name=name)
        return FakeClient()

    boto3.client = client
    config_module.Config = FakeConfig
    botocore.config = config_module
    names = ("boto3", "botocore", "botocore.config")
    saved = {name: sys.modules.get(name) for name in names}
    sys.modules.update({"boto3": boto3, "botocore": botocore,
                        "botocore.config": config_module})
    try:
        yield seen
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def content_text(content) -> str:
    """The text an Agent call carries, whether it is a string or content blocks."""
    if isinstance(content, str):
        return content
    return "".join(str(block.get("text") or "") for block in content
                   if isinstance(block, dict))


def image_blocks(content) -> list:
    """Every image content block in one Agent call's content."""
    if isinstance(content, str):
        return []
    return [block["image"] for block in content
            if isinstance(block, dict) and isinstance(block.get("image"), dict)]


# --------------------------------------------------------------------------- #
# ai_gate: extraction gate and refusal rules
# --------------------------------------------------------------------------- #


def test_gate_reads_magic_bytes_not_the_declared_type():
    assert ai_gate.validate_image(PNG, "image/png") == "image/png"
    assert ai_gate.validate_image(JPEG, "image/jpeg") == "image/jpeg"
    assert refused(lambda: ai_gate.validate_image(PNG, "image/jpeg"), "INVALID_SCHEMA")
    assert refused(lambda: ai_gate.validate_image(b"GIF89a" + PNG, None), "INVALID_SCHEMA")
    assert refused(lambda: ai_gate.validate_image(b"", "image/png"), "INVALID_SCHEMA")


def test_gate_refuses_an_image_over_one_mebibyte():
    oversized = PNG + b"\x00" * IMPORT_MAX_BYTES
    assert refused(lambda: ai_gate.validate_image(oversized, "image/png"),
                   "INVALID_SCHEMA")


def test_gate_refuses_a_bar_chart_and_a_non_table():
    assert refused(lambda: gated(lambda c: c.update(kind="bar_chart", rows=[])),
                   "NOT_TABLE")
    assert refused(lambda: gated(lambda c: c.update(kind="unreadable", rows=[])),
                   "NOT_TABLE")
    assert refused(lambda: gated(lambda c: c.update(kind="table", rows=[])),
                   "INVALID_SCHEMA")


def test_gate_refuses_kw_wh_export_and_unclear_headers():
    for header in ("Daily AC Generation (kW)", "Daily AC Generation (Wh)",
                   "Grid export (kWh)", "Load consumption (kWh)",
                   "Daily Generation", "DC Generation (kWh)"):
        assert refused(lambda h=header: gated(lambda c: c.update(header_text=h)),
                       "UNIT_OR_METER"), header
    assert ai_gate.check_header("Daily AC Generation (kWh)") == "Daily AC Generation (kWh)"


def test_gate_refuses_bad_dates_and_a_broken_source_text():
    assert refused(lambda: gated(lambda c: c["rows"][1].update(
        date="2026-12-18", source_text="2026-12-18 11.9")), "DATE_OR_ORDER")
    assert refused(lambda: gated(lambda c: c["rows"].reverse()), "DATE_OR_ORDER")
    assert refused(lambda: gated(lambda c: c["rows"][0].update(
        date="2026-02-30", source_text="2026-02-30 12.4")), "DATE_OR_ORDER")
    assert refused(lambda: gated(lambda c: c["rows"][0].update(
        date="10/12/2026", source_text="10/12/2026 12.4")), "DATE_OR_ORDER")
    assert refused(lambda: gated(lambda c: c["rows"][0].update(
        source_text="2026-12-10 12.9")), "INVALID_SCHEMA")
    assert refused(lambda: gated(lambda c: c["rows"][0].update(value="12.4000",
                                                               source_text="2026-12-10 12.4000")),
                   "INVALID_SCHEMA")


def test_gate_accepts_the_printed_row_and_still_refuses_a_date_alone():
    """Both directions of the source_text cross-check, and the prompt that defines it.

    The model used to return a correct table and be refused because source_text held
    only the date. The prompt now asks for the whole printed row line; the gate itself
    is unchanged, so a date alone or a value alone is still refused.
    """
    ready = gated(lambda c: c["rows"][0].update(source_text="2026-12-10 12.4 kWh"))
    assert ready.status == ai_gate.REVIEW_REQUIRED and ready.reason is None
    assert ready.rows[0] == {"date": "2026-12-10", "energy_kwh": 12.4}
    assert refused(lambda: gated(lambda c: c["rows"][0].update(
        source_text="2026-12-10")), "INVALID_SCHEMA")
    assert refused(lambda: gated(lambda c: c["rows"][0].update(
        source_text="12.4")), "INVALID_SCHEMA")
    assert "source_text" in ai_gate.EXTRACTION_PROMPT
    assert '"2024-01-11 10.5"' in ai_gate.EXTRACTION_PROMPT


def test_gate_refuses_a_counter_reset_and_a_cumulative_gap():
    cumulative = {"kind": "table", "unit": "kWh", "meter": "ac_generation",
                  "mode": "cumulative", "header_text": "AC Generation meter (kWh)",
                  "rows": [{"date": "2026-12-08", "value": "100.0",
                            "source_text": "2026-12-08 100.0"},
                           {"date": "2026-12-09", "value": "110.0",
                            "source_text": "2026-12-09 110.0"},
                           {"date": "2026-12-10", "value": "121.5",
                            "source_text": "2026-12-10 121.5"}]}
    ready = ai_gate.gate_candidate(cumulative, dc_kwp=3.0, ac_kw=3.0, today=TODAY)
    assert [row["energy_kwh"] for row in ready.rows] == [10.0, 11.5]

    reset = json.loads(json.dumps(cumulative))
    reset["rows"][2].update(value="105.0", source_text="2026-12-10 105.0")
    assert refused(lambda: ai_gate.gate_candidate(reset, dc_kwp=3.0, ac_kw=3.0,
                                                  today=TODAY), "COUNTER_RESET")
    gap = json.loads(json.dumps(cumulative))
    gap["rows"][2].update(date="2026-12-12", source_text="2026-12-12 121.5")
    assert refused(lambda: ai_gate.gate_candidate(gap, dc_kwp=3.0, ac_kw=3.0,
                                                  today=TODAY), "DATE_OR_ORDER")


def test_gate_physical_cap_and_the_sanity_flag():
    # 24 x AC kW is physically impossible; 12 x DC kWp only asks a human to look.
    assert refused(lambda: gated(lambda c: c["rows"][0].update(
        value="73.0", source_text="2026-12-10 73.0")), "PHYSICAL_BOUND")
    flagged = gated(lambda c: c["rows"][0].update(value="40.0",
                                                  source_text="2026-12-10 40.0"))
    assert flagged.status == ai_gate.REVIEW_REQUIRED
    assert flagged.flags == ("MANUAL_CHECK:2026-12-10",)
    assert ai_gate.manual_flag_dates([{"date": "2026-12-10", "energy_kwh": 40.0}],
                                     3.0) == ("2026-12-10",)
    assert ai_gate.confirm_manual(flagged, accepted=True).status == ai_gate.REVIEW_REQUIRED
    assert ai_gate.confirm_manual(flagged, accepted=False).reason == "MANUAL_CHECK"
    assert refused(lambda: gated(lambda c: c.update(rows=[{"date": f"2026-12-{d:02d}",
                                                           "value": "1.0",
                                                           "source_text": f"2026-12-{d:02d} 1.0"}
                                                          for d in range(1, 16)])),
                   "INVALID_SCHEMA")


def test_gate_rejects_a_truncated_or_prose_model_answer():
    assert refused(lambda: ai_gate.parse_candidate("```json\n{}\n```"), "INVALID_SCHEMA")
    assert refused(lambda: ai_gate.parse_candidate(
        '{"kind":"table","kind":"table","unit":"kWh","meter":"ac_generation",'
        '"mode":"interval","header_text":"x","rows":[]}'), "INVALID_SCHEMA")
    truncated = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0, backend="nova",
                               today=TODAY, invoke=fake_model(json.dumps(TABLE),
                                                              stop="max_tokens"))
    assert truncated.status == ai_gate.REFUSED
    assert truncated.reason == "AI_UNAVAILABLE"
    prose = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0, backend="nova",
                            today=TODAY, invoke=fake_model("Here is the table: 12.4 kWh"))
    assert prose.reason == "INVALID_SCHEMA"
    good = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0, backend="nova",
                           today=TODAY, invoke=fake_model(json.dumps(TABLE)))
    assert good.status == ai_gate.REVIEW_REQUIRED and good.reason is None


def test_gate_template_mode_refuses_without_calling_a_model():
    os.environ.pop("AI_ENABLED", None)
    assert ai_gate.resolve_backend() == "template"
    result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                             backend="template", today=TODAY)
    assert result.status == ai_gate.REFUSED and result.reason == "AI_UNAVAILABLE"


def test_nova_extraction_sends_the_screenshot_as_an_image_block():
    """A text-only prompt to a vision model is the bug this test pins shut."""
    saved = {name: os.environ.get(name) for name in ("BEDROCK_REGION", "BEDROCK_MODEL_ID")}
    os.environ.update({"BEDROCK_REGION": "ap-south-1",
                       "BEDROCK_MODEL_ID": "apac.amazon.nova-lite-v1:0"})
    try:
        with fake_bedrock(model_answer(json.dumps(TABLE))) as seen:
            result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                     backend="nova", today=TODAY)
        assert result.status == ai_gate.REVIEW_REQUIRED
        content = seen["payload"]["messages"][0]["content"]
        assert content[0] == {"text": ai_gate.EXTRACTION_PROMPT}
        assert image_blocks(content) == [{"format": "png", "source": {"bytes": PNG}}]
        assert seen["payload"]["inferenceConfig"]["temperature"] == 0

        with fake_bedrock(model_answer(json.dumps(TABLE))) as seen:
            ai_gate.extract(JPEG, "image/jpeg", dc_kwp=3.0, ac_kw=3.0,
                            backend="nova", today=TODAY)
        assert image_blocks(seen["payload"]["messages"][0]["content"]) == [
            {"format": "jpeg", "source": {"bytes": JPEG}}]

        with fake_bedrock(model_answer(json.dumps(TABLE))) as seen:
            refused_bytes = ai_gate.extract(b"GIF89a" + PNG, None, dc_kwp=3.0, ac_kw=3.0,
                                            backend="nova", today=TODAY)
        assert refused_bytes.status == ai_gate.REFUSED
        assert refused_bytes.reason == "INVALID_SCHEMA"
        assert "payload" not in seen       # the model is never called on bad bytes
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_brief_accepts_only_allowlisted_ids_in_both_languages():
    fixed = ai_gate.build_brief(LEDGER, backend="template")
    assert fixed.style == "fixed" and fixed.en and fixed.hi
    assert "82%" in fixed.en and "82%" in fixed.hi
    picked = ai_gate.build_brief(LEDGER, backend="nova", invoke=fake_model(
        '{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED","caveat":"SCENARIO_ONLY"}'))
    assert picked.style == "nova_ids" and "82%" in picked.en
    for answer in ('{"opener":"OBSERVED_GAP","action":"WASH_QUOTE","caveat":"SCENARIO_ONLY"}',
                   '{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED","caveat":"MADE_UP"}',
                   '{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED"}',
                   "not json",
                   '{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED","caveat":"SCENARIO_ONLY","extra":1}'):
        fallback = ai_gate.build_brief(LEDGER, backend="nova", invoke=fake_model(answer))
        assert fallback.style == "fixed", answer
        assert fallback.ids["action"] == "PRECHARGE_ADVISED"
    truncated = ai_gate.build_brief(LEDGER, backend="nova", invoke=fake_model(
        '{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED","caveat":"SCENARIO_ONLY"}',
        stop="max_tokens"))
    assert truncated.style == "fixed"


# --------------------------------------------------------------------------- #
# ai_gate: the strands backend (LocalStack Plan B, no Bedrock, no SDK at test time)
# --------------------------------------------------------------------------- #


@contextmanager
def fake_strands(answer, *, error=None, seen=None):
    """Stand in for the Strands Agents SDK; the package is not a test dependency."""
    strands = types.ModuleType("strands")
    models = types.ModuleType("strands.models")
    ollama = types.ModuleType("strands.models.ollama")
    seen = {} if seen is None else seen

    class FakeOllamaModel:
        def __init__(self, host, **config):
            seen.update({"host": host, "config": config})

    class FakeAgent:
        def __init__(self, model=None, callback_handler=None):
            seen["model"] = model
            seen["callback_handler"] = callback_handler

        def __call__(self, content):
            seen["content"] = content
            seen["prompt"] = content_text(content)
            if error is not None:
                raise error
            return answer

    strands.Agent = FakeAgent
    strands.models = models
    models.ollama = ollama
    ollama.OllamaModel = FakeOllamaModel
    names = ("strands", "strands.models", "strands.models.ollama")
    saved = {name: sys.modules.get(name) for name in names}
    sys.modules.update({"strands": strands, "strands.models": models,
                        "strands.models.ollama": ollama})
    try:
        yield seen
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def test_strands_is_an_opt_in_backend_and_unknown_names_still_fall_back():
    assert ai_gate.resolve_backend("strands") == "strands"
    assert ai_gate.resolve_backend("bedrock") == "template"
    assert ai_gate.MODEL_BACKENDS == ("nova", "strands")
    os.environ["AI_ENABLED"] = "true"
    try:
        os.environ["AI_BACKEND"] = "strands"
        assert ai_gate.resolve_backend() == "strands"
        os.environ["AI_BACKEND"] = "nova"
        assert ai_gate.resolve_backend() == "nova"
        os.environ["AI_ENABLED"] = "false"
        assert ai_gate.resolve_backend() == "template"
    finally:
        os.environ.pop("AI_ENABLED", None)
        os.environ.pop("AI_BACKEND", None)


def test_strands_extraction_is_judged_by_the_same_gate():
    seen = {}
    with fake_strands(json.dumps(TABLE), seen=seen):
        result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                 backend="strands", today=TODAY)
    assert result.status == ai_gate.REVIEW_REQUIRED and result.reason is None
    assert result.backend == "strands" and result.rows
    assert seen["callback_handler"] is None      # no SDK chatter on stdout
    assert seen["config"]["temperature"] == 0 and seen["config"]["max_tokens"] == 700
    assert '"rows"' in seen["prompt"]           # the schema travels in the prompt
    with fake_strands("Here is the table: 12.4 kWh"):
        prose = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                backend="strands", today=TODAY)
    assert prose.status == ai_gate.REFUSED and prose.reason == "INVALID_SCHEMA"


def test_strands_extraction_sends_the_screenshot_as_an_image_block():
    """The Ollama path carries the real bytes too, and the brief stays text-only."""
    saved = os.environ.get("OLLAMA_MODEL")
    os.environ.pop("OLLAMA_MODEL", None)
    try:
        seen = {}
        with fake_strands(json.dumps(TABLE), seen=seen):
            result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                     backend="strands", today=TODAY)
        assert result.status == ai_gate.REVIEW_REQUIRED and result.reason is None
        content = seen["content"]
        assert isinstance(content, list) and len(content) == 2
        assert content[0]["text"].startswith(ai_gate.EXTRACTION_PROMPT)
        assert image_blocks(content) == [{"format": "png", "source": {"bytes": PNG}}]
        assert seen["config"]["model_id"] == "qwen3-vl:4b-instruct"

        with fake_strands(json.dumps(TABLE)) as seen:
            ai_gate.extract(JPEG, "image/jpeg", dc_kwp=3.0, ac_kw=3.0,
                            backend="strands", today=TODAY)
        assert image_blocks(seen["content"]) == [
            {"format": "jpeg", "source": {"bytes": JPEG}}]

        good = ('{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED",'
                '"caveat":"SCENARIO_ONLY"}')
        with fake_strands(good) as seen:
            ai_gate.build_brief(LEDGER, backend="strands")
        assert isinstance(seen["content"], str) and not image_blocks(seen["content"])
    finally:
        if saved is not None:
            os.environ["OLLAMA_MODEL"] = saved


def test_strands_unwraps_one_json_fence_without_relaxing_the_gate():
    """Ollama sometimes fences a correct object; the schema and the gate still judge it."""
    fenced = "```json\n" + json.dumps(TABLE) + "\n```"
    with fake_strands(fenced):
        result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                 backend="strands", today=TODAY)
    assert result.status == ai_gate.REVIEW_REQUIRED and result.reason is None
    wrong_header = json.loads(json.dumps(TABLE))
    wrong_header["header_text"] = "Daily AC Power (kW)"
    with fake_strands("```json\n" + json.dumps(wrong_header) + "\n```"):
        refused_unit = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                      backend="strands", today=TODAY)
    assert refused_unit.status == ai_gate.REFUSED and refused_unit.reason == "UNIT_OR_METER"
    with fake_strands("```json\nHere is the table: 12.4 kWh\n```"):
        prose = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                backend="strands", today=TODAY)
    assert prose.status == ai_gate.REFUSED and prose.reason == "INVALID_SCHEMA"
    with fake_strands("Here is the table: 12.4 kWh"):
        bare = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                               backend="strands", today=TODAY)
    assert bare.status == ai_gate.REFUSED and bare.reason == "INVALID_SCHEMA"


def test_strands_brief_picks_only_allowlisted_phrase_ids():
    good = ('{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED",'
            '"caveat":"SCENARIO_ONLY"}')
    with fake_strands(good):
        picked = ai_gate.build_brief(LEDGER, backend="strands")
    assert picked.style == "nova_ids" and "82%" in picked.en and "82%" in picked.hi
    with fake_strands(good.replace("PRECHARGE_ADVISED", "WASH_QUOTE")):
        fallback = ai_gate.build_brief(LEDGER, backend="strands")
    assert fallback.style == "fixed" and fallback.ids["action"] == "PRECHARGE_ADVISED"


def test_strands_refuses_when_the_sdk_is_not_installed():
    saved = sys.modules.get("strands")
    sys.modules["strands"] = None          # `import strands` now raises ImportError
    try:
        result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                 backend="strands", today=TODAY)
        brief = ai_gate.build_brief(LEDGER, backend="strands")
    finally:
        if saved is None:
            sys.modules.pop("strands", None)
        else:
            sys.modules["strands"] = saved
    assert result.status == ai_gate.REFUSED and result.reason == "AI_UNAVAILABLE"
    assert brief.style == "fixed" and brief.en and brief.hi


def test_strands_failures_become_section_five_reason_codes():
    with fake_strands("", error=TimeoutError("request timed out")):
        timed_out = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                    backend="strands", today=TODAY)
    assert timed_out.status == ai_gate.REFUSED and timed_out.reason == "TIMEOUT"
    with fake_strands("", error=RuntimeError("ollama is not running")):
        down = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                               backend="strands", today=TODAY)
    assert down.status == ai_gate.REFUSED and down.reason == "AI_UNAVAILABLE"


# --------------------------------------------------------------------------- #
# store.py file backend: sessions, append-once, TTL, quotas
# --------------------------------------------------------------------------- #


def test_store_evidence_appends_once_per_session():
    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)
        session, other, key = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        first = store.append_evidence(session, key, dict(LEDGER, run_id="run_01"))
        again = store.append_evidence(session, key, dict(LEDGER, run_id="run_02"))
        assert first["created"] is True and again["created"] is False
        assert again["run_id"] == "run_01"
        assert again["record_id"] == first["record_id"]
        assert [item["record_id"] for item in store.list_evidence(session)] == [
            first["record_id"]]
        assert store.list_evidence(other) == []
        assert set(store.list_evidence(session)[0]) == set(store_module.EVIDENCE_FIELDS)


def test_store_evidence_expires_and_hides_old_receipts():
    with tempfile.TemporaryDirectory() as directory:
        session, key = str(uuid.uuid4()), str(uuid.uuid4())
        Store("file", local_dir=directory).append_evidence(session, key, LEDGER,
                                                           ttl_s=1)
        later = Store("file", local_dir=directory,
                      clock=lambda: datetime.now(timezone.utc) + timedelta(seconds=5))
        assert later.list_evidence(session) == []


def test_store_import_is_session_scoped():
    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)
        session, other = str(uuid.uuid4()), str(uuid.uuid4())
        import_id = "imp_" + str(uuid.uuid4())
        created = store.create_import(session, import_id, object_key="",
                                      mime="image/png", byte_size=len(PNG))
        assert created == {"created": True, "import_id": import_id, "status": "PENDING"}
        again = store.create_import(session, import_id, object_key="", mime="image/png",
                                    byte_size=len(PNG))
        assert again["created"] is False and again["status"] == "PENDING"
        assert store.get_import(session, import_id)["status"] == "PENDING"
        with raises(StoreError) as caught:
            store.get_import(other, import_id)
        assert caught.value.code == "NOT_FOUND"
        # A second session that guesses the same id never takes the job over.
        with raises(StoreError) as stolen:
            store.create_import(other, import_id, object_key="", mime="image/png",
                                byte_size=len(PNG))
        assert stolen.value.code == "NOT_FOUND"


def test_store_import_deadline_and_ttl_are_enforced():
    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)
        session = str(uuid.uuid4())
        import_id = "imp_" + str(uuid.uuid4())
        store.create_import(session, import_id, object_key="", mime="image/png",
                            byte_size=len(PNG))
        key = store.stage_image(import_id, PNG, "image/png")
        overdue = Store("file", local_dir=directory,
                        clock=lambda: datetime.now(timezone.utc) + timedelta(seconds=65))
        claim = overdue.claim_import(import_id, key)
        assert claim.claimed is False and claim.reason == "TIMEOUT"
        assert overdue.get_import(session, import_id)["status"] == "REFUSED"
        expired = Store("file", local_dir=directory,
                        clock=lambda: datetime.now(timezone.utc) + timedelta(minutes=16))
        with raises(StoreError) as caught:
            expired.get_import(session, import_id)
        assert caught.value.code == "NOT_FOUND"


def test_store_quota_fails_closed_on_daily_and_lifetime_caps():
    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)
        assert store.reserve_ai_quota(day="2026-12-18", daily_limit=2,
                                      lifetime_limit=5)["daily_used"] == 1
        assert store.reserve_ai_quota(day="2026-12-18", daily_limit=2,
                                      lifetime_limit=5)["daily_used"] == 2
        with raises(StoreError) as daily:
            store.reserve_ai_quota(day="2026-12-18", daily_limit=2, lifetime_limit=5)
        assert daily.value.code == "LIMIT"
        with tempfile.TemporaryDirectory() as other:
            lifetime = Store("file", local_dir=other)
            lifetime.reserve_ai_quota(day="2026-12-18", daily_limit=5, lifetime_limit=2)
            lifetime.reserve_ai_quota(day="2026-12-18", daily_limit=5, lifetime_limit=2)
            with raises(StoreError) as capped:
                lifetime.reserve_ai_quota(day="2026-12-18", daily_limit=5,
                                          lifetime_limit=2)
            assert capped.value.code == "LIMIT"
            # The daily unit is handed back when the lifetime cap is the binding one.
            assert lifetime._impl.read("QUOTA#2026-12-18", "SCOPE#AI")["used"] == 2
        with raises(StoreError) as disabled:
            store.reserve_ai_quota(day="2026-12-18", daily_limit=0, lifetime_limit=5)
        assert disabled.value.code == "LIMIT"


def test_store_review_rows_are_sanitized_and_bounded():
    assert store_module.sanitize_rows([{"date": "2024-01-11", "energy_kwh": 10.5}]) == [
        {"date": "2024-01-11", "energy_kwh": 10.5}]
    with raises(StoreError) as many:
        store_module.sanitize_rows([{"date": "2024-01-11", "energy_kwh": 1.0}] * 15)
    assert many.value.code == "BAD_REQUEST"
    with raises(StoreError):
        store_module.sanitize_rows([{"date": "2024-01-11", "energy_kwh": 1.0,
                                     "source_text": "2024-01-11 1.0"}])
    with raises(StoreError):
        store_module.sanitize_rows([{"date": "11-01-2024", "energy_kwh": 1.0}])
    with raises(StoreError) as huge:
        store_module.sanitize_rows([{"date": "2024-01-11", "energy_kwh": 1.0}] * 14
                                   + [{"date": "2024-01-12", "energy_kwh": 1234.5}] * 1)
    assert huge.value.code in ("BAD_REQUEST", "TOO_LARGE")
    with raises(StoreError) as backend:
        Store("memory")
    assert backend.value.code == "BAD_REQUEST"
    with raises(StoreError) as session:
        Store("file").list_evidence("not-a-uuid")
    assert session.value.code == "BAD_REQUEST"


# --------------------------------------------------------------------------- #
# store.py dynamo backend: the caller's session, and an error that names its cause
# --------------------------------------------------------------------------- #


class FakeTable:
    """A DynamoDB table whose one write raises what the test asks it to."""

    def __init__(self, error=None, seen=None):
        self._error = error
        self._seen = seen if seen is not None else {}

    def put_item(self, **kwargs):
        self._seen["put_item"] = kwargs
        if self._error is not None:
            raise self._error
        return {}


class FakeSession:
    """Just enough of a boto3 Session: it records what the store asked it for."""

    def __init__(self, error=None, seen=None):
        self.seen = seen if seen is not None else {}
        self._table = FakeTable(error=error, seen=self.seen)

    def resource(self, service, region_name=None):
        self.seen["resource"] = (service, region_name)
        return types.SimpleNamespace(Table=self._table_for)

    def client(self, service, region_name=None):
        self.seen.setdefault("clients", []).append((service, region_name))
        return types.SimpleNamespace()

    def _table_for(self, name):
        self.seen["table"] = name
        return self._table


def dynamo_store(session):
    return Store("dynamo", table_name="solar-clerk-live", bucket="solar-clerk-live-x",
                 region="ap-southeast-2", session=session)


def a_new_import(store):
    return store.create_import(str(uuid.uuid4()), "imp_" + uuid.uuid4().hex[:12],
                               object_key="", mime="image/png", byte_size=len(PNG))


def test_store_dynamo_uses_the_callers_session():
    """The store's clients come from the session it was given, at the named table."""
    session = FakeSession()
    assert a_new_import(dynamo_store(session))["created"] is True
    assert session.seen["resource"] == ("dynamodb", "ap-southeast-2")
    assert session.seen["table"] == "solar-clerk-live"
    assert session.seen["put_item"]["ConditionExpression"] == "attribute_not_exists(sk)"


def test_store_dynamo_names_the_operation_and_the_aws_code():
    """A failed write says what failed and why, not just 'Store write failed'."""
    class Denied(Exception):
        def __init__(self):
            super().__init__("not authorized")
            self.response = {"Error": {
                "Code": "AccessDeniedException",
                "Message": "User: arn:aws:iam::123456789012:user/solar is not "
                           "authorized to perform: dynamodb:PutItem"},
                "ResponseMetadata": {"HTTPStatusCode": 400}}

    with raises(StoreError) as caught:
        a_new_import(dynamo_store(FakeSession(error=Denied())))
    message = caught.value.message
    assert caught.value.code == "UNAVAILABLE"
    assert "dynamodb.PutItem(table=solar-clerk-live)" in message
    assert "AccessDeniedException" in message
    assert "is not authorized" in message
    assert caught.value.to_envelope()["error"] == {"code": "UNAVAILABLE", "field": None,
                                                   "message": message}


def test_store_dynamo_without_a_session_falls_back_to_boto3s_default():
    """That fallback is the mechanism of the live verify failure, so it is pinned here.

    A script started with ``--profile`` holds that profile in its own Session. The
    default chain boto3 exposes through ``boto3.resource`` knows nothing about it, so a
    store built without the session writes as another identity or as nobody.
    """
    fake = types.ModuleType("boto3")

    def default_resource(service, region_name=None):
        raise RuntimeError("default session resource")

    def default_client(service, region_name=None):
        raise RuntimeError("default session client")

    fake.resource, fake.client = default_resource, default_client
    original = sys.modules.get("boto3")
    sys.modules["boto3"] = fake
    try:
        with raises(StoreError) as caught:
            a_new_import(Store("dynamo", table_name="solar-clerk-live",
                               bucket="solar-clerk-live-x", region="ap-southeast-2"))
        assert caught.value.code == "UNAVAILABLE"
        assert "dynamodb.PutItem(table=solar-clerk-live) RuntimeError" in caught.value.message
        assert "default session resource" in caught.value.message
        # Given the session, the default chain is never consulted at all.
        assert a_new_import(dynamo_store(FakeSession()))["created"] is True
    finally:
        if original is None:
            sys.modules.pop("boto3", None)
        else:
            sys.modules["boto3"] = original


def test_store_dynamo_names_a_credential_failure_by_its_class():
    """No credentials is not a ClientError, so the class name carries the reason."""
    class NoCredentialsError(Exception):
        pass

    with raises(StoreError) as caught:
        a_new_import(dynamo_store(FakeSession(
            error=NoCredentialsError("Unable to locate credentials"))))
    message = caught.value.message
    assert caught.value.code == "UNAVAILABLE"
    assert "dynamodb.PutItem(table=solar-clerk-live) NoCredentialsError" in message
    assert "Unable to locate credentials" in message


def test_store_dynamo_without_a_session_still_reads_the_environment():
    """The Lambda and LocalStack paths pass no session and keep working unchanged."""
    assert store_module.aws_error_detail(
        "dynamodb.PutItem(table=t)",
        types.SimpleNamespace(response={"Error": {"Code": "ThrottlingException"}})
    ) == "dynamodb.PutItem(table=t) ThrottlingException"
    with raises(StoreError) as caught:
        Store("dynamo", table_name="", bucket="", region="ap-southeast-2")
    assert caught.value.code == "UNAVAILABLE"


def test_deploy_verify_builds_the_store_on_the_deploy_session():
    """verify_worker_path hands the --profile session to the store it builds."""
    import importlib.util

    script = Path(__file__).resolve().parents[1] / "scripts" / "deploy_live_aws.py"
    spec = importlib.util.spec_from_file_location("deploy_live_aws_under_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    seen = {}

    class RecordingStore:
        def __init__(self, backend=None, **kwargs):
            seen["backend"] = backend
            seen.update(kwargs)

    class RecordingBootstrap:
        def verify_worker(self, s3, sfn, store, bucket, machine):
            seen["store"] = store
            seen["machine"] = machine

    session = object()
    original = store_module.Store
    store_module.Store = RecordingStore
    try:
        names = module.Names("live", "123456789012")
        module.verify_worker_path("s3", "sfn", names, "machine-arn", "ap-southeast-2",
                                  RecordingBootstrap(), session)
    finally:
        store_module.Store = original

    assert seen["backend"] == "dynamo"
    assert seen["session"] is session
    assert seen["table_name"] == names.table
    assert seen["bucket"] == names.bucket
    assert seen["region"] == "ap-southeast-2"
    assert seen["machine"] == "machine-arn"
    assert isinstance(seen["store"], RecordingStore)


# --------------------------------------------------------------------------- #
# import_worker: the direct and refused paths, and the budget gate
# --------------------------------------------------------------------------- #


def _job(store, session):
    import_id = "imp_" + str(uuid.uuid4())
    store.create_import(session, import_id, object_key="", mime="image/png",
                        byte_size=len(PNG))
    key = store.stage_image(import_id, PNG, "image/png")
    return {"import_id": import_id, "object_key": key, "dc_kwp": 3, "ac_kw": 3}


def test_worker_review_path_persists_rows_once():
    calls = []

    def ready(data, mime, **kwargs):
        calls.append(kwargs.get("backend"))
        return ai_gate.GateResult("REVIEW_REQUIRED", None,
                                  ({"date": "2026-12-10", "energy_kwh": 12.4},
                                   {"date": "2026-12-11", "energy_kwh": 11.9}),
                                  (), "AC Generation (kWh)", "interval", (), "nova")

    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)
        session = str(uuid.uuid4())
        job = _job(store, session)
        body = import_worker.run_job(job, store=store, extract=ready, backend="nova")
        assert body == {"import_id": job["import_id"], "status": "REVIEW_REQUIRED"}
        assert store.get_import(session, job["import_id"])["rows"] == [
            {"date": "2026-12-10", "energy_kwh": 12.4},
            {"date": "2026-12-11", "energy_kwh": 11.9}]
        assert len(calls) == 1
        with raises(StoreError):
            store.load_image(job["object_key"])
        replay = import_worker.run_job(job, store=store, extract=ready, backend="nova")
        assert replay["status"] == "REVIEW_REQUIRED" and len(calls) == 1


def test_worker_refusal_path_persists_the_reason():
    def refuse(data, mime, **kwargs):
        return ai_gate.GateResult("REFUSED", "UNIT_OR_METER", (), (), None, None, (),
                                  "nova")

    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)
        session = str(uuid.uuid4())
        job = _job(store, session)
        with raises(import_worker.GateRefused) as caught:
            import_worker.run_job(job, store=store, extract=refuse, backend="nova")
        assert str(caught.value) == import_worker.REFUSED_MESSAGE
        assert store.get_import(session, job["import_id"]) == {
            "v": 1, "import_id": job["import_id"], "status": "REFUSED",
            "reason": "UNIT_OR_METER", "rows": []}
        with raises(StoreError):
            store.load_image(job["object_key"])


def test_worker_fails_closed_when_the_budget_is_denied():
    """A spent budget is refused before any model call, with its own reason code.

    The reason is LIMIT, not AI_UNAVAILABLE: telling a reader "the AI is unavailable"
    when the daily cap was hit is the wrong sentence, and the contract already carries
    LIMIT and HTTP 429 for exactly this case.
    """
    calls = []

    def ready(data, mime, **kwargs):
        calls.append(1)
        return ai_gate.GateResult("REVIEW_REQUIRED", None,
                                  ({"date": "2026-12-10", "energy_kwh": 1.0},), (),
                                  "AC Generation (kWh)", "interval", (), "nova")

    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)
        session = str(uuid.uuid4())
        job = _job(store, session)
        os.environ["AI_DAILY_LIMIT"] = "0"
        try:
            with raises(import_worker.GateRefused):
                import_worker.run_job(job, store=store, extract=ready, backend="nova")
        finally:
            os.environ.pop("AI_DAILY_LIMIT", None)
        assert calls == []
        assert store.get_import(session, job["import_id"])["reason"] == "LIMIT"


def test_a_spent_budget_answers_429_with_the_limit_code():
    """The upload route reports the budget cap as 429 LIMIT, not as a provider outage.

    The job row still holds REFUSED/LIMIT, so a client that polls instead of reading
    the upload answer sees the same reason rather than a different story.
    """
    with local_store():
        session, key = str(uuid.uuid4()), str(uuid.uuid4())
        upload = {"v": 1, "mime": "image/png", "data_b64": PNG_B64, "consent": True,
                  "site_ratings": {"dc_kwp": 3, "ac_kw": 3}}
        os.environ["AI_ENABLED"] = "1"
        os.environ["AI_DAILY_LIMIT"] = "0"
        try:
            response = call("POST", "/v1/imports", upload, session=session, key=key)
            assert response["statusCode"] == 429
            assert payload(response)["error"]["code"] == "LIMIT"
            status = payload(call("GET", f"/v1/imports/imp_{key}", session=session))
            assert status["status"] == "REFUSED"
            assert status["reason"] == "LIMIT"
        finally:
            os.environ.pop("AI_ENABLED", None)
            os.environ.pop("AI_DAILY_LIMIT", None)


def test_worker_rejects_a_bad_envelope():
    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)
        session = str(uuid.uuid4())
        job = _job(store, session)
        for broken in (dict(job, extra=1), dict(job, ac_kw=0), dict(job, dc_kwp="3"),
                       {"import_id": "nope", "object_key": "imports/x/input.png",
                        "dc_kwp": 3, "ac_kw": 3}):
            with raises(import_worker.ImportFailed):
                import_worker.run_job(broken, store=store, backend="nova")


# --------------------------------------------------------------------------- #
# HTTP routes against the real pinned presets
# --------------------------------------------------------------------------- #


def test_health_route_reports_capabilities():
    response = call("GET", "/v1/health")
    body = payload(response)
    assert response["statusCode"] == 200
    assert body["v"] == 1 and body["ok"] is True
    assert isinstance(body["build"], str) and body["build"]
    assert body["ai_enabled"] is False and body["workflow_enabled"] is False
    assert body["evidence_enabled"] is True
    assert set(body) == {"v", "ok", "build", "ai_enabled", "workflow_enabled",
                         "evidence_enabled"}


def test_unknown_routes_and_methods_are_404():
    for method, path in (("GET", "/v1/nope"), ("GET", "/v1/runs"),
                         ("POST", "/v1/health"), ("GET", "/v1/imports"),
                         ("POST", "/v1/evidence")):
        response = call(method, path)
        assert response["statusCode"] == 404, (method, path)
        assert payload(response)["error"]["code"] == "NOT_FOUND"


def test_preset_run_is_labelled_and_complete():
    with local_store():
        response = call("POST", "/v1/runs", preset("delhi-fog"))
        body = payload(response)
        assert response["statusCode"] == 200
        assert api.verify_wire(body) is body
        assert body["source"]["weather"] == "replay"
        assert body["source"]["telemetry"] == "simulated"
        assert body["source"]["clock"].startswith("2024-01-14T13:00")
        assert body["source"]["weather_fetched_at"]
        assert body["source"]["urls"] and body["source"]["urls"][0].startswith("https://")
        assert len(body["forecast"]) == 72
        ends = [datetime.fromisoformat(row["end"]) for row in body["forecast"]]
        assert all(ends[index] - ends[index - 1] == timedelta(hours=1)
                   for index in range(1, len(ends)))
        assert len(body["history_days"]) == 3
        assert all(row["date"] < "2024-01-14" for row in body["history_days"])
        assert body["action"]["code"] in ("LOAD_REDUCE", "PRECHARGE_ADVISED",
                                          "UNEXPLAINED_REPEAT", "WASH_QUOTE",
                                          "RAIN_WAIT", "SHIFT_LOAD",
                                          "NO_URGENT_ACTION", "NEEDS_INPUT")
        assert body["brief"]["en"] and body["brief"]["hi"]
        assert body["brief"]["style"] == "fixed"
        assert "REPLAY" in body["warnings"]
        assert "SIMULATED_TELEMETRY" in body["warnings"]
        assert body["evidence"] == {"status": "disabled", "record_id": None}
        assert body["backup"] and body["backup"]["from"].startswith("2024-01-14T18:00")


def test_every_preset_passes_its_own_clock_explicitly():
    with local_store():
        clocks = {}
        for preset_id in ("delhi-fog", "delhi-dust", "fault-sim", "clear-control"):
            body = payload(call("POST", "/v1/runs", preset(preset_id)))
            clocks[preset_id] = body["source"]["clock"]
            assert body["source"]["weather"] == "replay"
            assert all(row["date"] < body["source"]["clock"][:10]
                       for row in body["history_days"]), preset_id
            assert len(body["forecast"]) == 72, preset_id
        assert clocks["clear-control"].startswith("2024-01-15T13:00")
        assert clocks["delhi-fog"].startswith("2024-01-14T13:00")
        assert clocks["fault-sim"].startswith("2024-01-14T13:00")
        assert clocks["delhi-dust"].startswith("2024-06-06T13:00")


def test_dust_preset_uses_the_hsu_series_in_attribution():
    with local_store():
        body = payload(call("POST", "/v1/runs", preset("delhi-dust")))
        assert body["source"]["clock"].startswith("2024-06-06T13:00")
        assert body["history_days"]
        for row in body["history_days"]:
            # HSU mass, not a single point: the dust term must be a real loss.
            assert row["expected_kwh"] < row["wx_temp_kwh"], row["date"]
            assert row["residual_fraction"] is not None
        assert "SOILING_STATIC" not in body["warnings"]
        assert "SOILING_UNKNOWN" not in body["warnings"]


def test_clear_control_reports_unknown_soiling_not_a_zero_loss():
    with local_store():
        body = payload(call("POST", "/v1/runs", preset("clear-control")))
        assert body["source"]["clock"].startswith("2024-01-15T13:00")
        assert "SOILING_UNKNOWN" in body["warnings"]
        assert all(row["expected_kwh"] == row["wx_temp_kwh"]
                   for row in body["history_days"])


def test_fault_sim_shows_a_persistent_residual():
    with local_store():
        body = payload(call("POST", "/v1/runs", preset("fault-sim")))
        fractions = [row["residual_fraction"] for row in body["history_days"]
                     if row["residual_fraction"] is not None]
        assert sum(1 for value in fractions if value >= 0.25) >= 2
        assert body["action"]["code"] in ("LOAD_REDUCE", "UNEXPLAINED_REPEAT")


def test_evidence_route_appends_once_and_isolates_sessions():
    with local_store():
        session, other, key = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        first = payload(call("POST", "/v1/runs", preset("delhi-fog", save_evidence=True),
                             session=session, key=key))
        assert first["evidence"]["status"] == "saved"
        assert first["evidence"]["record_id"].startswith("ev_")
        again = payload(call("POST", "/v1/runs", preset("delhi-fog", save_evidence=True),
                             session=session, key=key))
        assert again["evidence"]["record_id"] == first["evidence"]["record_id"]
        assert again["run_id"] == first["run_id"]
        listed = payload(call("GET", "/v1/evidence", session=session))
        assert len(listed["items"]) == 1
        assert set(listed["items"][0]) == {"record_id", "recorded_at", "run_id",
                                           "weather", "telemetry", "model_rev",
                                           "action_code"}
        assert payload(call("GET", "/v1/evidence", session=other))["items"] == []
        # A second key with different input cannot rewrite the first receipt.
        other_key = str(uuid.uuid4())
        second = payload(call("POST", "/v1/runs",
                              preset("delhi-fog", save_evidence=True, tariff_inr_kwh=9),
                              session=session, key=other_key))
        assert second["evidence"]["status"] == "saved"
        assert len(payload(call("GET", "/v1/evidence", session=session))["items"]) == 2


def test_evidence_and_imports_require_a_uuid_session():
    with local_store():
        for method, path, body in (("GET", "/v1/evidence", None),
                                   ("POST", "/v1/runs", preset("delhi-fog",
                                                               save_evidence=True)),
                                   ("POST", "/v1/imports", None)):
            response = call(method, path, body)
            assert response["statusCode"] == 400, path
            assert payload(response)["error"]["code"] == "BAD_REQUEST"
        bad = call("GET", "/v1/evidence", session="not-a-uuid")
        assert bad["statusCode"] == 400
        no_key = call("POST", "/v1/runs", preset("delhi-fog", save_evidence=True),
                      session=str(uuid.uuid4()))
        assert no_key["statusCode"] == 400


def test_csv_run_falls_back_to_the_pinned_replay_offline():
    rows = [{"date": f"2024-01-{day:02d}", "energy_kwh": value}
            for day, value in ((11, 10.5), (12, 11.6), (13, 8.9), (14, 11.3),
                               (15, 12.0), (16, 11.5), (17, 13.8))]
    with local_store(), offline():
        body = payload(call("POST", "/v1/runs", csv_body(rows)))
        assert body["source"]["weather"] == "replay"
        assert body["source"]["telemetry"] == "observed"
        assert len(body["history_days"]) == 7
        assert body["forecast"] is None
        assert "REPLAY" in body["warnings"] and "MISSING_WEATHER" in body["warnings"]
        assert body["action"]["code"] == "NEEDS_INPUT"
        api.verify_wire(body)
        far = [{"date": "2026-12-15", "energy_kwh": 5.0}]
        unavailable = call("POST", "/v1/runs", csv_body(far))
        assert unavailable["statusCode"] == 503
        assert payload(unavailable)["error"]["code"] == "UNAVAILABLE"


def test_csv_run_refuses_today_and_future_rows():
    # "Today" is the API's IST calendar day, which is what backend.api._today()
    # returns. The runner's local date is not the same thing: CI runs in UTC, so
    # between 18:30 and 24:00 UTC the API is already on tomorrow's date and a row
    # dated "today" in UTC is yesterday to it, which the API accepts. Ask the API
    # for the day instead of the machine.
    today = api._today()
    with local_store(), offline():
        for when in (today, today + timedelta(days=1)):
            response = call("POST", "/v1/runs",
                            csv_body([{"date": when.isoformat(), "energy_kwh": 4.0}]))
            assert response["statusCode"] == 400, when
            assert payload(response)["error"]["code"] == "BAD_REQUEST"


def test_reviewed_import_needs_a_ready_job_in_the_same_session():
    with local_store():
        session, other = str(uuid.uuid4()), str(uuid.uuid4())
        store = Store("file")
        import_id = "imp_" + str(uuid.uuid4())
        store.create_import(session, import_id, object_key="", mime="image/png",
                            byte_size=len(PNG))
        body = csv_body([{"date": "2024-01-11", "energy_kwh": 10.5}])
        body["source"] = {"kind": "reviewed_import", "import_id": import_id,
                          "rows": [{"date": "2024-01-11", "energy_kwh": 10.5}]}
        pending = call("POST", "/v1/runs", body, session=session)
        assert pending["statusCode"] == 400
        assert payload(pending)["error"]["field"] == "source.import_id"
        store.finish_import(import_id, "REVIEW_REQUIRED",
                            rows=[{"date": "2024-01-11", "energy_kwh": 10.5}])
        with offline():
            ready = call("POST", "/v1/runs", body, session=session)
            assert ready["statusCode"] == 200
            assert payload(ready)["history_days"][0]["obs_kwh"] == 10.5
        mismatch = json.loads(json.dumps(body))
        mismatch["source"]["rows"] = [{"date": "2024-01-11", "energy_kwh": 9.9}]
        assert call("POST", "/v1/runs", mismatch, session=session)["statusCode"] == 400
        assert call("POST", "/v1/runs", body, session=other)["statusCode"] == 404


def test_import_round_trip_on_the_plan_b_path():
    upload = {"v": 1, "mime": "image/png", "data_b64": PNG_B64, "consent": True,
              "site_ratings": {"dc_kwp": 3, "ac_kw": 3}}
    with local_store():
        session, other, key = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        response = call("POST", "/v1/imports", upload, session=session, key=key)
        job = payload(response)
        assert response["statusCode"] == 202
        assert job["import_id"] == "imp_" + key
        assert job["status"] == "REFUSED"
        status = payload(call("GET", f"/v1/imports/{job['import_id']}", session=session))
        assert status == {"v": 1, "import_id": job["import_id"], "status": "REFUSED",
                          "reason": "AI_UNAVAILABLE", "rows": []}
        assert call("GET", f"/v1/imports/{job['import_id']}",
                    session=other)["statusCode"] == 404
        repeat = payload(call("POST", "/v1/imports", upload, session=session, key=key))
        assert repeat["import_id"] == job["import_id"]


def test_import_route_validates_headers_body_and_consent():
    session, key = str(uuid.uuid4()), str(uuid.uuid4())
    good = {"v": 1, "mime": "image/png", "data_b64": PNG_B64, "consent": True,
            "site_ratings": {"dc_kwp": 3, "ac_kw": 3}}
    with local_store():
        assert call("POST", "/v1/imports", good, session=session)["statusCode"] == 400
        assert call("POST", "/v1/imports", good, key=key)["statusCode"] == 400
        no_consent = dict(good, consent=False)
        assert call("POST", "/v1/imports", no_consent, session=session,
                    key=key)["statusCode"] == 400
        oversize = dict(good, data_b64=base64.b64encode(
            PNG + b"\x00" * IMPORT_MAX_BYTES).decode("ascii"))
        too_big = call("POST", "/v1/imports", oversize, session=session, key=key)
        assert too_big["statusCode"] == 413
        assert payload(too_big)["error"]["code"] == "TOO_LARGE"
        assert call("POST", "/v1/imports", dict(good, mime="image/gif"), session=session,
                    key=key)["statusCode"] == 400
        assert call("POST", "/v1/imports", None, session=session,
                    key=key)["statusCode"] == 400


def v2_event(method, path, body=None, headers=None, base64_body=False) -> dict:
    """A payload format 2.0 event, the shape API Gateway HTTP API actually sends."""
    raw = None
    if body is not None:
        text = body if isinstance(body, str) else json.dumps(body)
        raw = base64.b64encode(text.encode("utf-8")).decode("ascii") if base64_body else text
    return {"version": "2.0",
            "routeKey": "$default",
            "rawPath": path,
            "rawQueryString": "",
            "headers": dict(headers or {}),
            "requestContext": {"http": {"method": method, "path": path,
                                        "protocol": "HTTP/1.1", "sourceIp": "127.0.0.1"}},
            "body": raw,
            "isBase64Encoded": bool(base64_body)}


def test_v2_event_reads_raw_path_and_the_http_method():
    with local_store():
        response = api.handler(v2_event("GET", "/v1/health"), None)
        assert response["statusCode"] == 200
        assert payload(response)["ok"] is True
        # The method comes from requestContext.http, not a v1 httpMethod field.
        assert api.handler(v2_event("POST", "/v1/health"), None)["statusCode"] == 404
        # A v1 style event is still read, so a hand test cannot look like a 404.
        legacy = {"httpMethod": "GET", "path": "/v1/health", "headers": {}}
        assert api.handler(legacy, None)["statusCode"] == 200
        assert api.handler(v2_event("GET", "/v1/nope"), None)["statusCode"] == 404


def test_v2_base64_body_is_decoded_before_validation():
    with local_store():
        session, key = str(uuid.uuid4()), str(uuid.uuid4())
        headers = {"x-solar-session": session, "idempotency-key": key,
                   "content-type": "application/json"}
        upload = {"v": 1, "mime": "image/png", "data_b64": PNG_B64, "consent": True,
                  "site_ratings": {"dc_kwp": 3, "ac_kw": 3}}
        encoded = api.handler(v2_event("POST", "/v1/imports", upload, headers,
                                       base64_body=True), None)
        assert encoded["statusCode"] == 202, encoded["body"]
        assert payload(encoded)["import_id"].startswith("imp_")
        assert payload(encoded)["status"] in ("PENDING", "REFUSED")
        # The same body sent as plain text reaches the same route.
        plain = api.handler(v2_event("POST", "/v1/imports", upload,
                                     dict(headers, **{"idempotency-key": str(uuid.uuid4())})),
                            None)
        assert plain["statusCode"] == 202
        # A body that is not base64 is a 400, never a 500 or a silent empty body.
        broken = v2_event("POST", "/v1/imports", None, headers, base64_body=True)
        broken["body"] = "not base64 %%"
        assert api.handler(broken, None)["statusCode"] == 400
        # A base64 CSV run decodes to JSON and runs like any other body.
        rows = [{"date": f"2024-01-{day:02d}", "energy_kwh": 10.0} for day in (11, 12, 13)]
        csv_run = api.handler(v2_event("POST", "/v1/runs", csv_body(rows), {},
                                       base64_body=True), None)
        assert csv_run["statusCode"] == 200, csv_run["body"]


def test_cors_covers_the_three_origins_and_the_preflight():
    with local_store():
        for origin in ("https://anjney-lawaniya.github.io", "http://localhost:5173",
                       "http://127.0.0.1:5173"):
            response = api.handler(v2_event("GET", "/v1/health", None,
                                            {"origin": origin}), None)
            headers = response["headers"]
            assert headers["Access-Control-Allow-Origin"] == origin, origin
            assert headers["Access-Control-Allow-Methods"] == "GET, POST, OPTIONS"
            assert "X-Solar-Session" in headers["Access-Control-Allow-Headers"]
            assert "Idempotency-Key" in headers["Access-Control-Allow-Headers"]
            assert headers["Vary"] == "Origin"
            preflight = api.handler(v2_event("OPTIONS", "/v1/imports", None,
                                             {"origin": origin,
                                              "access-control-request-method": "POST"}),
                                    None)
            assert preflight["statusCode"] == 204
            assert preflight["body"] == ""
            assert preflight["headers"]["Access-Control-Allow-Origin"] == origin
        # An unknown origin gets no allow header, and a preflight still succeeds.
        other = api.handler(v2_event("OPTIONS", "/v1/imports", None,
                                     {"origin": "https://example.invalid"}), None)
        assert other["statusCode"] == 204
        assert "Access-Control-Allow-Origin" not in other["headers"]
        assert other["headers"]["Vary"] == "Origin"
        # An error answer carries the same headers as a success.
        denied = api.handler(v2_event("GET", "/v1/evidence", None,
                                      {"origin": "https://anjney-lawaniya.github.io"}),
                             None)
        assert denied["statusCode"] == 400
        assert denied["headers"]["Access-Control-Allow-Origin"] == (
            "https://anjney-lawaniya.github.io")


def test_dynamo_backend_reads_the_live_environment_names():
    saved = {name: os.environ.get(name) for name in
             ("DYNAMO_TABLE", "IMPORT_BUCKET", "TABLE_NAME", "DATA_BUCKET",
              "STORE_REGION", "AWS_REGION", "AWS_DEFAULT_REGION")}
    try:
        for name in saved:
            os.environ.pop(name, None)
        os.environ.update({"DYNAMO_TABLE": "solar-clerk-live",
                           "IMPORT_BUCKET": "solar-clerk-live-ab12cd34",
                           "AWS_DEFAULT_REGION": "ap-southeast-2"})
        backend = store_module._DynamoBackend()
        assert backend.table_name == "solar-clerk-live"
        assert backend.bucket == "solar-clerk-live-ab12cd34"
        assert backend.region == "ap-southeast-2"
        # The Lambda runtime's AWS_REGION wins over a laptop export.
        os.environ["AWS_REGION"] = "ap-southeast-2"
        os.environ.pop("AWS_DEFAULT_REGION")
        assert store_module._DynamoBackend().region == "ap-southeast-2"
        # The older names still configure a LocalStack session.
        os.environ.pop("DYNAMO_TABLE")
        os.environ.pop("IMPORT_BUCKET")
        os.environ.update({"TABLE_NAME": "solar-clerk-demo",
                           "DATA_BUCKET": "solar-clerk-demo-abc"})
        legacy = store_module._DynamoBackend()
        assert legacy.table_name == "solar-clerk-demo"
        assert legacy.bucket == "solar-clerk-demo-abc"
        os.environ.pop("TABLE_NAME")
        with raises(StoreError):
            store_module._DynamoBackend()
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_emit_replay_writes_a_verified_frozen_result():
    with local_store() as directory:
        target = Path(directory) / "replay.json"
        frozen = api.emit_replay(target)
        text = target.read_text(encoding="utf-8")
        assert json.loads(text) == json.loads(json.dumps(frozen))
        assert api.verify_wire(json.loads(text))["run_id"] == frozen["run_id"]
        assert frozen["source"]["weather"] == "replay"
        assert len(frozen["forecast"]) == 72
        api.emit_replay(target)
        assert target.read_text(encoding="utf-8") == text
        direct = payload(call("POST", "/v1/runs", preset("delhi-fog")))
        assert direct["run_id"] == frozen["run_id"]


if __name__ == "__main__":
    failures = 0
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            try:
                function()
                print(f"PASS {name}")
            except AssertionError as error:
                failures += 1
                print(f"FAIL {name}: {error}")
    raise SystemExit(1 if failures else 0)

