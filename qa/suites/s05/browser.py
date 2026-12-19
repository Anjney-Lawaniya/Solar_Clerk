"""The browser rig the three front-end suites share: s05, s06 and s13.

Why it lives in s05: the delivery rule for this round is one folder per suite and no
shared file, so the rig ships inside the first of the three suites and the other two
import it (`from qa.suites.s05.browser import ...`). Nothing outside these three
folders is touched.

What it does, in order, once per harness run:

    ensure()   playwright into the suite venv (qa/.venv) and chromium into the
               browser cache; a failure is a SKIP with the reason, never a green run
    build()    npm install (once) and `vite build` with VITE_API_BASE_URL pointed at
               the backend this run started, so the built page talks to that port
    serve()    the built folder on a free loopback port, in a thread of this process

The page is then driven through Playwright's sync API. Every request the page makes
to `/v1/...` is answered by the suite through `Wire`, so a probe decides exactly what
the wire says without editing the build or the backend.

Determinism: the browser is launched with a fixed viewport, `en-IN` locale, the
Asia/Kolkata timezone, reduced motion and no animations. Anything a probe reads back
is text or a geometry measurement, never a screenshot diff.
"""

from __future__ import annotations

import functools
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

# The six numbered sections of the page, in document order.
SECTIONS = ["start", "headline", "why", "tonight", "wash-shift", "evidence"]

# The heading each section carries in web/index.html. Static markup, so a probe can
# tell "the section rendered" from "the section was never in the document".
HEADINGS = {
    "start": "1 Choose a demo or upload your readings",
    "headline": "2 What to do tonight",
    "why": "3 Why solar output changed",
    "tonight": "4 Tonight's battery and 72-hour outlook",
    "wash-shift": "5 Should you wash panels or shift appliances?",
    "evidence": "6 Installer sheet and saved receipts",
}

# How long any single page action may take before a probe fails.
ACTION_TIMEOUT_MS = 15000


class RigError(Exception):
    """The rig cannot run here. Callers turn this into Skip(reason)."""


# --------------------------------------------------------------------------- #
# dependencies
# --------------------------------------------------------------------------- #

_INSTALL_NOTE = []


def _run(cmd, *, cwd=None, env=None, timeout=900):
    return subprocess.run(cmd, cwd=None if cwd is None else str(cwd), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=timeout)


def ensure_playwright(ctx) -> tuple:
    """Import playwright, installing it into the suite venv on first use.

    The harness process is not the venv interpreter, so the package is installed by
    `ctx.python -m pip` and then imported from that interpreter's purelib directory.
    Playwright is pure Python, so the import works across the two interpreters.
    """
    try:
        import playwright.sync_api  # noqa: F401
        note = "playwright already importable"
    except Exception:
        installed = _run([ctx.python, "-m", "pip", "install", "--disable-pip-version-check",
                          "-q", "playwright"], timeout=900)
        if installed.returncode != 0:
            raise RigError("pip install playwright failed: "
                           + installed.stdout.decode("utf-8", "replace")[-400:])
        probe = _run([ctx.python, "-c",
                      "import sysconfig;print(sysconfig.get_paths()['purelib'])"])
        purelib = probe.stdout.decode("utf-8", "replace").strip().splitlines()[-1:]
        if probe.returncode != 0 or not purelib:
            raise RigError("could not locate the suite venv site-packages: "
                           + probe.stdout.decode("utf-8", "replace")[-300:])
        if purelib[0] not in sys.path:
            sys.path.insert(0, purelib[0])
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as error:
            raise RigError("playwright installed but not importable: " + str(error))
        note = "installed playwright into " + purelib[0]

    import playwright.sync_api as api
    if not _chromium_present(api):
        installed = _run([ctx.python, "-m", "playwright", "install", "chromium"],
                         timeout=1200)
        if installed.returncode != 0:
            raise RigError("playwright install chromium failed: "
                           + installed.stdout.decode("utf-8", "replace")[-500:])
        note += "; installed chromium"
    else:
        note += "; chromium already installed"
    _INSTALL_NOTE.append(note)
    return api, note


