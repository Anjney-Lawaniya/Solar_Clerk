#!/usr/bin/env python3
"""Dump Solar Clerk's exact Strands extraction prompt and raw model text.

Run from the repository root:
    python scripts/dump_extraction.py [path-to-image.png]

This is a diagnostic only. It calls the same ai_gate.extract() path as the API,
with the Strands backend forced on, and does not change project files or state.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# The API resolves the backend from these variables. Force the requested path,
# while preserving the user's OLLAMA_HOST and OLLAMA_MODEL settings.
os.environ["AI_ENABLED"] = "1"
os.environ["AI_BACKEND"] = "strands"

from backend import ai_gate  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Print the exact Strands extraction prompt, raw answer, and gate result."
    )
    parser.add_argument(
        "image",
        nargs="?",
        default="data/lab/image-table-ok.png",
        help="PNG path (default: data/lab/image-table-ok.png)",
    )
    parser.add_argument(
        "--dc-kwp",
        type=float,
        default=float(os.environ.get("SOLAR_DC_KWP", "3.0")),
        help="Site DC rating used by the deterministic gate (default: SOLAR_DC_KWP or 3.0)",
    )
    parser.add_argument(
        "--ac-kw",
        type=float,
        default=float(os.environ.get("SOLAR_AC_KW", "3.0")),
        help="Site AC rating used by the deterministic gate (default: SOLAR_AC_KW or 3.0)",
    )
    return parser.parse_args()


def write_exact_block(label: str, text: str | None) -> None:
    sys.stdout.write(f"=== {label} ===\n")
    if text is None:
        sys.stdout.write("<not available: no model text was returned>\n")
        return
    # Write the model text itself directly, with no repr(), JSON encoding, or limit.
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    sys.stdout.write(f"=== End {label} ===\n")


def main() -> int:
    args = parse_args()
    image_path = Path(args.image)
    if not image_path.is_absolute():
        image_path = REPO_ROOT / image_path

    capture: dict[str, object] = {
        "prompt": None,
        "model": os.environ.get("OLLAMA_MODEL") or ai_gate.STRANDS_MODEL_DEFAULT,
        "endpoint": os.environ.get("OLLAMA_HOST") or ai_gate.STRANDS_HOST_DEFAULT,
        "raw_text": None,
    }

    # Observe the exact objects used by ai_gate._strands_converse without replacing
    # that function or rebuilding its prompt. This keeps extraction and parsing on
    # the same code path as the API.
    strands_module = None
    ollama_module = None
    original_agent = None
    original_ollama_model = None
    try:
        import strands as strands_module
        from strands.models import ollama as ollama_module

        original_agent = strands_module.Agent
        original_ollama_model = ollama_module.OllamaModel

        def capture_ollama_model(*model_args, **model_kwargs):
            if model_args:
                capture["endpoint"] = model_args[0]
            else:
                capture["endpoint"] = model_kwargs.get("host", capture["endpoint"])
            capture["model"] = model_kwargs.get("model_id", capture["model"])
            return original_ollama_model(*model_args, **model_kwargs)

        class CapturingAgent:
            def __init__(self, *agent_args, **agent_kwargs):
                self._agent = original_agent(*agent_args, **agent_kwargs)

            def __call__(self, *call_args, **call_kwargs):
                if call_args and isinstance(call_args[0], str):
                    capture["prompt"] = call_args[0]
                output = self._agent(*call_args, **call_kwargs)
                # ai_gate._strands_converse uses str(Agent(...)(prompt)); preserve
                # that exact returned string before extract() parses it.
                capture["raw_text"] = str(output)
                return output

        strands_module.Agent = CapturingAgent
        ollama_module.OllamaModel = capture_ollama_model
    except ImportError:
        # ai_gate.extract() will return its normal AI_UNAVAILABLE gate result.
        pass

    result = None
    call_error: Exception | None = None
    raw_text: str | None = None
    candidate = None
    parse_error = None
    try:
        image_bytes = image_path.read_bytes()
        # Match backend.import_worker.run_job(): no declared MIME, worker's local
        # calendar date (Asia/Kolkata), resolved AI_BACKEND, and ai_gate.extract().
        result = ai_gate.extract(
            image_bytes,
            None,
            dc_kwp=args.dc_kwp,
            ac_kw=args.ac_kw,
            today=datetime.now(ZoneInfo("Asia/Kolkata")).date(),
            backend=ai_gate.resolve_backend(),
        )
    except Exception as error:  # Keep captured output printable even on a later failure.
        call_error = error
    finally:
        if strands_module is not None and original_agent is not None:
            strands_module.Agent = original_agent
        if ollama_module is not None and original_ollama_model is not None:
            ollama_module.OllamaModel = original_ollama_model

    if isinstance(capture["raw_text"], str):
        raw_text = capture["raw_text"]
        try:
            candidate = ai_gate.parse_candidate(raw_text)
        except ai_gate.GateError as error:
            parse_error = error

    write_exact_block("Exact prompt text sent", capture["prompt"] if isinstance(capture["prompt"], str) else None)
    print("=== Model and endpoint ===")
    print(f"Model: {capture['model'] if capture['model'] is not None else '<not initialized>'}")
    print(f"Endpoint: {capture['endpoint'] if capture['endpoint'] is not None else '<not initialized>'}")
    write_exact_block("Raw response text (exact, no truncation, no escaping)", raw_text)

    print("=== Parsed candidate ===")
    if candidate is not None:
        print(json.dumps(candidate, ensure_ascii=False, indent=2))
    elif parse_error is not None:
        print(f"Parse failed: {parse_error.reason}: {parse_error.message}")
    else:
        print("Not available because no raw response text was returned.")

    print("=== Gate decision ===")
    if result is not None:
        print(f"Status: {result.status}")
        print(f"Reason code: {result.reason or 'none'}")
        if result.notes:
            print("Gate note: " + "; ".join(result.notes))
    elif isinstance(call_error, ai_gate.GateError):
        print(f"No GateResult returned; GateError reason code: {call_error.reason}")
    elif call_error is not None:
        print(f"No GateResult returned; error type: {type(call_error).__name__}")

    print("=== What to inspect in the raw text ===")
    print("- A fenced Markdown block around the JSON.")
    print("- Prose before the JSON object.")
    print("- A top-level key other than the expected schema keys: kind, unit, meter, mode, header_text, rows.")
    print("- Numbers represented as strings versus JSON numbers: row value tokens, dates, and source_text are expected as strings, preserving the printed token.")
    print("- A thinking trace or other text mixed in with the answer.")
    print("- An incomplete final object or cut-off row, suggesting a truncated response.")

    return 1 if call_error is not None and result is None else 0


if __name__ == "__main__":
    raise SystemExit(main())
