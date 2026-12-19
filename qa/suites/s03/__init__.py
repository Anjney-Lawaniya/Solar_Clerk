"""Suite 3: model responses, the Strands and qwen3-vl path.

Six parts, in this order because the last two read what the first four recorded:

    parser      the model's answer through the real parser and gate: every refusal
                reason, every schema key, every bound, both provider paths
    images      the bytes judged before any model is asked, each bound on both sides
    fixtures    the ten generated screenshots, each with a written-down answer, then
                the same ten through POST /v1/imports, and the live call as SKIPPED
    brief       the second model path: phrase IDs only, no number the model wrote
    regression  the shipped recorded extraction, pinned by hash on both paths
    meta        coverage of every documented value, and proof each assertion can fail

No live model call: Bedrock is closed at the account level. The parser, the gate, the
byte checks and the refusal path are the real shipped code, and the answers are exact
inputs this suite wrote down, so the suite is deterministic without a provider.
"""

from __future__ import annotations

from . import brief, fixtures, images, meta, parser, regression

PARTS = (parser, images, fixtures, brief, regression, meta)

SUITE = {
    "number": 3,
    "id": "s03_model_responses",
    "title": "Model responses",
    "module": "qa.suites.s03",
    "built": True,
    "requires": [],
    "covers": "ten generated image fixtures with written-down model answers through "
              "the real parser and gate, every refusal reason and every schema bound, "
              "both provider paths with no SDK installed, the brief path where the "
              "model may not write a number, the shipped recorded extraction pinned "
              "by hash, and a live call recorded as SKIPPED because Bedrock is closed "
              "at the account level",
}


def run(ctx, rec):
    for part in PARTS:
        part.run(ctx, rec)
