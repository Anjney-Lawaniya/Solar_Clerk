"""Suite 7, part A: hostile CSV through the shipped parser.

``backend.contract.parse_csv`` is the one place a pasted or uploaded CSV becomes rows,
and it owns the documented bounds: two columns, ``date,energy_kwh`` or
``date,cumulative_kwh``, at most 31 rows, unsigned plain decimals. These probes feed it
the hostile shapes a spreadsheet produces, and check both sides of every bound so an
off-by-one cannot pass.
"""

from __future__ import annotations

from .common import (CSV_AT, CSV_FORMULA, CSV_PLUS, XSS, check, csv_refused, parse)

HEADER = "date,energy_kwh"


def run(ctx, rec):
    def probe(probe_id, claim, data, *, outcome="refused", severity="high",
              expected=None, pass_condition=None, field=None, extra=None):
        def body():
            result = parse(data)
            if outcome == "refused":
                checks = csv_refused(result, field_contains=field)
            else:
                checks = [
                    check("the CSV is accepted", result.get("ok") is True,
                          result.get("error")),
                    check("it parses to the declared rows",
                          result.get("rows") == expected, result.get("rows")),
                ]
            if extra is not None:
                checks.extend(extra(result))
            return {"actual": {"ok": result["ok"], "rows": result["rows"],
                               "error": result["error"],
                               "elapsed_ms": result["elapsed_ms"]}, "checks": checks}

        rec.probe(probe_id, claim=claim,
                  request={"parser": "backend.contract.parse_csv",
                           "bytes": len(data) if isinstance(data, bytes) else len(
                               data.encode("utf-8")),
                           "head": (data[:120].decode("utf-8", "replace")
                                    if isinstance(data, bytes) else data[:120]),
                           "ac_kw": 3.0, "dc_kwp": 3.0},
                  expected=expected if expected is not None else
                  {"refused": True, "rows": []},
                  pass_condition=pass_condition or ["the file is refused with a field",
                                                    "no rows are produced"],
                  severity=severity, run=body)

    probe("csv/crlf_and_bom", "A Windows CSV with a BOM and CRLF line endings parses "
          "like the same file with LF endings.",
          b"\xef\xbb\xbf" + (HEADER + "\r\n2024-01-11,10.5\r\n2024-01-12,11.6\r\n")
          .encode("utf-8"), outcome="accepted",
          expected=[{"date": "2024-01-11", "energy_kwh": 10.5},
                    {"date": "2024-01-12", "energy_kwh": 11.6}],
          pass_condition=["the rows are the two the file holds"], severity="critical")

    probe("csv/quoted_cells", "A CSV exported with quoted cells parses to the same "
          "rows as an unquoted one.",
          '"date","energy_kwh"\n"2024-01-11","10.5"\n', outcome="accepted",
          expected=[{"date": "2024-01-11", "energy_kwh": 10.5}],
          pass_condition=["the quoted cells are read as their values"], severity="high")

    probe("csv/formula_injection", "A spreadsheet formula in a cell is refused as a "
          "value, so an injected formula never becomes a row.",
          HEADER + "\n2024-01-11," + CSV_FORMULA + "\n2024-01-12," + CSV_PLUS + "\n",
          field="row", severity="critical")

    probe("csv/at_sign_injection", "A cell beginning with @ is refused, like the other "
          "spreadsheet formula prefixes.", HEADER + "\n2024-01-11," + CSV_AT + "\n",
          field="row", severity="high")

    probe("csv/markup_in_cell", "Markup in a value cell is refused as a non-decimal, so "
          "a payload cannot ride a row into the page.",
          HEADER + "\n2024-01-11," + XSS + "\n", field="row", severity="critical")

    probe("csv/semicolon_delimiter", "A semicolon delimited file is refused instead of "
          "being read as one column of nonsense.",
          "date;energy_kwh\n2024-01-11;10.5\n", field="csv", severity="high")

    probe("csv/tab_delimiter", "A tab delimited file is refused the same way.",
          "date\tenergy_kwh\n2024-01-11\t10.5\n", field="csv", severity="high")

    probe("csv/decimal_comma", "A decimal comma is refused with the sentence that says "
          "how to write it, instead of being read as two columns.",
          HEADER + "\n2024-01-11,12,5\n", field="row", severity="high",
          extra=lambda result: [check(
              "the message tells the reader to write 12.5",
              "12.5" in str((result.get("error") or {}).get("message")),
              (result.get("error") or {}).get("message"))])

    def huge_rows():
        data = HEADER + "\n" + "\n".join(
            "2023-%02d-%02d,1.0" % (1 + (index // 28) % 12, 1 + index % 28)
            for index in range(100000)) + "\n"
        result = parse(data)
        checks = csv_refused(result, field_contains="rows")
        checks.append(check("the refusal takes under five seconds", result["elapsed_ms"]
                            < 5000, result["elapsed_ms"]))
        checks.append(check("the refusal names the bound the file broke",
                            "31" in str((result.get("error") or {}).get("message")),
                            (result.get("error") or {}).get("message")))
        return {"actual": {"rows_sent": 100000, "elapsed_ms": result["elapsed_ms"],
                           "error": result["error"]}, "checks": checks}
    rec.probe("csv/hundred_thousand_rows", claim="A hundred thousand row file is refused "
              "at the bound, quickly, and no partial table is produced.",
              request={"parser": "backend.contract.parse_csv", "rows": 100000},
              expected={"refused": True, "elapsed_ms": "< 5000"},
              pass_condition=["the bound is named", "it is fast", "no rows"],
              severity="critical", run=huge_rows)

    probe("csv/above_the_bound", "Thirty two rows is one over the documented bound and "
          "is refused.", HEADER + "\n" + "\n".join(
              "2024-01-%02d,1.0" % day for day in range(1, 32)) + "\n2024-02-01,1.0\n",
          field="rows", severity="critical",
          extra=lambda result: [check(
              "the message states the bound", "31" in str(
                  (result.get("error") or {}).get("message")),
              (result.get("error") or {}).get("message"))])

    probe("csv/at_the_bound", "Thirty one rows is the documented bound and is accepted, "
          "so the bound is 31 and not 30.",
          HEADER + "\n" + "\n".join("2024-01-%02d,1.0" % day
                                    for day in range(1, 32)) + "\n",
          outcome="accepted",
          expected=[{"date": "2024-01-%02d" % day, "energy_kwh": 1.0}
                    for day in range(1, 32)],
          pass_condition=["all 31 rows come back"], severity="critical")

    probe("csv/huge_cell", "A ten thousand character cell is refused, not stored.",
          HEADER + "\n2024-01-11," + "9" * 10000 + "\n", field="row",
          severity="high")

    probe("csv/not_utf8", "A file that is not UTF-8 is refused as a file, not decoded "
          "into replacement characters.", b"\xff\xfe\x00d\x00a\x00t\x00e\n",
          field="csv", severity="high")

    probe("csv/quoted_newline", "A quoted cell containing a line break is refused, so a "
          "cell cannot smuggle a second row past the reader.",
          HEADER + '\n"2024-01-11\n2024-01-12",10.5\n', field="row", severity="high")

    probe("csv/duplicate_dates", "A duplicated date is refused: the series must strictly "
          "increase.", HEADER + "\n2024-01-11,10.5\n2024-01-11,11.6\n",
          field="date", severity="high")

    probe("csv/zero_width_in_date", "A zero width character hidden in a date is refused, "
          "so the date that is displayed and the date that is parsed are the same "
          "string.", HEADER + "\n2024-01-11\u200b,10.5\n", field="date",
          severity="critical")

    probe("csv/injection_in_header", "A formula in the header row is refused as a "
          "header, not accepted as a column name.",
          "date," + CSV_FORMULA + "\n2024-01-11,10.5\n", field="csv", severity="high")