def _chromium_present(api) -> bool:
    """True when a chromium build is in the browser cache already."""
    try:
        with api.sync_playwright() as play:
            path = play.chromium.executable_path
        return bool(path) and Path(path).exists()
    except Exception:
        return False


def npm(args, cwd: Path, env=None, timeout=900) -> subprocess.CompletedProcess:
    """Run npm without shell=True.

    On Windows npm is a .cmd shim, which CreateProcess cannot start directly, so the
    interpreter is asked for COMSPEC and npm is handed to cmd.exe as an argument list
    (no string, no interpolation). Elsewhere npm is executed directly.
    """
    found = shutil.which("npm")
    if found is None:
        raise RigError("npm is not on PATH, so the page cannot be built")
    if os.name == "nt":
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        cmd = [comspec, "/d", "/c", found, *args]
    else:
        cmd = [found, *args]
    return _run(cmd, cwd=cwd, env=env, timeout=timeout)


# --------------------------------------------------------------------------- #
# build and serve
# --------------------------------------------------------------------------- #

class Rig:
    """One built page, one static server, one browser, many pages."""

    _cache = {}

    def __init__(self, ctx):
        self.ctx = ctx
        self.repo = Path(ctx.repo)
        self.web = self.repo / "web"
        self.dist = self.web / "dist"
        self.api_base = "http://" + str(ctx.host) + ":" + str(ctx.client.port)
        self._server = None
        self.url = ""
        self._play = None
        self._browser = None
        self.notes = []
        self.baseline = None

    # -- lifecycle ---------------------------------------------------------- #

    @classmethod
    def get(cls, ctx) -> "Rig":
        key = (str(Path(ctx.repo).resolve()), str(ctx.client.port))
        if key not in cls._cache:
            cls._cache[key] = cls(ctx)
        return cls._cache[key]

    def start(self) -> "Rig":
        """Everything that can only fail once. Raises RigError with the reason."""
        if getattr(self, "_started", False):
            return self
        if getattr(self, "_error", ""):
            raise RigError(self._error)
        try:
            self._start_once()
        except RigError as error:
            self._error = str(error)
            raise
        self._started = True
        return self

    def _start_once(self) -> None:
        self.ensure()
        self.build()
        self.serve()
        self.launch()

    def ensure(self) -> None:
        api, note = ensure_playwright(self.ctx)
        self.api = api
        self.notes.append(note)

    def build(self) -> None:
        if not (self.web / "package.json").exists():
            raise RigError("no web/package.json: this build has no front end to test")
        if not (self.web / "node_modules").exists():
            result = npm(["install", "--no-audit", "--no-fund"], self.web, timeout=1200)
            if result.returncode != 0:
                raise RigError("npm install failed: "
                               + result.stdout.decode("utf-8", "replace")[-500:])
            self.notes.append("ran npm install")
        env = dict(os.environ)
        env["VITE_API_BASE_URL"] = self.api_base
        env["CI"] = "1"
        started = time.monotonic()
        result = npm(["run", "build"], self.web, env=env, timeout=900)
        if result.returncode != 0:
            raise RigError("npm run build failed: "
                           + result.stdout.decode("utf-8", "replace")[-800:])
        self.notes.append("built web/dist in %.1fs against %s"
                          % (time.monotonic() - started, self.api_base))
        if not (self.dist / "index.html").exists():
            raise RigError("the build produced no web/dist/index.html")
        bundle = sorted((self.dist / "assets").glob("*.js"))
        if bundle and self.api_base not in bundle[0].read_text(encoding="utf-8",
                                                              errors="replace"):
            # Not fatal: a build may legitimately read the base from elsewhere, and
            # the page falls back to its default. The note goes in the report.
            self.notes.append("note: the built bundle does not carry " + self.api_base
                              + ", so the page may use its default API base")

    def serve(self) -> None:
        if self._server is not None:
            return
        handler = functools.partial(_QuietHandler, directory=str(self.dist))
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self._server = server
        self.url = "http://127.0.0.1:%d/" % server.server_address[1]

    def launch(self) -> None:
        if self._browser is not None:
            return
        self._play = self.api.sync_playwright().start()
        try:
            self._browser = self._play.chromium.launch(headless=True)
        except Exception as error:
            raise RigError("chromium did not launch: " + str(error)[:400])

    def stop(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._play is not None:
                self._play.stop()
        except Exception:
            pass
        self._browser = None
        self._play = None
        try:
            if self._server is not None:
                self._server.shutdown()
                self._server.server_close()
        except Exception:
            pass
        self._server = None

    # -- pages -------------------------------------------------------------- #

    def page(self, wire=None, *, clock: str = "", viewport=(1280, 900)):
        """A fresh page wired to `wire`, with console and page-error capture."""
        if self._browser is None:
            raise RigError("the browser is not running")
        if wire is None:
            if self.baseline is None:
                raise RigError("no baseline result was loaded, so no page can render")
            wire = Wire(self.baseline)
        context = self._browser.new_context(
            viewport={"width": viewport[0], "height": viewport[1]},
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            reduced_motion="reduce",
            device_scale_factor=1,
            color_scheme="light",
        )
        context.set_default_timeout(ACTION_TIMEOUT_MS)
        page = context.new_page()
        session = Session(self, page, context, wire or Wire())
        if clock:
            # set_fixed_time moves Date and Date.now without touching timers, so the
            # page's own setTimeout paths still run.
            page.clock.set_fixed_time(clock)
        session.attach()
        return session


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 - silence the per-request line
        return

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


# --------------------------------------------------------------------------- #
# the wire
# --------------------------------------------------------------------------- #

class Wire:
    """What the page's /v1 calls answer, decided by the probe.

    mode: "json"    answer `status` and `body`
          "raw"     answer `raw` bytes with `content_type` (invalid JSON, NaN token)
          "abort"   no answer at all, which is the offline case
          "hang"    never answer, for a request that is still in flight
    """

    def __init__(self, body=None, status=200):
        self.mode = "json"
        self.status = status
        self.body = body
        self.raw = ""
        self.content_type = "application/json"
        self.delay_ms = 0
        self.calls = []
        self.health = {"v": 1, "ok": True, "build": "qa-browser", "ai_enabled": False,
                       "workflow_enabled": False, "evidence_enabled": True}
        self.evidence_items = []

    def reset(self, body):
        self.mode = "json"
        self.status = 200
        self.body = body
        self.delay_ms = 0
        self.calls = []


class Session:
    """One page, its route handlers, and what the page said while it ran."""

    def __init__(self, rig, page, context, wire):
        self.rig = rig
        self.page = page
        self.context = context
        self.wire = wire
        self.console = []
        self.errors = []
        self.requests = []

    # -- capture ------------------------------------------------------------ #

    def attach(self) -> None:
        self.page.on("console", self._console)
        self.page.on("pageerror", self._error)
        self.page.route("**/v1/**", self._route)
        self.page.route("**/replay.json", self._replay)

    def _console(self, message) -> None:
        if message.type in ("error", "warning"):
            self.console.append({"type": message.type, "text": message.text[:600]})

    def _error(self, error) -> None:
        self.errors.append(str(error)[:800])

    def clear(self) -> None:
        self.console = []
        self.errors = []
        self.requests = []

    # Chromium logs a resource-load failure itself when a route is aborted; that is
    # the browser describing the network, not the page raising an error. It is kept
    # as evidence and kept out of the console-error verdict.
    BROWSER_NOISE = ("Failed to load resource", "net::ERR_")

    def console_errors(self) -> list:
        return [item for item in self.console if item["type"] == "error"
                and not any(marker in item["text"] for marker in self.BROWSER_NOISE)]

    def console_noise(self) -> list:
        return [item for item in self.console if item["type"] == "error"
                and any(marker in item["text"] for marker in self.BROWSER_NOISE)]

    def _replay(self, route, request) -> None:
        # The bundled replay is served by the static server; keep it, it is part of
        # the build under test.
        route.continue_()

    def _route(self, route, request) -> None:
        path = request.url.split("://", 1)[-1].split("/", 1)[-1]
        self.requests.append({"method": request.method, "path": path})
        wire = self.wire
        if wire.delay_ms:
            time.sleep(wire.delay_ms / 1000.0)
        if path.startswith("v1/health"):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(wire.health))
            return
        if path.startswith("v1/evidence"):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"v": 1, "items": wire.evidence_items}))
            return
        if wire.mode == "abort":
            route.abort()
            return
        if wire.mode == "hang":
            return  # never answered: the request stays in flight
        if wire.mode == "raw":
            route.fulfill(status=wire.status, content_type=wire.content_type,
                          body=wire.raw)
            return
        body = wire.body
        if path.startswith("v1/runs") and request.method == "POST":
            try:
                sent = json.loads(request.post_data or "{}")
            except ValueError:
                sent = {}
            if isinstance(body, dict) and sent.get("save_evidence") is True:
                # The save path answers with a receipt, so the UI's saved branch is
                # exercised without depending on the store.
                saved = json.loads(json.dumps(body))
                saved["evidence"] = {"status": "saved", "record_id": "ev-qa-0001"}
                route.fulfill(status=wire.status, content_type="application/json",
                              body=json.dumps(saved))
                return
        route.fulfill(status=wire.status, content_type=wire.content_type,
                      body=json.dumps(body))

    # -- navigation --------------------------------------------------------- #

    def open(self, *, wait_ms: int = 700) -> "Session":
        self.page.goto(self.rig.url, wait_until="load")
        self.page.wait_for_timeout(wait_ms)
        return self

    def close(self) -> None:
        try:
            self.context.close()
        except Exception:
            pass

    def trigger(self, preset: str = "delhi-dust", *, settle_ms: int = 25) -> dict:
        """Ask the page for another run and wait for the answer to be consumed."""
        selector = 'button[data-preset="%s"]' % preset
        answer = {}
        try:
            with self.page.expect_response("**/v1/runs", timeout=ACTION_TIMEOUT_MS) as seen:
                self.page.click(selector, timeout=ACTION_TIMEOUT_MS)
            answer = {"status": seen.value.status}
        except Exception as error:
            answer = {"error": str(error)[:300]}
        self.page.wait_for_timeout(settle_ms)
        return answer

    def reload(self) -> "Session":
        self.page.reload(wait_until="load")
        self.page.wait_for_timeout(600)
        return self

    # -- reading the page --------------------------------------------------- #

    def scan(self) -> dict:
        return self.page.evaluate(SCAN_JS, SECTIONS)

    def render_state(self) -> dict:
        return self.page.evaluate(RENDER_JS)

    def text(self, element_id: str) -> str:
        return self.page.evaluate(
            "(id) => { const el = document.getElementById(id);"
            " return el === null ? null : el.textContent; }", element_id)

    def body_text(self) -> str:
        return self.page.evaluate("() => document.body.innerText")

    def screenshot(self, path: Path) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(path), full_page=True)
        return str(path)

    # -- print -------------------------------------------------------------- #

    def print_layout(self) -> dict:
        """What the print stylesheet produces, measured inside the page."""
        self.page.emulate_media(media="print")
        self.page.wait_for_timeout(120)
        facts = self.page.evaluate(PRINT_JS)
        self.page.emulate_media(media="screen")
        return facts

    def pdf(self, path: Path) -> dict:
        # Chromium prints whatever media is emulated, and a previous round trip back
        # to "screen" would otherwise produce a screen-layout PDF. Ask for print.
        path.parent.mkdir(parents=True, exist_ok=True)
        self.page.emulate_media(media="print")
        self.page.wait_for_timeout(80)
        raw = self.page.pdf(path=str(path), format="A4", print_background=True,
                            prefer_css_page_size=True)
        self.page.emulate_media(media="screen")
        pages = raw.count(b"/Type /Page") - raw.count(b"/Type /Pages")
        fonts = sorted({part.decode("latin-1") for part in
                        _font_names(raw)})
        return {"path": str(path), "bytes": len(raw), "pages": pages,
                "fonts": fonts[:20]}


