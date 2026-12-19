"""The context a suite receives: paths, a client, deterministic keys, and closers."""

from __future__ import annotations

import uuid
from pathlib import Path

from .server import Backend, Client

NAMESPACE = uuid.UUID("0b5f7c31-9d4a-4e2b-8c66-71a2f0d3b9e4")


class Ctx:
    def __init__(self, *, repo: Path, run_dir: Path, store_dir: Path, client: Client,
                 python: str, run_id: str, log_dir: Path, host: str = "127.0.0.1",
                 port: int = 0, backend=None):
        self.repo = Path(repo)
        self.run_dir = Path(run_dir)
        self.store_dir = Path(store_dir)
        self.client = client
        self.python = python
        self.run_id = run_id
        self.log_dir = Path(log_dir)
        self.host = host
        self.port = port
        self.backend = backend
        # Aliases, so a suite written against a slightly different name still runs.
        self.http = client
        self.base_url = "http://" + host + ":" + str(port)
        self.out_dir = Path(run_dir)
        self.closers = []
        self._variant = None
        self._variant_error = None
        self.variant_store_dir = Path(run_dir) / "_store_variant"

    def key(self, name: str) -> str:
        """A deterministic UUID for a session or an idempotency key."""
        return str(uuid.uuid5(NAMESPACE, name))

    def variant(self):
        """A second backend with AI_ENABLED=1, a zero budget and evidence off."""
        if self._variant is not None:
            return self._variant
        if self._variant_error is not None:
            return None
        backend = Backend(self.python, self.repo, self.log_dir, "variant", env_extra={
            "AI_ENABLED": "1", "AI_DAILY_LIMIT": "0", "EVIDENCE_ENABLED": "0",
            "STORE_BACKEND": "file", "STORE_LOCAL_DIR": str(self.variant_store_dir),
        }, host=self.host)
        try:
            backend.start()
        except Exception as error:
            self._variant_error = str(error)
            return None
        self._variant = backend
        self.closers.append(backend.stop)
        return backend

    def close(self) -> None:
        for closer in reversed(self.closers):
            try:
                closer()
            except Exception:
                pass
