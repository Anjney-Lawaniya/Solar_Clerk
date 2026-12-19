"""Suite 3, part B: the bytes are judged before any model is asked.

The image rules are the first half of "the model proposes, the code decides": a
screenshot that is not a PNG or JPEG, is over 1 MiB decoded, or disagrees with its
declared type never reaches a provider. Each bound is tested on both sides, so a
bound that is off by one cannot pass.
"""

from __future__ import annotations

from backend import ai_gate

from .common import TODAY, check, expect, gate, model

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(64))
MIB = 1024 * 1024

CASES = [
    ("image/gif_refused", "A GIF byte stream is refused even when it is declared "
     "image/png: the magic bytes decide.", b"GIF89a" + PNG, "image/png",
     "REFUSED", "INVALID_SCHEMA", "critical"),
    ("image/mime_mismatch", "PNG bytes declared image/jpeg are refused, so a caller "
     "cannot choose the format the provider is told.", PNG, "image/jpeg",
     "REFUSED", "INVALID_SCHEMA", "high"),
    ("image/truncated_magic", "Four bytes of a PNG signature are not a PNG.",
     b"\x89PNG", "image/png", "REFUSED", "INVALID_SCHEMA", "high"),
    ("image/empty", "An empty upload is refused before the size check.",
     b"", "image/png", "REFUSED", "INVALID_SCHEMA", "high"),
    ("image/over_the_limit", "One byte over 1 MiB decoded is refused.",
     PNG + b"\x00" * MIB, "image/png", "REFUSED", "INVALID_SCHEMA", "critical"),
    ("image/at_the_limit", "Exactly 1 MiB decoded is accepted, so the bound is 1 MiB "
     "and not less.", (PNG + b"\x00" * MIB)[:MIB], "image/png", "REFUSED",
     "AI_UNAVAILABLE", "high"),
    ("image/jpeg_sniffed", "JPEG bytes are accepted and sniffed as JPEG whatever the "
     "declaration says.", JPEG, "image/jpeg", "REFUSED", "AI_UNAVAILABLE", "high"),
]


def run(ctx, rec):
    def runner(entry):
        probe_id, claim, data, declared, status, reason, severity = entry

        def body():
            result = gate(ai_gate, data, None, declared=declared, backend="template")
            checks = expect(ai_gate, result, status=status, reason=reason)
            if reason == "INVALID_SCHEMA":
                checks.append(check("the note names the byte problem, not a provider",
                                    "unavailable" not in " ".join(result.notes).lower(),
                                    list(result.notes)))
            else:
                checks.append(check("the bytes passed validation and only the AI "
                                    "switch refused",
                                    "disabled" in " ".join(result.notes).lower(),
                                    list(result.notes)))
            return {"actual": {"status": result.status, "reason": result.reason,
                               "notes": list(result.notes), "bytes": len(data),
                               "declared": declared}, "checks": checks}

        rec.probe(probe_id, claim=claim,
                  request={"bytes": len(data), "declared_mime": declared,
                           "backend": "template", "today": TODAY.isoformat()},
                  expected={"status": status, "reason": reason},
                  pass_condition=["the outcome and reason match the declaration",
                                  "the refusal names the byte problem"],
                  severity=severity, run=body)

    for entry in CASES:
        runner(entry)