def _font_names(raw: bytes) -> list:
    """Font names embedded in a PDF, from /BaseFont /Name entries."""
    names, index = [], 0
    needle = b"/BaseFont"
    while True:
        index = raw.find(needle, index)
        if index < 0:
            return names
        chunk = raw[index + len(needle):index + len(needle) + 80]
        start = chunk.find(b"/")
        if start >= 0:
            end = start + 1
            while end < len(chunk) and chunk[end:end + 1] not in b" /[]<>\r\n":
                end += 1
            names.append(chunk[start + 1:end])
        index += len(needle)


# --------------------------------------------------------------------------- #
# scripts evaluated in the page
# --------------------------------------------------------------------------- #

SCAN_JS = """
(ids) => {
  const tokens = (haystack, needle) => haystack.split(needle).length - 1;
  let text = "";
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) text += walker.currentNode.nodeValue + "\\n";
  const sections = {};
  for (const id of ids) {
    const el = document.getElementById(id);
    if (el === null) { sections[id] = null; continue; }
    const heading = el.querySelector("h1, h2, h3");
    sections[id] = {
      len: el.innerText.length,
      heading: heading === null ? null : heading.textContent.replace(/\\s+/g, " ").trim()
    };
  }
  const svgText = [...document.querySelectorAll("svg text")].map((n) => n.textContent).join("\\n");
  const attrs = [...document.querySelectorAll("svg [d], svg [x], svg [y], svg [cx], svg [cy]")]
    .map((n) => [...n.attributes].map((a) => a.value).join(" ")).join(" ");
  return {
    text_len: text.length,
    undefined_hits: tokens(text, "undefined") + tokens(svgText, "undefined"),
    nan_hits: tokens(text, "NaN") + tokens(svgText, "NaN"),
    nan_attrs: tokens(attrs, "NaN"),
    sections: sections,
    title: document.title,
    url: location.href
  };
}
"""

