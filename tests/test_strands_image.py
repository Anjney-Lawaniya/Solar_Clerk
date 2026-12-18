# Solar_Clerk/tests/test_strands_image.py
# python -m pytest tests/test_strands_image.py -q
# python tests/test_strands_image.py
"""The screenshot reaches each provider, in the shape that provider takes.

Wave 7 attached the image to both model backends. This file pins the payload itself:
the exact bytes, in the block the Strands Ollama provider and the Bedrock Converse API
each read, so a refactor cannot quietly go back to a text-only prompt.

Nothing here needs the Strands SDK, the ollama client, boto3, Ollama or the network.
Both SDKs are faked in ``sys.modules``; the fakes record what they were handed.
"""

from __future__ import annotations

import json
import os
import sys
import types
from contextlib import contextmanager
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import ai_gate

TODAY = date(2026, 12, 18)
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(64))
TABLE = {
    "kind": "table", "unit": "kWh", "meter": "ac_generation", "mode": "interval",
    "header_text": "Daily AC Generation (kWh)",
    "rows": [{"date": "2026-12-01", "value": "12.4", "source_text": "2026-12-01 12.4"},
             {"date": "2026-12-02", "value": "11.8", "source_text": "2026-12-02 11.8"}],
}


@contextmanager
def fake_strands(answer, *, error=None):
    """Stand in for the Strands Agents SDK and record what Agent was called with."""
    strands = types.ModuleType("strands")
    models = types.ModuleType("strands.models")
    ollama = types.ModuleType("strands.models.ollama")
    seen: dict = {}

    class FakeOllamaModel:
        def __init__(self, host, **config):
            seen["host"] = host
            seen["config"] = config

    class FakeAgent:
        def __init__(self, model=None, callback_handler=None):
            seen["model"] = model

        def __call__(self, prompt=None):
            seen["prompt"] = prompt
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


@contextmanager
def fake_bedrock():
    """Stand in for boto3 so the Converse request payload can be inspected."""
    seen: dict = {}

    class FakeClient:
        def converse(self, **payload):
            seen["payload"] = payload
            return {"stopReason": "end_turn",
                    "output": {"message": {"content": [{"text": json.dumps(TABLE)}]}}}

    boto3 = types.ModuleType("boto3")
    boto3.client = lambda service, **kwargs: (seen.update({"service": service,
                                                           "client_kwargs": kwargs}),
                                              FakeClient())[1]
    botocore = types.ModuleType("botocore")
    config_module = types.ModuleType("botocore.config")

    class Config:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    config_module.Config = Config
    botocore.config = config_module
    names = ("boto3", "botocore", "botocore.config")
    saved = {name: sys.modules.get(name) for name in names}
    sys.modules.update({"boto3": boto3, "botocore": botocore,
                        "botocore.config": config_module})
    saved_env = {name: os.environ.get(name) for name in ("BEDROCK_REGION",
                                                         "BEDROCK_MODEL_ID")}
    os.environ["BEDROCK_REGION"] = "ap-south-1"
    os.environ["BEDROCK_MODEL_ID"] = "apac.amazon.nova-lite-v1:0"
    try:
        yield seen
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        for name, value in saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def image_block_of(seen) -> dict:
    """The image block out of the argument Agent was called with."""
    prompt = seen["prompt"]
    assert isinstance(prompt, list), "the strands path must send a content-block list"
    blocks = [block for block in prompt if isinstance(block, dict) and "image" in block]
    assert len(blocks) == 1, "exactly one image block travels with the prompt"
    return blocks[0]


def test_strands_sends_the_real_png_bytes_in_a_content_block():
    with fake_strands(json.dumps(TABLE)) as seen:
        result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                 backend="strands", today=TODAY)
    assert result.status == ai_gate.REVIEW_REQUIRED, result.notes
    block = image_block_of(seen)
    assert block == {"image": {"format": "png", "source": {"bytes": PNG}}}
    assert block["image"]["source"]["bytes"] == PNG


def test_strands_prompt_text_comes_first_and_carries_the_schema():
    with fake_strands(json.dumps(TABLE)) as seen:
        ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                        backend="strands", today=TODAY)
    prompt = seen["prompt"]
    assert isinstance(prompt[0], dict) and "text" in prompt[0]
    assert prompt[0]["text"].startswith(ai_gate.EXTRACTION_PROMPT)
    assert "\nSchema: " in prompt[0]["text"]
    assert "image" in prompt[1]


def test_strands_takes_the_format_from_the_magic_bytes_not_the_declared_type():
    with fake_strands(json.dumps(TABLE)) as seen:
        ai_gate.extract(JPEG, "image/jpeg", dc_kwp=3.0, ac_kw=3.0,
                        backend="strands", today=TODAY)
    block = image_block_of(seen)
    assert block["image"]["format"] == "jpeg"
    assert block["image"]["source"]["bytes"] == JPEG


def test_strands_brief_stays_text_only():
    ledger = {"slots": {}, "outcome": ai_gate.REVIEW_REQUIRED}
    answer = ('{"opener":"OBSERVED_GAP","action":"PRECHARGE_ADVISED",'
              '"caveat":"SCENARIO_ONLY"}')
    with fake_strands(answer) as seen:
        ai_gate.build_brief({"ledger": ledger, "slots": {}}, backend="strands")
    assert isinstance(seen["prompt"], str), "the brief is a text-only call"


def test_bedrock_converse_payload_carries_the_same_block():
    with fake_bedrock() as seen:
        result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                 backend="nova", today=TODAY)
    assert result.status == ai_gate.REVIEW_REQUIRED, result.notes
    content = seen["payload"]["messages"][0]["content"]
    assert content[0]["text"].startswith(ai_gate.EXTRACTION_PROMPT)
    assert content[1] == {"image": {"format": "png", "source": {"bytes": PNG}}}
    assert seen["payload"]["inferenceConfig"]["maxTokens"] == ai_gate.DEFAULT_MAX_TOKENS


def test_a_dead_strands_call_says_which_exception_killed_it():
    with fake_strands("", error=FileNotFoundError(2, "No such file or directory")):
        result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                 backend="strands", today=TODAY)
    assert result.status == ai_gate.REFUSED and result.reason == "AI_UNAVAILABLE"
    assert any("FileNotFoundError" in note for note in result.notes), result.notes
    assert all("No such file" not in note for note in result.notes), result.notes


def test_a_timeout_still_maps_to_the_timeout_reason():
    with fake_strands("", error=TimeoutError("request timed out")):
        result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                 backend="strands", today=TODAY)
    assert result.reason == "TIMEOUT"
    assert any("TimeoutError" in note for note in result.notes), result.notes


def test_no_strands_package_and_no_ollama_are_needed_here():
    saved = sys.modules.get("strands")
    sys.modules["strands"] = None            # `import strands` now raises ImportError
    try:
        result = ai_gate.extract(PNG, "image/png", dc_kwp=3.0, ac_kw=3.0,
                                 backend="strands", today=TODAY)
    finally:
        if saved is None:
            sys.modules.pop("strands", None)
        else:
            sys.modules["strands"] = saved
    assert result.reason == "AI_UNAVAILABLE"
    assert any("not installed" in note for note in result.notes), result.notes


def main() -> int:
    checks = [value for name, value in sorted(globals().items())
              if name.startswith("test_") and callable(value)]
    failed = 0
    for check in checks:
        try:
            check()
        except AssertionError as error:
            failed += 1
            print("FAIL " + check.__name__ + ": " + str(error))
        else:
            print("PASS " + check.__name__)
    print(str(len(checks)) + " checks, " + str(failed) + " failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
