"""Fixtures and helpers for suite 9: a static server, a headless browser, timings.

Two things here are unusual for a standard-library harness and both are deliberate:

* a small static server, so the built page is served over HTTP the way a host serves
  it, with the replay file replaced when a probe needs a different one;
* a DevTools-protocol client over a hand-rolled WebSocket, so the browser is driven
  without Playwright or Selenium and nothing has to be installed. If no browser is
  found, the browser probes are SKIPPED with the reason; the HTTP and subprocess
  probes still run.

Every measurement returns a number in milliseconds or bytes. Nothing here decides
whether a number is good: the probes own their thresholds.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NAMESPACE = uuid.UUID("5a71c9e3-6f04-4d2b-8a15-3e97b0c6d284")

# Chrome's own "Slow 3G" preset, as bytes per second and milliseconds of latency.
SLOW_3G = {"latency_ms": 400, "download_bps": 400 * 1024 // 8,
           "upload_bps": 400 * 1024 // 8}
FAST_3G = {"latency_ms": 150, "download_bps": 1600 * 1024 // 8,
           "upload_bps": 750 * 1024 // 8}


def fixture_uuid(name: str) -> str:
    return str(uuid.uuid5(NAMESPACE, name))


def check(label, ok, got=None) -> dict:
    entry = {"label": label, "ok": bool(ok)}
    if got is not None:
        entry["got"] = got
    return entry


def flaw(label, found) -> dict:
    return {"label": label, "found": bool(found)}


def read_text(path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def percentile(values, fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return round(ordered[index], 1)


def median(values) -> float:
    return percentile(values, 0.5)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def run_command(args, *, cwd=None, timeout=180, env=None) -> dict:
    base = dict(os.environ)
    for name in ("AI_ENABLED", "AI_BACKEND", "WORKFLOW_ENABLED", "EVIDENCE_ENABLED",
                 "IMPORT_STATE_MACHINE_ARN", "AWS_PROFILE", "AWS_REGION",
                 "STORE_BACKEND", "STORE_LOCAL_DIR"):
        base.pop(name, None)
    base["PYTHONUNBUFFERED"] = "1"
    base.update(env or {})
    started = time.monotonic()
    result = {"exit": None, "stdout": "", "stderr": "", "seconds": 0.0, "error": "",
              "timeout": False}
    try:
        finished = subprocess.run([str(part) for part in args],
                                  cwd=str(cwd) if cwd else None, env=base,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  stdin=subprocess.DEVNULL, timeout=timeout)
        result["exit"] = int(finished.returncode)
        result["stdout"] = finished.stdout.decode("utf-8", "replace")
        result["stderr"] = finished.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        result["timeout"] = True
        result["error"] = "timed out after " + str(timeout) + "s"
    except OSError as error:
        result["error"] = type(error).__name__ + ": " + str(error)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def which(name: str):
    return shutil.which(name)


# --------------------------------------------------------------------------- #
# A static server for the built page
# --------------------------------------------------------------------------- #


class StaticServer:
    """Serve one directory over HTTP, with per-run overrides for a few paths.

    The overrides are how a probe feeds the page a 100k-row replay without touching
    the built files: the page is served exactly as built, except for the one document
    the probe wants to change.
    """

    def __init__(self, root, overrides=None):
        self.root = Path(root)
        self.overrides = dict(overrides or {})
        self.port = free_port()
        self.hits = []
        handler = self._handler()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/":
                    path = "/index.html"
                server.hits.append(path)
                override = server.overrides.get(path)
                if override is not None:
                    payload = override if isinstance(override, bytes) else \
                        override.encode("utf-8")
                    self._send(200, payload, "application/json")
                    return
                target = server.root / path.lstrip("/")
                if not target.exists() or target.is_dir():
                    self._send(404, b"not found", "text/plain")
                    return
                payload = target.read_bytes()
                self._send(200, payload, self._kind(target))
                return

            def _kind(self, target):
                return {".html": "text/html; charset=utf-8",
                        ".js": "text/javascript; charset=utf-8",
                        ".css": "text/css; charset=utf-8",
                        ".json": "application/json",
                        ".png": "image/png",
                        ".svg": "image/svg+xml"}.get(target.suffix.lower(),
                                                     "application/octet-stream")

            def _send(self, status, payload, kind):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt, *args):
                return

        return Handler

    def start(self):
        self.thread.start()
        return self

    def url(self, path="/"):
        return "http://127.0.0.1:%d%s" % (self.port, path)

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# The browser, over the DevTools protocol
# --------------------------------------------------------------------------- #

WINDOWS_BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)

POSIX_BROWSERS = ("google-chrome", "google-chrome-stable", "chromium",
                  "chromium-browser", "microsoft-edge", "msedge")


def find_browser():
    """The browser this machine has, as a path, or None.

    QA_BROWSER overrides everything, which is how a machine with a browser somewhere
    else tells the suite where it is.
    """
    override = os.environ.get("QA_BROWSER")
    if override and Path(override).exists():
        return override
    if os.name == "nt":
        for candidate in WINDOWS_BROWSERS:
            if Path(candidate).exists():
                return candidate
    for name in POSIX_BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    return None


class WebSocket:
    """Just enough of RFC 6455 for the DevTools protocol: text frames, one socket."""

    def __init__(self, url, timeout=30):
        if not url.startswith("ws://"):
            raise ValueError("only ws:// is supported")
        rest = url[5:]
        hostport, path = rest.split("/", 1)
        host, port = hostport.split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        request = ("GET /" + path + " HTTP/1.1\r\nHost: " + hostport + "\r\n"
                   "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                   "Sec-WebSocket-Key: " + key + "\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(request.encode())
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("devtools closed during the handshake")
            buffer += chunk
        self.buffer = buffer.split(b"\r\n\r\n", 1)[1]
        self.next_id = 0

    def _exact(self, count):
        while len(self.buffer) < count:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("devtools closed the socket")
            self.buffer += chunk
        out, self.buffer = self.buffer[:count], self.buffer[count:]
        return out

    def send(self, payload):
        data = json.dumps(payload).encode("utf-8")
        header = bytearray([0x81])
        mask = os.urandom(4)
        length = len(data)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        header += mask
        self.sock.sendall(bytes(header) + bytes(b ^ mask[i % 4]
                                                for i, b in enumerate(data)))

    def recv(self):
        first = self._exact(2)
        opcode = first[0] & 0x0F
        length = first[1] & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._exact(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._exact(8))[0]
        data = self._exact(length)
        if opcode == 0x8:
            raise RuntimeError("devtools closed the connection")
        return data.decode("utf-8", "replace")

    def call(self, method, params=None, timeout_note=""):
        self.next_id += 1
        wanted = self.next_id
        self.send({"id": wanted, "method": method, "params": params or {}})
        while True:
            message = json.loads(self.recv())
            if message.get("id") == wanted:
                if "error" in message:
                    raise RuntimeError(method + " " + timeout_note + ": "
                                       + json.dumps(message["error"])[:200])
                return message.get("result", {})

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class Browser:
    """One headless browser, one page, and the few calls the probes need."""

    # Installed before any page script runs: it records when the ledger first has
    # data and when the chart first has content, in the page's own clock.
    PROBE_SCRIPT = """
    (function () {
      window.__qa = {token: "__QA_TOKEN__", chartAt: null, dataAt: null,
                     chartNodes: 0, pathChars: 0, ready: null, status: ""};
      var chartSeen = false;
      var lastText = null;
      function sample() {
        try {
          var series = document.getElementById('chart-series');
          if (series && series.childElementCount > 0 && !chartSeen) {
            chartSeen = true;
            window.__qa.chartAt = Math.round(performance.now() * 10) / 10;
            window.__qa.chartNodes = series.childElementCount;
            var chars = 0;
            var paths = series.getElementsByTagName('path');
            for (var i = 0; i < paths.length; i++) {
              chars += (paths[i].getAttribute('d') || '').length;
            }
            window.__qa.pathChars = chars;
          }
          var code = document.getElementById('headline-code');
          if (code && code.textContent && code.textContent !== 'No run loaded'
              && window.__qa.dataAt === null) {
            window.__qa.dataAt = Math.round(performance.now() * 10) / 10;
          }
          var status = document.getElementById('run-status');
          if (status) {
            var text = (status.textContent || '').trim();
            window.__qa.status = text;
            var settled = text.length > 0 && text.indexOf('No run') === -1
                && text.indexOf('Running') !== 0;
            if (settled && text === lastText && window.__qa.ready === null) {
              window.__qa.ready = Math.round(performance.now() * 10) / 10;
            }
            if (text !== lastText) { lastText = text; }
          }
        } catch (error) {
          window.__qa.error = String(error);
        }
      }
      var timer = setInterval(sample, 20);
      window.addEventListener('load', sample);
      setTimeout(function () { clearInterval(timer); }, 60000);
    })();
    """

    def __init__(self, binary, profile_dir, port=None):
        self.binary = binary
        self.profile_dir = Path(profile_dir)
        self.port = port or free_port()
        self.process = None
        self.ws = None

    def start(self, timeout=30.0):
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        args = [self.binary, "--headless=new", "--disable-gpu", "--no-first-run",
                "--no-default-browser-check", "--disable-extensions",
                "--disable-background-networking", "--disable-sync",
                "--disable-features=Translate,MediaRouter",
                "--remote-debugging-port=" + str(self.port),
                "--user-data-dir=" + str(self.profile_dir),
                "--window-size=1280,900", "about:blank"]
        if os.name != "nt":
            args.insert(1, "--no-sandbox")
        self.process = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL,
                                        stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d/json/version" % self.port, timeout=2) as answer:
                    if answer.status == 200:
                        break
            except Exception:
                time.sleep(0.2)
        else:
            raise RuntimeError("the browser did not open a DevTools port")
        targets = json.load(urllib.request.urlopen(
            "http://127.0.0.1:%d/json/list" % self.port, timeout=5))
        pages = [target for target in targets if target.get("type") == "page"]
        if not pages:
            raise RuntimeError("the browser opened no page target")
        self.ws = WebSocket(pages[0]["webSocketDebuggerUrl"])
        self.ws.call("Page.enable")
        self.ws.call("Runtime.enable")
        self.ws.call("Network.enable")
        return self

    def throttle(self, profile):
        if profile is None:
            self.ws.call("Network.emulateNetworkConditions",
                         {"offline": False, "latency": 0, "downloadThroughput": -1,
                          "uploadThroughput": -1})
            return
        self.ws.call("Network.emulateNetworkConditions",
                     {"offline": False, "latency": profile["latency_ms"],
                      "downloadThroughput": profile["download_bps"],
                      "uploadThroughput": profile["upload_bps"]})

    def load(self, url, wait_for="__qa", timeout=30.0,
             until=("ready", "chartAt")):
        """Navigate, wait for the page's own markers, and read the measurements.

        Each load carries a fresh token, because the document from the previous load
        can still answer for a moment after Page.navigate returns. Without the token a
        probe reads the previous page's numbers and reports them as this page's.

        `until` names the markers to wait for. The page sets them in this order:
        ready (the run status line changes), dataAt (the headline has a code) and
        chartAt (the SVG has its series). Waiting only for ready returns before the
        chart exists, which is how a chart probe ends up reporting zero nodes.
        """
        token = uuid.uuid4().hex
        self.ws.call("Page.addScriptToEvaluateOnNewDocument",
                     {"source": self.PROBE_SCRIPT.replace("__QA_TOKEN__", token)})
        started = time.monotonic()
        self.ws.call("Page.navigate", {"url": url})
        deadline = started + timeout
        state = {}
        while time.monotonic() < deadline:
            parsed = _loads(self.evaluate("JSON.stringify(window.__qa || {})"))
            if parsed.get("token") == token:
                state = parsed
                if all(parsed.get(name) is not None for name in until):
                    break
            time.sleep(0.05)
        wall = round((time.monotonic() - started) * 1000, 1)
        return {"wall_ms": wall, "page": _loads(self.evaluate(
            "JSON.stringify(window.__qa || {})")), "paint": _loads(self.evaluate(
            "JSON.stringify(performance.getEntriesByType('paint').map("
            "function (e) { return [e.name, Math.round(e.startTime * 10) / 10]; }))")),
            "title": self.evaluate("document.title")}

    def evaluate(self, expression):
        answer = self.ws.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": False})
        value = (answer.get("result") or {}).get("value")
        if value is None:
            return ""
        return value if isinstance(value, str) else json.dumps(value)

    def print_to_pdf(self):
        started = time.monotonic()
        answer = self.ws.call("Page.printToPDF", {
            "printBackground": True, "preferCSSPageSize": True, "paperWidth": 8.27,
            "paperHeight": 11.69, "marginTop": 0.0, "marginBottom": 0.0,
            "marginLeft": 0.0, "marginRight": 0.0}, timeout_note="printToPDF")
        seconds = round((time.monotonic() - started) * 1000, 1)
        data = base64.b64decode(answer.get("data") or "")
        pages = data.count(b"/Type /Page") - data.count(b"/Type /Pages")
        return {"ms": seconds, "bytes": len(data), "pages": max(pages, 0),
                "pdf": data}

    def stop(self):
        if self.ws is not None:
            self.ws.close()
            self.ws = None
        if self.process is not None:
            try:
                self.process.terminate()
                self.process.wait(timeout=10)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
            self.process = None


def _loads(text):
    try:
        return json.loads(text) if text else {}
    except ValueError:
        return {}


def browser_for(ctx, name="s09"):
    """One browser per run, started on first use and stopped with the run."""
    cache = getattr(ctx, "_s09_browser", None)
    if cache is not None:
        return cache
    binary = find_browser()
    if not binary:
        return None
    browser = Browser(binary, Path(ctx.run_dir) / ("_s09_profile_" + name))
    browser.start()
    ctx.closers.append(browser.stop)
    ctx._s09_browser = browser
    return browser


def peak_memory(pid):
    """Peak resident set of a process in MB, or None where it cannot be read.

    Linux reads VmHWM from /proc. Windows asks PowerShell for PeakWorkingSet64.
    """
    if pid is None:
        return None
    try:
        if os.name == "nt":
            finished = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-Process -Id %d).PeakWorkingSet64" % int(pid)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
            text = finished.stdout.decode("ascii", "replace").strip()
            return round(int(text) / (1024 * 1024), 1) if text.isdigit() else None
        status = Path("/proc/%d/status" % int(pid)).read_text(encoding="utf-8")
        for line in status.splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024, 1)
    except Exception:
        return None
    return None


def current_memory(pid):
    if pid is None:
        return None
    try:
        if os.name == "nt":
            finished = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-Process -Id %d).WorkingSet64" % int(pid)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
            text = finished.stdout.decode("ascii", "replace").strip()
            return round(int(text) / (1024 * 1024), 1) if text.isdigit() else None
        status = Path("/proc/%d/status" % int(pid)).read_text(encoding="utf-8")
        for line in status.splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except Exception:
        return None
    return None


def gzip_size(payload: bytes) -> int:
    import gzip

    return len(gzip.compress(payload, 6))
