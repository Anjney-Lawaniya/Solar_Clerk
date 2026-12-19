"""Suite 3, part E: the recorded extraction that ships with the build.

The page offers a recorded extraction as a fixture beside it: ``lab/sample.csv`` is
the seven rows a local Strands and qwen3-vl run produced, and ``lab/image-table-ok.png``
is the table it read. These probes pin both files by hash, and pin the table that the
gate derives from those rows, so a change to the parser, the gate or the fixture shows
up as a different hash instead of a quiet drift.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from backend import ai_gate
from backend.contract import parse_csv

from .common import TODAY, check, expect, gate

#: Pinned on the commit this suite was written against.
CSV_SHA256 = "761ae71e6d776f658b50ebfa1698fad99db6a33c17fd6eab0c47130ce04b1707"
TABLE_SHA256 = "761d314b7d12bf07258b82281dd9f1ec839af26421bd8c11db6585858533ebbe"
PNG_SHA256 = "97e8541a1ac45309824314157e57d070d0134fa660d659b1e0f19bcb7dfa2fd4"
PNG_BYTES = 86982
COPIES = ("web/public/lab", "solar-clerk-recorded/web/public/lab")
ROWS = [{"date": "2024-01-11", "energy_kwh": 10.5},
        {"date": "2024-01-12", "energy_kwh": 11.6},
        {"date": "2024-01-13", "energy_kwh": 8.9},
        {"date": "2024-01-14", "energy_kwh": 11.3},
        {"date": "2024-01-15", "energy_kwh": 12.0},
        {"date": "2024-01-16", "energy_kwh": 11.5},
        {"date": "2024-01-17", "energy_kwh": 13.8}]


def table_hash(rows) -> str:
    text = json.dumps(list(rows), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def run(ctx, rec):
    repo = Path(ctx.repo)

    def csv_hash():
        observed = {}
        checks = []
        for copy in COPIES:
            path = repo / copy / "sample.csv"
            if not path.is_file():
                checks.append(check("the recorded CSV ships at " + copy, False,
                                    "missing"))
                continue
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            observed[copy] = digest[:16]
            checks.append(check("the recorded CSV hashes to the pinned value (" + copy
                                + ")", digest == CSV_SHA256, digest[:16]))
        return {"actual": observed, "checks": checks}
    rec.probe("regression/recorded_csv_hash", claim="The recorded extraction CSV ships "
              "unchanged in both builds, byte for byte.",
              request={"files": [copy + "/sample.csv" for copy in COPIES],
                       "pinned_sha256": CSV_SHA256},
              expected={"sha256": CSV_SHA256},
              pass_condition=["every shipped copy hashes to the pinned value"],
              severity="high", run=csv_hash)

    def png_hash():
        path = repo / "web/public/lab/image-table-ok.png"
        data = path.read_bytes() if path.is_file() else b""
        return {"actual": {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()},
                "checks": [
                    check("the recorded screenshot hashes to the pinned value",
                          hashlib.sha256(data).hexdigest() == PNG_SHA256,
                          hashlib.sha256(data).hexdigest()[:16]),
                    check("the recorded screenshot is the pinned size",
                          len(data) == PNG_BYTES, len(data)),
                    check("the recorded screenshot is still a PNG",
                          ai_gate.sniff_image_type(data) == "image/png",
                          ai_gate.sniff_image_type(data)),
                ]}
    rec.probe("regression/recorded_png_hash", claim="The recorded screenshot is the same "
              "file the recorded rows were read from.",
              request={"file": "web/public/lab/image-table-ok.png",
                       "pinned_sha256": PNG_SHA256, "pinned_bytes": PNG_BYTES},
              expected={"sha256": PNG_SHA256, "bytes": PNG_BYTES},
              pass_condition=["hash, size and magic bytes all match"], severity="high",
              run=png_hash)

    def parsed_table():
        data = (repo / "web/public/lab/sample.csv").read_bytes()
        parsed = parse_csv(data, ac_kw=3.0, dc_kwp=3.0)
        rows = [{"date": row.date, "energy_kwh": row.energy_kwh} for row in parsed.rows]
        return {"actual": {"rows": rows, "table_sha256": table_hash(rows),
                           "mode": parsed.mode},
                "checks": [
                    check("the CSV parses to the seven pinned rows", rows == ROWS, rows),
                    check("the table hashes to the pinned value",
                          table_hash(rows) == TABLE_SHA256, table_hash(rows)[:16]),
                    check("the header is read as an interval series",
                          parsed.mode == "interval", parsed.mode),
                ]}
    rec.probe("regression/recorded_table_parsed", claim="The recorded CSV still parses "
              "to the same table: seven interval rows, same hash.",
              request={"file": "web/public/lab/sample.csv", "ac_kw": 3.0, "dc_kwp": 3.0},
              expected={"rows": ROWS, "table_sha256": TABLE_SHA256},
              pass_condition=["the parsed rows equal the pinned rows",
                              "their hash equals the pinned hash"],
              severity="critical", run=parsed_table)

    def table_through_gate():
        data = (repo / "web/public/lab/sample.csv").read_bytes()
        parsed = parse_csv(data, ac_kw=3.0, dc_kwp=3.0)
        answer = json.dumps({"kind": "table", "unit": "kWh", "meter": "ac_generation",
                             "mode": "interval",
                             "header_text": "Daily AC Generation (kWh)",
                             "rows": [{"date": row.date, "value": ("%g" % row.energy_kwh),
                                       "source_text": row.date + " "
                                       + ("%g" % row.energy_kwh)}
                                      for row in parsed.rows]})
        png = (repo / "web/public/lab/image-table-ok.png").read_bytes()
        result = gate(ai_gate, png, answer)
        rows = result.to_wire()["rows"]
        return {"actual": {"status": result.status, "table_sha256": table_hash(rows),
                           "rows": rows},
                "checks": expect(ai_gate, result, status="REVIEW_REQUIRED",
                                 rows=ROWS) + [
                    check("the gated table hashes to the same value as the CSV",
                          table_hash(rows) == TABLE_SHA256, table_hash(rows)[:16])]}
    rec.probe("regression/recorded_table_gated", claim="The recorded answer, gated "
              "against the recorded screenshot, still produces the same table hash, so "
              "the two paths through the parser agree.",
              request={"image": "web/public/lab/image-table-ok.png",
                       "answer": "the seven rows as a candidate",
                       "today": TODAY.isoformat()},
              expected={"status": "REVIEW_REQUIRED", "table_sha256": TABLE_SHA256},
              pass_condition=["the gate returns the pinned rows",
                              "their hash equals the CSV hash"],
              severity="critical", run=table_through_gate)