RENDER_JS = """
() => {
  // textContent, not innerText: the stylesheet uppercases several badges, and a
  // probe that compared rendered casing would be testing CSS, not the wire value.
  const txt = (id) => {
    const el = document.getElementById(id);
    return el === null ? null : (el.textContent || "").replace(/\s+/g, " ").trim();
  };
  const count = (selector) => document.querySelectorAll(selector).length;
  const visible = (id) => {
    const el = document.getElementById(id);
    if (el === null) return false;
    const style = getComputedStyle(el);
    return !el.hidden && style.display !== "none" && style.visibility !== "hidden";
  };
  return {
    headline_code: txt("headline-code"),
    waterfall_items: count("#waterfall-list li"),
    history_rows: count("#history-rows tr"),
    backup_window: txt("backup-window"),
    chart_series: count("#chart-series > *"),
    chart_axis_text: [...document.querySelectorAll("#chart-axis text")].map((n) => n.textContent),
    wash_at: txt("wash-at"),
    wash_empty_visible: visible("wash-empty"),
    shift_window: txt("shift-window"),
    shift_empty_visible: visible("shift-empty"),
    sheet_action: txt("sheet-action"),
    print_children: count("#print-sheet > *"),
    run_status: txt("run-status"),
    evidence_status: txt("evidence-status"),
    evidence_rows: count("#evidence-rows tr"),
    offline_visible: visible("offline-banner"),
    run_caption: txt("run-caption"),
    run_badge: txt("run-badge"),
    demo_inputs: txt("demo-inputs"),
    demo_inputs_visible: visible("demo-inputs"),
    run_today: txt("run-today"),
    sheet_window: txt("sheet-window"),
    sheet_provenance: txt("sheet-provenance"),
    headline_hi: txt("headline-brief-hi"),
    headline_en: txt("headline-brief-en"),
    brief_hi: txt("brief-hi"),
    brief_en: txt("brief-en"),
    sheet_headline_hi: txt("sheet-headline-hi"),
    headline_severity: txt("headline-severity"),
    prov_weather: txt("prov-weather"),
    prov_telemetry: txt("prov-telemetry"),
    warning_chips: [...document.querySelectorAll("#warning-list .warning")].map((n) =>
      (n.textContent || "").replace(/\s+/g, " ").trim()),
    chart_desc: (document.getElementById("chart-desc") || {}).textContent || "",
    chart_title: (document.getElementById("chart-title") || {}).textContent || "",
    save_button: txt("save-receipt"),
    save_disabled: (document.getElementById("save-receipt") || {}).disabled
  };
}
"""

