"""Process plumbing: the QA venv, a free port, the backend server and a plain client.

The client talks over http.client rather than urllib so that no proxy environment
variable, no retry policy and no redirect handling sits between a probe and the
server. What the probe sends is what the server sees.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path


def venv_python(qa_dir: Path, log) -> tuple:
    """Create qa/.venv once and return (python_executable, created_note).

    A missing venv module is not fatal: the harness then runs the backend with the
    interpreter that started it, and says so in the run metadata.
    """
    venv_dir = qa_dir / ".venv"
    if os.name == "nt":
        candidate = venv_dir / "Scripts" / "python.exe"
    else:
        candidate = venv_dir / "bin" / "python"
    if candidate.exists():
        return str(candidate), "reused qa/.venv"
    try:
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    except Exception as error:
        log("venv creation failed, falling back to " + sys.executable + ": " + str(error))
        return sys.executable, "venv creation failed, using " + sys.executable
    if not candidate.exists():
        log("venv did not produce " + str(candidate) + ", using " + sys.executable)
        return sys.executable, "venv incomplete, using " + sys.executable
    return str(candidate), "created qa/.venv"


def install_requirements(python: str, qa_dir: Path, log) -> str:
    """Install qa/requirements.txt only when it lists something real."""
    path = qa_dir / "requirements.txt"
    if not path.exists():
        return "no requirements.txt"
    wanted = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
              if line.strip() and not line.strip().startswith("#")]
    if not wanted:
        return "no third-party dependencies to install"
    result = subprocess.run([python, "-m", "pip", "install", "--disable-pip-version-check",
                             "-q", "-r", str(path)], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=600)
    if result.returncode != 0:
        log("pip install failed: " + result.stdout.decode("utf-8", "replace")[-400:])
        return "pip install failed, suites may skip"
    return "installed " + ", ".join(wanted)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Client:
    """One HTTP client for one server, no proxy, no retries, no redirects."""

    def __init__(self, host: str, port: int, timeout: float = 60.0):
        self.host, self.port, self.timeout = host, port, timeout

    HEADER_NAMES = ("x-solar-session", "idempotency-key", "origin", "content-type",
                    "accept")

    def request(self, method: str, path: str, body=None, headers=None) -> dict:
        # A dict of header names passed in the body position is headers. The harness
        # uses both call shapes, and a JSON body never carries these keys.
        if headers is None and isinstance(body, dict) and body:
            names = [str(name).lower() for name in body]
            if all(name in self.HEADER_NAMES for name in names):
                body, headers = None, body
        sent = {}
        for name, value in (headers or {}).items():
            if value is not None:
                sent[name] = value
        payload = None
        if body is not None:
            payload = body if isinstance(body, (bytes, bytearray)) else json.dumps(
                body, ensure_ascii=False).encode("utf-8")
            if not any(name.lower() == "content-type" for name in sent):
                sent["Content-Type"] = "application/json"
        sent.setdefault("Accept", "application/json")
        connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        result = {"method": method, "path": path, "status": None, "headers": {},
                  "json": None, "text": None, "error": None}
        try:
            connection.request(method, path, body=payload, headers=sent)
            response = connection.getresponse()
            raw = response.read()
            result["status"] = int(response.status)
            result["headers"] = {name.lower(): value for name, value in response.getheaders()}
            text = raw.decode("utf-8", "replace")
            result["text"] = text[:2000]
            if text:
                try:
                    result["json"] = json.loads(text)
                except ValueError:
                    result["json"] = None
        except Exception as error:  # a dropped connection is evidence, not a crash
            result["error"] = type(error).__name__ + ": " + str(error)[:200]
        finally:
            connection.close()
        return result


class Backend:
    """The Plan B server as a subprocess, on a port nobody else is using."""

    def __init__(self, python: str, repo: Path, log_dir: Path, name: str,
                 env_extra=None, host: str = "127.0.0.1", port=None):
        self.python, self.repo = python, Path(repo)
        self.log_dir = Path(log_dir)
        self.name = name
        self.env_extra = dict(env_extra or {})
        self.host = host
        self.port = int(port or free_port())
        self.process = None
        self.log_path = self.log_dir / (name + ".log")
        self.command = []

    def env(self) -> dict:
        env = dict(os.environ)
        for name in ("WORKFLOW_ENABLED", "AI_ENABLED", "EVIDENCE_ENABLED", "AI_BACKEND",
                     "IMPORT_STATE_MACHINE_ARN", "AWS_PROFILE", "AWS_REGION",
                     "STORE_BACKEND", "STORE_LOCAL_DIR", "STORE_REGION"):
            env.pop(name, None)
        # Offline by construction: the two provider readers get a dead proxy, so a
        # probe that would need Open-Meteo fails fast and deterministically instead
        # of depending on this machine's network.
        dead = "http://127.0.0.1:1"
        env.update({"HTTP_PROXY": dead, "HTTPS_PROXY": dead, "http_proxy": dead,
                    "https_proxy": dead, "NO_PROXY": "", "no_proxy": "",
                    "PYTHONUNBUFFERED": "1", "PYTHONPATH": str(self.repo),
                    "AWS_EC2_METADATA_DISABLED": "true",
                    "SOLAR_BUILD": "qa-" + self.name})
        env.update(self.env_extra)
        return env

    def start(self, timeout: float = 40.0) -> "Backend":
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.command = [self.python, "-m", "backend.api", "--serve",
                        "--host", self.host, "--port", str(self.port)]
        handle = self.log_path.open("w", encoding="utf-8", errors="replace")
        self.process = subprocess.Popen(self.command, cwd=str(self.repo), env=self.env(),
                                        stdout=handle, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL)
        client = self.client()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("backend exited during startup: "
                                   + self.tail())
            answer = client.request("GET", "/v1/health")
            if answer.get("status") == 200:
                return self
            time.sleep(0.15)
        raise RuntimeError("backend did not answer /v1/health within "
                           + str(int(timeout)) + "s: " + self.tail())

    def client(self) -> Client:
        return Client(self.host, self.port)

    def tail(self, lines: int = 12) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "(no log)"
        return " | ".join(text.strip().splitlines()[-lines:])[:800]

    def stop(self) -> None:
        if self.process is None:
            return
        try:
            self.process.terminate()
            self.process.wait(timeout=10)
        except Exception:
            try:
                self.process.kill()
            except Exception:
                pass
        self.process = None
