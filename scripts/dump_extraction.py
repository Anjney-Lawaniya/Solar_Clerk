#!/usr/bin/env python3
# Solar_Clerk/scripts/dump_extraction.py
# py -3.12 scripts/dump_extraction.py
# py -3.12 scripts/dump_extraction.py data/lab/image-table-ok.png --dc-kwp 3.0 --ac-kw 3.0
"""Show exactly what the Strands extraction call sends and what comes back.

Run from anywhere; the script finds the repository by walking up from its own
location for ``backend/ai_gate.py``.

Every stage is reported separately and every failure prints the full traceback:
locating the repository, reading the image, importing the SDK, the model call, the
parse and the gate. Nothing is collapsed to an error type, because the error type is
what sent us here in the first place.

The model call is the same chain ``ai_gate.extract`` runs, one call, no second
request: ``_converse`` (Strands/Ollama) then ``_response_text``, ``parse_candidate``
and ``gate_candidate``. ``extract`` wraps that chain in one handler that turns every
provider failure into a refusal, which is right for the API and useless for
diagnosis, so this script calls the chain directly and shows each step.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IMAGE_DEFAULT = Path("data/lab/image-table-ok.png")


def find_repo_root() -> Path:
    """The nearest directory holding backend/ai_gate.py, from the script or the cwd."""
    here = Path(__file__).resolve()
    starts = [here.parent, *here.parents, Path.cwd().resolve(), *Path.cwd().resolve().parents]
    for start in starts:
        if (start / "backend" / "ai_gate.py").is_file():
            return start
    return here.parent


def package_version(name: str) -> str:
    """The installed version of a package, or a plain marker when it is unknown."""
    try:
        from importlib.metadata import version
        return version(name)
    except BaseException:  # noqa: BLE001 - a missing version is not a failure
        return "<unknown>"


def stage(name: str) -> None:
    print("\n=== " + name + " ===")


def fail(stage_name: str, error: BaseException) -> None:
    print("FAILED in " + stage_name + ": " + type(error).__name__ + ": " + str(error))
    print("--- full traceback ---")
    print(traceback.format_exc().rstrip())
    print("--- end traceback ---")


def describe_block(block: object) -> str:
    """One line per content block, enough to prove the image bytes are in the call."""
    if not isinstance(block, dict):
        return "block of type " + type(block).__name__
    if "text" in block:
        return "text block, " + str(len(str(block["text"]))) + " chars"
    if "image" in block:
        image = block["image"] if isinstance(block["image"], dict) else {}
        source = image.get("source") if isinstance(image.get("source"), dict) else {}
        raw = source.get("bytes")
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw)
            return ("image block, format=" + str(image.get("format"))
                    + ", source=bytes, " + str(len(raw)) + " bytes, sha256="
                    + hashlib.sha256(raw).hexdigest()[:16]
                    + ", starts " + raw[:8].hex())
        return "image block, format=" + str(image.get("format")) + ", source keys=" + ",".join(sorted(source))
    return "block with keys " + ",".join(sorted(block))


def capture_agent(ai_gate):
    """Wrap strands.Agent so the exact argument ai_gate builds is visible.

    ``_strands_converse`` imports ``Agent`` inside the function, so replacing the
    attribute before the call is enough. The wrapper passes everything through and
    changes nothing.
    """
    import strands

    captured: dict[str, object] = {"content": None, "answer": None}
    real_agent = strands.Agent

    class CapturingAgent:
        def __init__(self, *args, **kwargs):
            self._agent = real_agent(*args, **kwargs)

        def __call__(self, prompt=None, **kwargs):
            captured["content"] = prompt
            result = self._agent(prompt, **kwargs)
            captured["answer"] = str(result)
            return result

    strands.Agent = CapturingAgent
    return captured, lambda: setattr(strands, "Agent", real_agent)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("image", nargs="?", default=str(IMAGE_DEFAULT),
                        help="PNG or JPEG path, relative to the repository root")
    parser.add_argument("--dc-kwp", type=float,
                        default=float(os.environ.get("SOLAR_DC_KWP", "3.0")),
                        help="site DC rating the gate uses (default: SOLAR_DC_KWP or 3.0)")
    parser.add_argument("--ac-kw", type=float,
                        default=float(os.environ.get("SOLAR_AC_KW", "3.0")),
                        help="site AC rating the gate uses (default: SOLAR_AC_KW or 3.0)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    failures = 0

    stage("Repository")
    root = find_repo_root()
    print("Repository root: " + str(root))
    print("Script location: " + str(Path(__file__).resolve()))
    if not (root / "backend" / "ai_gate.py").is_file():
        print("FAILED: no backend/ai_gate.py under " + str(root))
        print("Put this file in <repo>/scripts/ and run it again.")
        return 2
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    stage("Configuration")
    os.environ["AI_ENABLED"] = "1"
    os.environ["AI_BACKEND"] = "strands"
    print("AI_ENABLED=1 AI_BACKEND=strands (forced by this script)")
    print("OLLAMA_HOST=" + (os.environ.get("OLLAMA_HOST") or "<unset>"))
    print("OLLAMA_MODEL=" + (os.environ.get("OLLAMA_MODEL") or "<unset>"))

    stage("Import")
    try:
        from backend import ai_gate
    except BaseException as error:  # noqa: BLE001 - this script reports, never raises
        fail("import of backend.ai_gate", error)
        return 1
    print("ai_gate imported from " + ai_gate.__file__)
    print("Resolved backend: " + ai_gate.resolve_backend())
    print("Model: " + (os.environ.get("OLLAMA_MODEL") or ai_gate.STRANDS_MODEL_DEFAULT))
    print("Endpoint: " + (os.environ.get("OLLAMA_HOST") or ai_gate.STRANDS_HOST_DEFAULT))
    try:
        import strands
        from strands.models import ollama as strands_ollama
        print("strands-agents: " + package_version("strands-agents"))
        print("strands.models.ollama: " + str(strands_ollama.__file__))
    except BaseException as error:  # noqa: BLE001
        fail("import of strands-agents", error)
        print("Install it with: pip install \"strands-agents[ollama]\"")
        return 1
    try:
        import ollama as ollama_client  # noqa: F401 - imported to prove it resolves
        print("ollama client: " + package_version("ollama"))
    except BaseException as error:  # noqa: BLE001
        fail("import of the ollama client", error)
        return 1

    stage("Image")
    image_path = Path(args.image)
    if not image_path.is_absolute():
        image_path = root / image_path
    print("Path: " + str(image_path))
    print("Exists: " + str(image_path.is_file()))
    try:
        image_bytes = image_path.read_bytes()
    except BaseException as error:  # noqa: BLE001
        fail("read of the image", error)
        print("Pass the PNG path explicitly if the default moved: "
              + "python scripts/dump_extraction.py <path-to.png>")
        return 1
    print("Bytes: " + str(len(image_bytes)) + ", sha256="
          + hashlib.sha256(image_bytes).hexdigest()[:16])
    try:
        mime = ai_gate.validate_image(image_bytes, None)
    except BaseException as error:  # noqa: BLE001
        fail("image validation", error)
        return 1
    print("Sniffed type: " + mime)
    block = ai_gate.image_block(mime, image_bytes)
    print("Image block built by ai_gate.image_block: " + describe_block(block))

    schema = {
        "type": "object",
        "required": list(ai_gate.CANDIDATE_KEYS),
        "additionalProperties": False,
        "properties": {
            "kind": {"type": "string", "enum": list(ai_gate.KINDS)},
            "unit": {"type": ["string", "null"], "enum": list(ai_gate.UNITS)},
            "meter": {"type": ["string", "null"], "enum": list(ai_gate.METERS)},
            "mode": {"type": ["string", "null"], "enum": list(ai_gate.MODES)},
            "header_text": {"type": "string",
                            "maxLength": ai_gate.TEXT_LIMITS["header_text"]},
            "rows": {"type": "array", "maxItems": ai_gate.IMPORT_MAX_ROWS, "items": {
                "type": "object", "required": list(ai_gate.ROW_KEYS),
                "additionalProperties": False,
                "properties": {name: {"type": "string",
                                      "maxLength": ai_gate.TEXT_LIMITS[name]}
                               for name in ai_gate.ROW_KEYS}}},
        },
    }

    stage("Model call")
    captured, restore = capture_agent(ai_gate)
    response = None
    try:
        response = ai_gate._converse(
            ai_gate.EXTRACTION_PROMPT,
            max_tokens=ai_gate.DEFAULT_MAX_TOKENS,
            schema=schema,
            backend="strands",
            image=block,
        )
    except BaseException as error:  # noqa: BLE001
        fail("model call (ai_gate._converse on the strands backend)", error)
        failures += 1
    finally:
        restore()

    sent = captured.get("content")
    if isinstance(sent, str):
        print("Sent to Agent: a prompt string, no image (the text-only path)")
    elif isinstance(sent, list):
        print("Sent to Agent: a content-block list of " + str(len(sent)))
        for index, item in enumerate(sent):
            print("  [" + str(index) + "] " + describe_block(item))
    else:
        print("Sent to Agent: " + repr(sent))

    if isinstance(sent, list):
        texts = [b for b in sent if isinstance(b, dict) and "text" in b]
        if texts:
            print("\n--- exact prompt text ---")
            print(str(texts[0]["text"]))
            print("--- end prompt text ---")

    stage("Raw model text")
    raw_text = None
    if isinstance(captured.get("answer"), str):
        raw_text = captured["answer"]
    elif response is not None:
        try:
            raw_text = ai_gate._response_text(response)
        except BaseException as error:  # noqa: BLE001
            fail("reading the model text out of the response", error)
            failures += 1
    if raw_text is None:
        print("<no model text: the call above did not return one>")
        failures += 1
    else:
        print("Characters: " + str(len(raw_text)))
        print("--- exact model text, no truncation, no escaping ---")
        sys.stdout.write(raw_text)
        if not raw_text.endswith("\n"):
            sys.stdout.write("\n")
        print("--- end model text ---")

    candidate = None
    stage("Parse")
    if raw_text is None:
        print("Skipped: there is no text to parse.")
    else:
        try:
            candidate = ai_gate.parse_candidate(raw_text)
            print(json.dumps(candidate, ensure_ascii=False, indent=2))
        except BaseException as error:  # noqa: BLE001
            fail("parse_candidate", error)
            if isinstance(error, ai_gate.GateError):
                print("Reason code: " + str(error.reason))
            failures += 1

    stage("Gate")
    if candidate is None:
        print("Skipped: no candidate was parsed.")
    else:
        try:
            result = ai_gate.gate_candidate(
                candidate, dc_kwp=args.dc_kwp, ac_kw=args.ac_kw,
                today=datetime.now(ZoneInfo("Asia/Kolkata")).date(),
                backend="strands")
            print("Status: " + result.status)
            print("Reason code: " + str(result.reason or "none"))
            print("Rows: " + str(len(result.rows)))
            if result.notes:
                print("Notes: " + "; ".join(result.notes))
        except BaseException as error:  # noqa: BLE001
            fail("gate_candidate", error)
            failures += 1

    stage("Result")
    if failures:
        print(str(failures) + " stage(s) failed. The traceback above is the answer.")
        return 1
    print("Every stage completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
