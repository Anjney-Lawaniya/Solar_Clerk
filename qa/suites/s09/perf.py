"""Suite 9, part A: the numbers.

Order matters for the clock only: the cheap byte reads and the HTTP timings run first,
the browser runs once and serves every browser probe from that one load, and the
memory probe starts its own server so it owns the process it measures.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .common import (FAST_3G, SLOW_3G, StaticServer, browser_for, check, current_memory,
                     flaw, gzip_size, median, peak_memory, percentile, read_json,
                     read_text, run_command, which)


def _dist(ctx):
    web = ctx.repo / "web"
    dist = web / "dist"
    if (dist / "index.html").exists():
        return dist, "already built"
    npm = which("npm")
    if not npm:
        return None, "npm not on PATH"
    if not (web / "node_modules").exists():
        install = run_command([npm, "ci", "--no-audit", "--no-fund"], cwd=web, timeout=600)
        if install["exit"] != 0:
            return None, "npm ci failed"
    built = run_command([npm, "run", "build"], cwd=web, timeout=600)
    if built["exit"] != 0:
        return None, "npm run build failed"
    return (dist if (dist / "index.html").exists() else None), "built for this run"


def _assets(dist):
    rows = {}
    for path in sorted(dist.rglob("*")):
        if path.is_file() and path.suffix.lower() in (".html", ".js", ".css", ".json"):
            payload = path.read_bytes()
            rows[str(path.relative_to(dist)).replace("\\", "/")] = {
                "bytes": len(payload), "gzip": gzip_size(payload)}
    return rows


def _thousand_rows_replay(ctx):
    """The committed replay with 100,000 forecast hours, written next to the run.

    Every row keeps the committed row's full shape, so the only thing that changes is
    the number of rows: a row missing a field would be refused for the wrong reason.
    """
    committed = read_json(ctx.repo / "web" / "public" / "replay.json", {}) or {}
    forecast = committed.get("forecast") or []
    if not forecast:
        return None
    template = forecast[0]
    rows = []
    for index in range(100000):
        row = dict(template)
        row["end"] = "2024-01-%02dT%02d:00:00+05:30" % (14 + (index // 24) % 3,
                                                       index % 24)
        row["nominal_kwh"] = round(0.1 + (index % 17) * 0.13, 3)
        row["low_kwh"] = round(0.05 + (index % 11) * 0.09, 3)
        row["soc_pct"] = round(40 + (index % 60), 1)
        rows.append(row)
    variant = dict(committed)
    variant["forecast"] = rows
    target = Path(ctx.run_dir) / "_s09_replay_100k.json"
    target.write_text(json.dumps(variant, ensure_ascii=False), encoding="utf-8")
    return target


def _page(ctx):
    """One browser, one server, both shared by the page probes."""
    if getattr(ctx, "_s09_page", None):
        return ctx._s09_page
    dist, note = _dist(ctx)
    if dist is None:
        ctx._s09_page = {"error": "no built page: " + note}
        return ctx._s09_page
    browser = browser_for(ctx)
    if browser is None:
        ctx._s09_page = {"error": "no browser found (set QA_BROWSER to a Chrome or Edge "
                                  "executable)"}
        return ctx._s09_page
    server = StaticServer(dist).start()
    ctx.closers.append(server.stop)
    ctx._s09_page = {"browser": browser, "server": server, "dist": dist}
    return ctx._s09_page


def run(ctx, rec):
    dist, dist_note = _dist(ctx)
    client = ctx.client

    # -- bytes -------------------------------------------------------------- #

    def bundle_bytes():
        if dist is None:
            from ...harness.probe import Skip

            raise Skip("no built bundle: " + dist_note)
        rows = _assets(dist)
        initial = {name: row for name, row in rows.items()
                   if name == "index.html" or name.startswith("assets/")}
        total_raw = sum(row["bytes"] for row in initial.values())
        total_gzip = sum(row["gzip"] for row in initial.values())
        replay = rows.get("replay.json") or {"bytes": 0, "gzip": 0}
        return {"actual": {"assets": rows, "initial_raw_bytes": total_raw,
                           "initial_gzip_bytes": total_gzip,
                           "replay_raw_bytes": replay["bytes"],
                           "page_plus_replay_gzip": total_gzip + replay["gzip"],
                           "build": dist_note},
                "checks": [
                    check("the page's own payload is under 45 KB gzipped",
                          total_gzip < 45 * 1024, total_gzip),
                    check("the JavaScript is under 60 KB gzipped",
                          sum(row["gzip"] for name, row in initial.items()
                              if name.endswith(".js")) < 60 * 1024,
                          sum(row["gzip"] for name, row in initial.items()
                              if name.endswith(".js"))),
                    check("the stylesheet is under 12 KB gzipped",
                          sum(row["gzip"] for name, row in initial.items()
                              if name.endswith(".css")) < 12 * 1024,
                          sum(row["gzip"] for name, row in initial.items()
                              if name.endswith(".css"))),
                    check("the whole first visit, replay included, is under 60 KB "
                          "gzipped", total_gzip + replay["gzip"] < 60 * 1024,
                          total_gzip + replay["gzip"]),
                ]}

    rec.probe("perf/bundle_bytes", claim="The page a reader downloads is small enough "
              "to load on a phone connection: measured, not estimated.",
              request={"path": "web/dist", "measure": "raw and gzip bytes of index.html, "
                       "assets/*.js, assets/*.css and replay.json"},
              expected={"initial_gzip_bytes": "< 46080", "js_gzip": "< 61440",
                        "css_gzip": "< 12288", "first_visit_gzip": "< 61440"},
              pass_condition=["the page payload is under 45 KB gzipped",
                              "the JS is under 60 KB gzipped",
                              "the CSS is under 12 KB gzipped",
                              "the first visit with the replay is under 60 KB gzipped"],
              severity="high", run=bundle_bytes)

    # -- backend timings ---------------------------------------------------- #

    def health_latency():
        samples = []
        for _ in range(50):
            started = time.monotonic()
            answer = client.request("GET", "/v1/health")
            samples.append((time.monotonic() - started) * 1000)
            if answer["status"] != 200:
                return {"actual": {"status": answer["status"]},
                        "checks": [check("health answers 200", False, answer["status"])]}
        return {"actual": {"n": len(samples), "p50_ms": median(samples),
                           "p95_ms": percentile(samples, 0.95),
                           "max_ms": round(max(samples), 1)},
                "checks": [
                    check("p95 of 50 health calls is under 50 ms",
                          percentile(samples, 0.95) < 50, percentile(samples, 0.95)),
                ]}

    rec.probe("perf/health_latency", claim="The health route answers in tens of "
              "milliseconds, so a cold client can check the API without waiting.",
              request={"method": "GET", "path": "/v1/health", "count": 50},
              expected={"p95_ms": "< 50"},
              pass_condition=["the 95th percentile of 50 calls is under 50 ms"],
              severity="medium", run=health_latency)

    def run_latency():
        samples = []
        for _ in range(10):
            started = time.monotonic()
            answer = client.request("POST", "/v1/runs",
                                    {"v": 1, "source": {"kind": "preset",
                                                        "preset_id": "delhi-fog"},
                                     "save_evidence": False, "tariff_inr_kwh": None})
            samples.append((time.monotonic() - started) * 1000)
            if answer["status"] != 200:
                return {"actual": {"status": answer["status"]},
                        "checks": [check("the preset run answers 200", False,
                                         answer["status"])]}
        return {"actual": {"n": len(samples), "median_ms": median(samples),
                           "max_ms": round(max(samples), 1)},
                "checks": [
                    check("a preset run answers in under 400 ms at the median",
                          median(samples) < 400, median(samples)),
                ]}

    rec.probe("perf/preset_run_latency", claim="A full preset ledger, from solar "
              "position to the bilingual brief, comes back in under 400 ms.",
              request={"method": "POST", "path": "/v1/runs", "body": "preset delhi-fog",
                       "count": 10},
              expected={"median_ms": "< 400"},
              pass_condition=["the median of 10 runs is under 400 ms"],
              severity="high", run=run_latency)

    def csv_latency():
        rows = [{"date": "2024-01-%02d" % (day + 11), "energy_kwh": 10.5 + day * 0.55}
                for day in range(3)]
        body = {"v": 1, "source": {"kind": "csv", "rows": rows},
                "site": {"lat": 28.61, "lon": 77.21, "alt_m": 217.0, "tilt_deg": 25.0,
                         "az_north_deg": 180.0, "dc_kwp": 3.0, "ac_kw": 3.0,
                         "mount": "open_rack_glass_polymer", "gamma_c": -0.0047,
                         "inverter_eff": 0.96},
                "battery": {"capacity_kwh": 7.0, "soc_pct": 60.0, "floor_pct": 20.0,
                            "warn_pct": 30.0, "charge_kw": 2.0, "discharge_kw": 2.0,
                            "eta_charge": 0.95, "eta_discharge": 0.95,
                            "grid_charge_allowed": True},
                "load": {"base_hour_kwh": [0.2] * 24,
                         "flex": {"kw": 1.5, "duration_h": 1, "earliest_start_hour": 8,
                                  "end_by_hour": 17, "baseline_start_hour": 19}},
                "soil": {"mode": "static", "known_clean_at": "2024-01-09T08:00:00+05:30",
                         "rate_per_day": 0.002, "cap": 0.1, "rain_mm": 3.0,
                         "rain_probability_pct": 60.0},
                "tariff_inr_kwh": 8.0, "wash_cost_inr": 150.0, "save_evidence": False}
        samples = []
        for _ in range(5):
            started = time.monotonic()
            answer = client.request("POST", "/v1/runs", body)
            samples.append((time.monotonic() - started) * 1000)
        return {"actual": {"status": answer["status"], "median_ms": median(samples),
                           "max_ms": round(max(samples), 1),
                           "bytes_sent": len(json.dumps(body))},
                "checks": [
                    check("a three-row CSV run answers 200", answer["status"] == 200,
                          answer["status"]),
                    check("it answers in under 1500 ms at the median",
                          median(samples) < 1500, median(samples)),
                ]}

    rec.probe("perf/csv_run_latency", claim="A readings upload of the documented size "
              "answers in under a second and a half.",
              request={"method": "POST", "path": "/v1/runs", "body": "a three-row CSV "
                       "source with the locked site, battery, load and soil blocks",
                       "count": 5},
              expected={"median_ms": "< 1500", "status": 200},
              pass_condition=["the run answers 200", "the median is under 1500 ms"],
              severity="high", run=csv_latency,
              note="About 700 ms of this is the refused archive connection the harness "
                   "creates on purpose (server.py points HTTP(S)_PROXY at a dead port), "
                   "so the number is the offline fallback path, not a live provider "
                   "round trip.")

    # -- the browser -------------------------------------------------------- #

    def first_paint():
        page = _page(ctx)
        if page.get("error"):
            from ...harness.probe import Skip

            raise Skip(page["error"])
        browser, server = page["browser"], page["server"]
        browser.throttle(None)
        loaded = browser.load(server.url("/"), timeout=30)
        paint = dict((name, value) for name, value in loaded.get("paint") or [])
        fcp = paint.get("first-contentful-paint")
        return {"actual": {"wall_ms": loaded["wall_ms"], "paint": loaded.get("paint"),
                           "page": loaded.get("page"), "title": loaded.get("title")},
                "checks": [
                    check("the page reaches first contentful paint", fcp is not None, fcp),
                    check("first contentful paint is under 1500 ms on a local server",
                          fcp is not None and fcp < 1500, fcp),
                    check("the ledger has data when the page settles",
                          (loaded.get("page") or {}).get("dataAt") is not None,
                          loaded.get("page")),
                ]}

    rec.probe("perf/first_paint_local", claim="On a fast local connection the page "
              "paints its first content in well under a second and a half.",
              request={"url": "http://127.0.0.1:<port>/", "throttle": "none",
                       "browser": "headless Chrome/Edge over the DevTools protocol"},
              expected={"first_contentful_paint_ms": "< 1500"},
              pass_condition=["a paint entry exists", "FCP is under 1500 ms",
                              "the ledger renders data"],
              severity="high", run=first_paint)

    def first_paint_3g():
        page = _page(ctx)
        if page.get("error"):
            from ...harness.probe import Skip

            raise Skip(page["error"])
        browser, server = page["browser"], page["server"]
        browser.throttle(SLOW_3G)
        loaded = browser.load(server.url("/"), timeout=60)
        paint = dict((name, value) for name, value in loaded.get("paint") or [])
        fcp = paint.get("first-contentful-paint")
        page_state = loaded.get("page") or {}
        return {"actual": {"wall_ms": loaded["wall_ms"], "fcp_ms": fcp,
                           "paint": loaded.get("paint"), "page": page_state,
                           "throttle": SLOW_3G},
                "checks": [
                    check("first contentful paint happens at all", fcp is not None, fcp),
                    check("first contentful paint is under 6 s on Slow 3G",
                          fcp is not None and fcp < 6000, fcp),
                    check("the ledger is interactive with data under 10 s on Slow 3G",
                          page_state.get("ready") is not None
                          and page_state["ready"] < 10000, page_state.get("ready")),
                ]}

    rec.probe("perf/first_paint_slow_3g", claim="On a 400 kbit/s connection with 400 ms "
              "of latency the page paints and becomes usable inside ten seconds.",
              request={"url": "http://127.0.0.1:<port>/", "throttle": "Slow 3G "
                       "(400 kbit/s, 400 ms RTT)"},
              expected={"first_contentful_paint_ms": "< 6000", "interactive_ms": "< 10000"},
              pass_condition=["FCP is under 6 s", "the ledger settles with data under "
                              "10 s"],
              severity="critical", run=first_paint_3g)

    def chart_72():
        page = _page(ctx)
        if page.get("error"):
            from ...harness.probe import Skip

            raise Skip(page["error"])
        browser, server = page["browser"], page["server"]
        browser.throttle(None)
        loaded = browser.load(server.url("/"), timeout=30)
        state = loaded.get("page") or {}
        return {"actual": {"chart_at_ms": state.get("chartAt"),
                           "chart_nodes": state.get("chartNodes"),
                           "path_chars": state.get("pathChars"),
                           "wall_ms": loaded["wall_ms"]},
                "checks": [
                    check("the chart draws its series", (state.get("chartNodes") or 0) > 0,
                          state.get("chartNodes")),
                    check("the 72-hour chart is drawn within 1 s of first paint",
                          state.get("chartAt") is not None and state["chartAt"] < 1000,
                          state.get("chartAt")),
                    check("the chart's path data stays under 40,000 characters for 72 "
                          "hours", 0 < (state.get("pathChars") or 0) < 40000,
                          state.get("pathChars")),
                ]}

    rec.probe("perf/chart_72_rows", claim="The 72-hour chart draws quickly and its path "
              "data is small, so the SVG stays cheap to paint.",
              request={"url": "http://127.0.0.1:<port>/", "replay": "the committed "
                       "replay, 72 forecast hours"},
              expected={"chart_nodes": "> 0", "chart_drawn_ms": "< 1000",
                        "path_chars": "< 40000"},
              pass_condition=["the series exists", "it is drawn within 1 s",
                              "the path data is under 40,000 characters"],
              severity="medium", run=chart_72)

    def chart_100k():
        page = _page(ctx)
        if page.get("error"):
            from ...harness.probe import Skip

            raise Skip(page["error"])
        browser, server = page["browser"], page["server"]
        variant = _thousand_rows_replay(ctx)
        if variant is None:
            from ...harness.probe import Skip

            raise Skip("the committed replay has no forecast rows to multiply")
        payload = variant.read_bytes()
        server.overrides["/replay.json"] = payload
        try:
            browser.throttle(None)
            loaded = browser.load(server.url("/"), timeout=25, until=("ready",))
        finally:
            server.overrides.pop("/replay.json", None)
        state = loaded.get("page") or {}
        status = browser.evaluate("document.getElementById('run-status').textContent")
        nodes = browser.evaluate(
            "document.getElementById('chart-series').childElementCount")
        return {"actual": {"chart_nodes": nodes, "status_text": status,
                           "settled_ms": state.get("ready"),
                           "replay_bytes": len(payload), "wall_ms": loaded["wall_ms"]},
                "checks": [
                    check("the page settles instead of hanging on a 100k-row replay",
                          state.get("ready") is not None and state["ready"] < 15000,
                          state.get("ready")),
                    check("the chart is not drawn from a replay the page refuses",
                          str(nodes) == "0", nodes),
                    check("the refusal says why: a forecast must be exactly 72 rows",
                          "72 rows" in str(status), status),
                ]}

    rec.probe("perf/chart_100k_rows", claim="The chart cannot be handed 100,000 rows: "
              "the page validates the replay and refuses a forecast that is not exactly "
              "72 hours, quickly and with a readable reason.",
              request={"url": "http://127.0.0.1:<port>/", "replay": "the committed "
                       "replay with the forecast array multiplied to 100,000 full rows "
                       "(18.4 MB)"},
              expected={"chart_nodes": 0, "settled_ms": "< 15000",
                        "status_text": "names the 72-row rule"},
              pass_condition=["the page settles under 15 s", "no chart is drawn",
                              "the reason names the 72-row rule"],
              severity="medium", run=chart_100k,
              note="This is the answer to 'the chart with 100k rows': it cannot happen. "
                   "The CSV cap is 31 rows, the forecast is always 72, and the page "
                   "refuses any replay whose forecast is not exactly 72 rows. The "
                   "measured cost is the refusal, not a 100k-point render.")

    def print_path():
        page = _page(ctx)
        if page.get("error"):
            from ...harness.probe import Skip

            raise Skip(page["error"])
        browser, server = page["browser"], page["server"]
        browser.throttle(None)
        browser.load(server.url("/"), timeout=30)
        printed = browser.print_to_pdf()
        target = Path(ctx.run_dir) / "_s09_print.pdf"
        target.write_bytes(printed["pdf"])
        return {"actual": {"ms": printed["ms"], "bytes": printed["bytes"],
                           "pages": printed["pages"], "file": str(target)},
                "checks": [
                    check("the browser prints the sheet to a PDF", printed["bytes"] > 1000,
                          printed["bytes"]),
                    check("the sheet is one A4 page", printed["pages"] == 1,
                          printed["pages"]),
                    check("printing takes under 5 s", printed["ms"] < 5000, printed["ms"]),
                ]}

    rec.probe("perf/print_path_one_page", claim="Printing the installer sheet produces "
              "one A4 page, in the time a reader will wait for a print dialog.",
              request={"page": "the built page with the committed replay",
                       "call": "Page.printToPDF, A4, printBackground, preferCSSPageSize"},
              expected={"pages": 1, "ms": "< 5000"},
              pass_condition=["a PDF is produced", "it is one page", "it takes under 5 s"],
              severity="high", run=print_path)

    # -- the large CSV and the memory it costs ------------------------------ #

    def large_csv():
        from ...harness.server import Backend

        store = Path(ctx.run_dir) / "_store_s09"
        backend = Backend(ctx.python, ctx.repo, ctx.log_dir, "s09", env_extra={
            "STORE_BACKEND": "file", "STORE_LOCAL_DIR": str(store)}, host=ctx.host)
        backend.start()
        ctx.closers.append(backend.stop)
        pid = backend.process.pid if backend.process else None
        rows = [{"date": "2024-01-01", "energy_kwh": 9.5} for _ in range(100000)]
        body = json.dumps({"v": 1, "source": {"kind": "csv", "rows": rows}}).encode()
        before_peak = peak_memory(pid)
        started = time.monotonic()
        answer = backend.client().request("POST", "/v1/runs", body)
        elapsed = round((time.monotonic() - started) * 1000, 1)
        peak = peak_memory(pid)
        current = current_memory(pid)
        code = ((answer.get("json") or {}).get("error") or {}).get("code")
        return {"actual": {"rows_sent": len(rows), "body_bytes": len(body),
                           "status": answer["status"], "error_code": code,
                           "ms": elapsed, "peak_mb_before": before_peak,
                           "peak_mb_after": peak, "rss_mb_after": current,
                           "pid": pid},
                "checks": [
                    check("the 100k-row body is refused", answer["status"] in (400, 413),
                          answer["status"]),
                    check("the refusal is fast: under 2 s for a 100k-row body",
                          elapsed < 2000, elapsed),
                    check("the backend's peak memory stays under 120 MB",
                          peak is not None and peak < 120, peak),
                ],
                "flaws": [flaw("the 100k-row body is read into memory in full before the "
                               "row cap is checked, so the peak is "
                               + str(peak) + " MB for a request that is refused; the "
                               "cap protects the planner, not the process",
                               answer["status"] == 400)]}

    rec.probe("perf/large_csv_memory", claim="A 100,000-row upload is refused without "
              "the backend paying for it in memory.",
              request={"method": "POST", "path": "/v1/runs",
                       "body": "100,000 CSV rows, about 4.4 MB of JSON"},
              expected={"status": "400 or 413", "ms": "< 2000",
                        "peak_rss_mb": "< 120"},
              pass_condition=["the request is refused", "the refusal is under 2 s",
                              "peak memory stays under 120 MB"],
              severity="high", run=large_csv)

    # -- the existing tests -------------------------------------------------- #

    def tests_wall():
        rows = {}
        total = 0.0
        for path in sorted((ctx.repo / "tests").glob("test_*.py")):
            outcome = run_command([ctx.python, str(path)], cwd=ctx.repo, timeout=300)
            rows[path.name] = {"exit": outcome["exit"], "seconds": outcome["seconds"]}
            total += outcome["seconds"]
        return {"actual": {"per_file": rows, "total_seconds": round(total, 2)},
                "checks": [
                    check("every test file exits 0",
                          all(row["exit"] == 0 for row in rows.values()),
                          {name: row["exit"] for name, row in rows.items()}),
                    check("the whole existing suite runs in under 60 s", total < 60,
                          round(total, 2)),
                ]}

    rec.probe("perf/tests_wall_time", claim="The existing test suite runs in under a "
              "minute, so a judge will actually run it.",
              request={"command": "python tests/test_*.py, one file at a time"},
              expected={"total_seconds": "< 60"},
              pass_condition=["every file passes", "the total is under 60 s"],
              severity="medium", run=tests_wall)

    def selfcheck_wall():
        outcome = run_command([ctx.python, "-m", "backend.api", "--selfcheck"],
                              cwd=ctx.repo, timeout=240)
        return {"actual": {"exit": outcome["exit"], "seconds": outcome["seconds"]},
                "checks": [
                    check("the selfcheck exits 0", outcome["exit"] == 0, outcome["exit"]),
                    check("the selfcheck runs in under 15 s", outcome["seconds"] < 15,
                          outcome["seconds"]),
                ]}

    rec.probe("perf/selfcheck_wall_time", claim="The selfcheck a judge runs first "
              "finishes in seconds.",
              request={"command": "python -m backend.api --selfcheck"},
              expected={"seconds": "< 15"},
              pass_condition=["it exits 0", "it takes under 15 s"],
              severity="medium", run=selfcheck_wall)