CHART_JS = """
() => {
  const svg = document.getElementById("chart");
  if (svg === null) return {labels: [], viewBox: null};
  const box = svg.viewBox.baseVal;
  const labels = [...svg.querySelectorAll("text")].map((node) => {
    const b = node.getBBox();
    return {text: node.textContent, x: b.x, y: b.y, w: b.width, h: b.height,
            right: b.x + b.width, bottom: b.y + b.height};
  });
  return {labels: labels, viewBox: {x: box.x, y: box.y, w: box.width, h: box.height}};
}
"""

PRINT_JS = """
() => {
  const root = document.getElementById("print-sheet");
  if (root === null) return {missing: true};
  const style = getComputedStyle(root);
  const box = root.getBoundingClientRect();
  const kids = [...root.querySelectorAll("*")].map((el) => el.getBoundingClientRect());
  const overRight = kids.filter((k) => k.right > box.right + 1.5).length;
  const overBottom = kids.filter((k) => k.bottom > box.bottom + 1.5).length;
  const clipped = [...root.querySelectorAll("*")].filter((el) => {
    const cs = getComputedStyle(el);
    const hidden = cs.overflow !== "visible" || cs.overflowX !== "visible";
    return hidden && (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1);
  }).length;
  const textNodes = [...root.querySelectorAll("*")].filter((el) =>
    [...el.childNodes].some((n) => n.nodeType === 3 && n.nodeValue.trim() !== ""));
  const tight = textNodes.filter((el) => el.scrollWidth > el.clientWidth + 1).length;
  return {
    display: style.display,
    height: box.height,
    width: box.width,
    scroll_height: root.scrollHeight,
    client_height: root.clientHeight,
    overflow_right: overRight,
    overflow_bottom: overBottom,
    clipped_boxes: clipped,
    tight_text: tight,
    text_len: root.innerText.length,
    text: root.innerText,
    children: root.children.length,
    ids_left: root.querySelectorAll("[id]").length,
    hindi: [...root.querySelectorAll("[lang='hi']")].map((n) => n.innerText.trim())
  };
}
"""


