"""The deployed endpoint, over https, with nothing between the probe and the socket.

http.client rather than urllib on purpose: urllib honours HTTP_PROXY/HTTPS_PROXY, and
this machine may well have one set for a corporate network. A probe that quietly went
through a proxy would be reporting on the proxy, not on the deployment. No redirects,
no retries, no cookie jar.
"""

from __future__ import annotations

import http.client
import json
import os
import ssl
import time
from urllib.parse import urlsplit

# The API the judge page calls, and the page itself. Both are overridable so a
# redeploy can be pointed at without editing a suite file.
DEFAULT_API = "https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com"
DEFAULT_PAGE = "https://anjney-lawaniya.github.io/Solar_Clerk/"
PAGES_ORIGIN = "https://anjney-lawaniya.github.io"
DEV_ORIGIN = "http://localhost:5173"
UNKNOWN_ORIGIN = "https://not-an-allowed-origin.example"

API_BASE = (os.environ.get("SOLAR_QA_API") or DEFAULT_API).rstrip("/")
PAGE_URL = os.environ.get("SOLAR_QA_PAGE") or DEFAULT_PAGE


class Answer:
    __slots__ = ("method", "url", "status", "headers", "raw", "text", "json",
                 "elapsed_ms", "error")

    def __init__(self, method, url):
        self.method, self.url = method, url
        self.status, self.headers, self.raw, self.text, self.json = None, {}, b"", "", None
        self.elapsed_ms, self.error = 0, ""

    def header(self, name, default=""):
        return self.headers.get(name.lower(), default)

    def summary(self) -> dict:
        return {"status": self.status, "content_type": self.header("content-type"),
                "cors": self.header("access-control-allow-origin") or None,
                "elapsed_ms": self.elapsed_ms,
                "error": self.error or None}


def request(method: str, url: str, body=None, headers=None, timeout: float = 45.0) -> Answer:
    """One request, one response. A dropped connection is evidence, not a crash."""
    answer = Answer(method, url)
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        answer.error = "unsupported scheme " + parts.scheme
        return answer
    payload = None
    if body is not None:
        payload = body if isinstance(body, (bytes, bytearray)) else json.dumps(
            body, ensure_ascii=False).encode("utf-8")
    sent = {"Accept": "application/json"}
    if payload is not None:
        sent["Content-Type"] = "application/json"
    for name, value in (headers or {}).items():
        if value is not None:
            sent[name] = value
    started = time.monotonic()
    connection = None
    try:
        if parts.scheme == "https":
            context = ssl.create_default_context()
            connection = http.client.HTTPSConnection(parts.hostname, parts.port or 443,
                                                    timeout=timeout, context=context)
        else:
            connection = http.client.HTTPConnection(parts.hostname, parts.port or 80,
                                                   timeout=timeout)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        connection.request(method, path, body=payload, headers=sent)
        response = connection.getresponse()
        answer.raw = response.read()
        answer.status = int(response.status)
        answer.headers = {name.lower(): value for name, value in response.getheaders()}
        answer.text = answer.raw.decode("utf-8", "replace")
        if answer.text:
            try:
                answer.json = json.loads(answer.text)
            except ValueError:
                answer.json = None
    except Exception as error:  # a network failure is a recorded fact
        answer.error = type(error).__name__ + ": " + str(error)[:240]
    finally:
        answer.elapsed_ms = int((time.monotonic() - started) * 1000)
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
    return answer


def api(path: str, method: str = "GET", body=None, headers=None, timeout: float = 45.0) -> Answer:
    return request(method, API_BASE + path, body=body, headers=headers, timeout=timeout)


def reachable() -> tuple:
    """(ok, reason). Called once, before any probe that needs the network."""
    answer = api("/v1/health", timeout=20.0)
    if answer.error:
        return False, ("the deployed API could not be reached from this machine: "
                       + answer.error)
    if answer.status is None:
        return False, "the deployed API returned no status"
    return True, ""
