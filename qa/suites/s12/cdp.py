"""A browser the suite can drive, with no third-party package.

Playwright would be one import, but it is not installed on a fresh machine and this
harness promises that `python qa/run_all.py` is the whole setup. So this module speaks
the DevTools protocol over a hand-rolled WebSocket on the standard library: launch a
Chromium-family browser with a throw-away profile, read the port it printed, open the
page target, and send JSON commands.

Every click the suite makes is a real mouse event at the element's own coordinates
(`Input.dispatchMouseEvent`), not a synthetic `element.click()`: a judge moves a pointer,
and a disabled or covered button behaves differently under a real pointer.

Windows first: Edge ships on every Windows 10 and 11 machine, so the default search
starts at msedge.exe. Set SOLAR_QA_BROWSER to override. On a machine with no
Chromium-family browser at all, `find_browser` returns None and suite 12 SKIPS with that
reason rather than pretending.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request


class BrowserError(Exception):
    """The browser could not be launched or the protocol could not be spoken."""


class WS:
    """Just enough WebSocket: one text frame at a time, masked outbound, unframed in."""

    def __init__(self, url: str, timeout: float = 30.0):
        if not url.startswith("ws://"):
            raise BrowserError("only ws:// targets are supported, got " + url[:40])
        hostport, _, path = url[5:].partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        self.sock.sendall(("GET /" + path + " HTTP/1.1\r\nHost: " + hostport + "\r\n"
                           "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: " + key + "\r\n"
                           "Sec-WebSocket-Version: 13\r\n\r\n").encode("ascii"))
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise BrowserError("the websocket handshake closed")
            buffer += chunk
        head, _, self.buffer = buffer.partition(b"\r\n\r\n")
        if b"101" not in head.split(b"\r\n")[0]:
            raise BrowserError("the websocket handshake was refused: "
                               + head[:160].decode("latin-1"))

    def _read(self, count: int) -> bytes:
        while len(self.buffer) < count:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise BrowserError("the websocket closed")
            self.buffer += chunk
        out, self.buffer = self.buffer[:count], self.buffer[count:]
        return out

    def send(self, text: str) -> None:
        data = text.encode("utf-8")
        header = bytearray([0x81])
        if len(data) < 126:
            header.append(0x80 | len(data))
        elif len(data) < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", len(data))
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", len(data))
        mask = os.urandom(4)
        header += mask
        self.sock.sendall(bytes(header) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self) -> str:
        chunks = []
        while True:
            head = self._read(2)
            fin, opcode = head[0] & 0x80, head[0] & 0x0F
            masked, length = head[1] & 0x80, head[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if masked else None
            payload = self._read(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise BrowserError("the websocket was closed by the browser")
            if opcode == 0x9:
                self._control(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            chunks.append(payload)
            if fin:
                return b"".join(chunks).decode("utf-8")

    def _control(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode, 0x80 | len(payload)])
        mask = os.urandom(4)
        self.sock.sendall(bytes(header) + mask
                          + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def close(self) -> None:
        try:
            self._control(0x8, b"")
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


class Browser:
    """One headless browser, one fresh profile, one page."""

    MODES = ("--headless=new", "--headless")

    def __init__(self, binary: str, width: int = 1280, height: int = 900):
        self.binary = binary
        self.profile = tempfile.mkdtemp(prefix="solar-clerk-profile-")
        self.log_path = os.path.join(self.profile, "launch.log")
        self.process = None
        self.port = None
        self.browser_ws = None
        self.ws = None
        self.events = []
        self.next_id = 0
        self._launch(width, height)
        self.target = self._pick_target()
        self.ws = WS(self.target["webSocketDebuggerUrl"])
        self.call("Page.enable")
        self.call("Runtime.enable")
        self.call("Log.enable")

    def _launch(self, width: int, height: int) -> None:
        problems = []
        for mode in self.MODES:
            self.profile = tempfile.mkdtemp(prefix="solar-clerk-profile-")
            self.log_path = os.path.join(self.profile, "launch.log")
            arguments = [self.binary, mode, "--remote-debugging-port=0",
                         "--user-data-dir=" + self.profile, "--no-first-run",
                         "--no-default-browser-check", "--disable-extensions",
                         "--disable-sync", "--disable-gpu", "--hide-scrollbars",
                         "--mute-audio", "--window-size=%dx%d" % (width, height),
                         "about:blank"]
            if os.name != "nt":
                arguments.append("--no-sandbox")
            with open(self.log_path, "wb") as handle:
                self.process = subprocess.Popen(arguments, stdout=handle,
                                                stderr=subprocess.STDOUT,
                                                stdin=subprocess.DEVNULL)
            deadline = time.monotonic() + 45
            active = os.path.join(self.profile, "DevToolsActivePort")
            while time.monotonic() < deadline:
                if os.path.exists(active):
                    lines = open(active, "r", encoding="utf-8").read().splitlines()
                    if len(lines) >= 2:
                        self.port = int(lines[0])
                        self.browser_ws = "ws://127.0.0.1:%s%s" % (lines[0], lines[1])
                        return
                if self.process.poll() is not None:
                    break
                time.sleep(0.1)
            problems.append("%s: %s" % (mode, self.tail()))
            try:
                self.process.kill()
            except Exception:
                pass
        raise BrowserError("the browser did not open a DevTools port (%s)"
                           % " | ".join(problems))

    def tail(self, limit: int = 400) -> str:
        try:
            with open(self.log_path, "rb") as handle:
                return handle.read()[-limit:].decode("utf-8", "replace").strip()
        except Exception:
            return "(no log)"

    def _http(self, path: str, method: str = "GET"):
        request = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path),
                                         method=method)
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read() or b"{}")

    def _pick_target(self) -> dict:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            pages = [target for target in self._http("/json/list")
                     if target.get("type") == "page"]
            if pages:
                return pages[0]
            time.sleep(0.1)
        raise BrowserError("the browser opened no page target")

    # -- protocol ----------------------------------------------------------
    def call(self, method: str, params=None, timeout: float = 30.0):
        self.next_id += 1
        message_id = self.next_id
        self.ws.send(json.dumps({"id": message_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = json.loads(self.ws.recv())
            if message.get("id") == message_id:
                if "error" in message:
                    raise BrowserError(method + ": " + json.dumps(message["error"])[:300])
                return message.get("result", {})
            if "method" in message:
                self.events.append(message)
        raise BrowserError("timed out waiting for " + method)

    def grant_clipboard(self, origin: str) -> str:
        """The clipboard is a permission in Chromium; grant it on the browser target."""
        if not self.browser_ws:
            return "no browser target"
        try:
            socket_ws = WS(self.browser_ws)
        except BrowserError as error:
            return str(error)
        try:
            socket_ws.send(json.dumps({"id": 1, "method": "Browser.grantPermissions",
                                       "params": {"origin": origin,
                                                  "permissions": ["clipboardReadWrite",
                                                                  "clipboardSanitizedWrite"]}}))
            return socket_ws.recv()[:120]
        except Exception as error:
            return type(error).__name__ + ": " + str(error)[:120]
        finally:
            socket_ws.close()

    def evaluate(self, expression: str, await_promise: bool = False, timeout: float = 30.0):
        result = self.call("Runtime.evaluate",
                           {"expression": expression, "returnByValue": True,
                            "awaitPromise": await_promise, "userGesture": True},
                           timeout=timeout)
        if result.get("exceptionDetails"):
            raise BrowserError("javascript: " + json.dumps(result["exceptionDetails"])[:300])
        return result.get("result", {}).get("value")

    def wait_for(self, expression: str, timeout: float = 30.0, interval: float = 0.15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                value = self.evaluate(expression)
            except BrowserError:
                value = None
            if value:
                return value
            time.sleep(interval)
        raise BrowserError("a condition never held: " + expression[:180])

    def navigate(self, url: str, timeout: float = 60.0) -> None:
        self.call("Page.navigate", {"url": url})
        self.wait_for("document.readyState === 'complete'", timeout=timeout)

    def box(self, selector: str):
        return self.evaluate(
            "(()=>{const e=document.querySelector(%s); if(!e) return null;"
            "e.scrollIntoView({block:'center',inline:'center'});"
            "const r=e.getBoundingClientRect();"
            "return {x:r.x+r.width/2,y:r.y+r.height/2,w:r.width,h:r.height,"
            "disabled:!!e.disabled,visible:!!e.offsetParent};})()"
            % json.dumps(selector))

    def click(self, selector: str, settle: float = 0.15) -> dict:
        """A real pointer press and release on the element's own centre."""
        found = self.box(selector)
        if found is None:
            raise BrowserError("no element for " + selector)
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent",
                      {"type": kind, "x": found["x"], "y": found["y"],
                       "button": "left", "clickCount": 1})
        if settle:
            time.sleep(settle)
        return found

    def text(self, selector: str) -> str:
        return (self.evaluate("(document.querySelector(%s)||{}).textContent||''"
                              % json.dumps(selector)) or "").strip()

    def screenshot(self, path) -> int:
        data = self.call("Page.captureScreenshot",
                         {"format": "png", "captureBeyondViewport": False}, timeout=60)
        raw = base64.b64decode(data["data"])
        with open(path, "wb") as handle:
            handle.write(raw)
        return len(raw)

    def pdf(self, path) -> int:
        data = self.call("Page.printToPDF", {"printBackground": True,
                                             "preferCSSPageSize": True}, timeout=90)
        raw = base64.b64decode(data["data"])
        with open(path, "wb") as handle:
            handle.write(raw)
        return len(raw)

    def close(self) -> None:
        try:
            if self.ws is not None:
                self.ws.close()
        except Exception:
            pass
        try:
            if self.process is not None:
                self.process.terminate()
                self.process.wait(timeout=10)
        except Exception:
            try:
                self.process.kill()
            except Exception:
                pass
        shutil.rmtree(self.profile, ignore_errors=True)


def find_browser():
    """The first Chromium-family binary on this machine, or None."""
    candidates = []
    override = os.environ.get("SOLAR_QA_BROWSER")
    if override:
        candidates.append(override)
    if os.name == "nt":
        for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"),
                     os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            candidates.append(os.path.join(base, "Microsoft", "Edge", "Application",
                                           "msedge.exe"))
            candidates.append(os.path.join(base, "Google", "Chrome", "Application",
                                           "chrome.exe"))
    for name in ("msedge", "chrome", "google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    candidates += ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
                   "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                   "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None