def apply_mutation(body: dict, path: str, op: str):
    """Return a deep copy of `body` with `op` applied at `path`.

    Path grammar: `a.b[3].c`. Op is one of null, delete, empty_string, huge, negative,
    string, bool, empty_array, unknown_enum, missing.
    """
    document = json.loads(json.dumps(body))
    parts = path.replace("[", ".[").split(".")
    target = document
    for part in parts[:-1]:
        if part.startswith("["):
            target = target[int(part[1:-1])]
        else:
            target = target[part]
    last = parts[-1]
    if op == "missing":
        if last.startswith("["):
            target.pop(int(last[1:-1]))
        else:
            target.pop(last, None)
        return document
    value = {
        "null": None,
        "empty_string": "",
        "huge": 1e308,
        "negative": -1,
        "string": "not-a-number",
        "bool": True,
        "empty_array": [],
        "unknown_enum": "NOT_A_REAL_VALUE",
        "nan_token": float("nan"),
    }[op]
    if last.startswith("["):
        target[int(last[1:-1])] = value
    else:
        target[last] = value
    return document


def describe(error) -> str:
    return traceback.format_exc(limit=3).strip().splitlines()[-1]


# --------------------------------------------------------------------------- #
# judging a render
# --------------------------------------------------------------------------- #

def check(label, ok, got=None) -> dict:
    entry = {"label": label, "ok": bool(ok)}
    if got is not None:
        entry["got"] = got
    return entry


def flaw(label, found) -> dict:
    return {"label": label, "found": bool(found)}


def section_verdicts(scan: dict, state: dict) -> list:
    """One (section, rendered, why) triple per numbered section.

    "Rendered" is tied to a data anchor the section cannot have without a render,
    not to the section merely existing in the markup.
    """
    sections = scan.get("sections") or {}
    start = sections.get("start") or {}
    chart = state.get("chart_series") or 0
    axis = state.get("chart_axis_text") or []
    return [
        ("start", (start.get("len") or 0) >= 200 and (state.get("run_status") or "") != "",
         "status line and controls present"),
        ("headline", bool(state.get("headline_code"))
         and state.get("headline_code") != "No run loaded", "an action label is shown"),
        ("why", (state.get("waterfall_items") or 0) >= 1
         and (state.get("history_rows") or 0) >= 1, "waterfall and ledger rows"),
        ("tonight", bool(state.get("backup_window"))
         and (chart > 0 or len(axis) > 0), "backup facts and the chart"),
        ("wash-shift", (bool(state.get("wash_at")) or bool(state.get("wash_empty_visible")))
         and (bool(state.get("shift_window")) or bool(state.get("shift_empty_visible"))),
         "wash and shift blocks"),
        ("evidence", bool(state.get("sheet_action")) and (state.get("print_children") or 0) >= 1,
         "sheet values and the print root"),
    ]


def judge(session: Session, *, extra_flaws=None, require_render: bool = True) -> dict:
    """The checks every render probe makes: silence, no NaN, every section alive."""
    scan = session.scan()
    state = session.render_state()
    verdicts = section_verdicts(scan, state)
    blanked = [name for name, ok, _ in verdicts if not ok]
    errors = session.console_errors()
    flaws = list(extra_flaws or [])
    internal = [text for text in (state.get("run_status"), state.get("evidence_status"))
                if text and any(marker in text for marker in
                                ("TypeError", "Cannot read", "is not a function",
                                 "not iterable", "of null", "of undefined"))]
    checks = [
        check("no console error fired", not errors, errors[:3]),
        check("no uncaught page error fired", not session.errors, session.errors[:2]),
        check("no 'undefined' text reached the DOM", scan["undefined_hits"] == 0,
              scan["undefined_hits"]),
        check("no 'NaN' text or SVG coordinate", scan["nan_hits"] == 0
              and scan["nan_attrs"] == 0,
              {"text": scan["nan_hits"], "attrs": scan["nan_attrs"]}),
        check("no internal exception is reported in the status line", not internal,
              internal),
    ]
    if require_render:
        checks.append(check("all six sections still render", not blanked,
                            {"blanked": blanked, "verdicts": verdicts}))
    return {"actual": {"scan": scan, "state": {k: state[k] for k in (
                "headline_code", "history_rows", "waterfall_items", "backup_window",
                "chart_series", "wash_at", "shift_window", "sheet_action", "run_status",
                "evidence_status")},
                "console": errors[:3], "page_errors": session.errors[:2],
                "requests": session.requests[-3:]},
            "checks": checks, "flaws": flaws}


# --------------------------------------------------------------------------- #
# probe specifications
# --------------------------------------------------------------------------- #

class Spec:
    """One probe, declared before it runs and runnable later or skippable.

    The suite builds every spec first, so a rig that cannot start still writes a
    declaration for every probe and marks it SKIPPED with the reason instead of
    leaving the suite silently empty.
    """

    __slots__ = ("id", "claim", "request", "expected", "pass_condition", "severity",
                 "fn", "note")

    def __init__(self, probe_id, claim, request, expected, pass_condition, severity,
                 fn, note=""):
        self.id = probe_id
        self.claim = claim
        self.request = request
        self.expected = expected
        self.pass_condition = ([pass_condition] if isinstance(pass_condition, str)
                               else list(pass_condition))
        self.severity = severity
        self.fn = fn
        self.note = note


def declare(rec, spec, skip_reason=""):
    """Write the declaration, then run the probe (or mark it SKIPPED)."""
    from qa.harness.probe import Skip

    def run():
        if skip_reason:
            raise Skip(skip_reason)
        return spec.fn()

    return rec.probe(spec.id, claim=spec.claim, request=spec.request,
                     expected=spec.expected, pass_condition=spec.pass_condition,
                     severity=spec.severity, run=run, note=spec.note)


def load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def chart_geometry(session: Session) -> dict:
    """Every text label in the chart, in SVG user units, with the viewBox."""
    return session.page.evaluate(CHART_JS)
