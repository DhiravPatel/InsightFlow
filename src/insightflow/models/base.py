"""Model provider abstraction (§57, §61, §62).

Models are optional and local. A provider turns a prompt into **JSON text only**; callers
validate it against a closed schema (``ir.schema.validate_model_output``) before anything is
executed. Providers never see the database and never return SQL that is used.

``none`` is the default and the deterministic path never needs a model (CLAUDE.md #2).
"""

from __future__ import annotations

import hashlib
import ipaddress
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from insightflow.errors import InsightFlowError


class ModelError(InsightFlowError):
    code = "IF-MODEL-ERROR"


@dataclass(frozen=True, slots=True)
class Generation:
    text: str
    tokens: int
    provider: str
    model: str
    ms: float


class Provider(Protocol):
    name: str

    def generate_json(
        self, prompt: str, schema: dict[str, Any], *, max_tokens: int, timeout_s: float
    ) -> Generation: ...


class NoneProvider:
    """Models disabled: every call fails fast with a typed error."""

    name = "none"

    def generate_json(
        self, prompt: str, schema: dict[str, Any], *, max_tokens: int, timeout_s: float
    ) -> Generation:
        raise ModelError(
            "models are disabled (models.default_provider: none)", code="IF-MODEL-DISABLED"
        )


def require_loopback(url: str) -> str:
    """Zero-cost and privacy: a local model server must be on this machine (IX zero-cost)."""
    host = urlparse(url).hostname or ""
    try:
        ok = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        ok = False
    if not ok:
        raise ModelError(
            f"model server {url!r} is not on loopback; remote models are not allowed",
            code="IF-MODEL-REMOTE",
        )
    return url


def verify_sha256(path: Path, expected: str | None) -> None:
    """SEC2-11: refuse to load a model file whose SHA-256 does not match the configured one."""
    if expected is None:
        raise ModelError(
            f"model {path.name} has no configured sha256; refusing to load", code="IF-MODEL-HASH"
        )
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() != expected:
        raise ModelError(
            f"model {path.name} failed its sha256 check; refusing to load", code="IF-MODEL-HASH"
        )


class Gate:
    """ZC-HW-02: one generation at a time per resident model; concurrent requests wait in a
    bounded queue. A full queue or a wait past the deadline is ``IF-MODEL-BUSY``, which the
    caller treats like an unavailable model (deterministic path, with a limitation)."""

    def __init__(self, max_waiting: int = 4) -> None:
        self.max_waiting = max_waiting
        self._run = threading.Lock()
        self._count = threading.Lock()
        self.waiting = 0

    @contextmanager
    def slot(self, timeout_s: float) -> Iterator[None]:
        with self._count:
            if self.waiting >= self.max_waiting:
                raise ModelError("local model queue is full", code="IF-MODEL-BUSY")
            self.waiting += 1
        try:
            acquired = self._run.acquire(timeout=max(timeout_s, 0.0))
        finally:
            with self._count:
                self.waiting -= 1
        if not acquired:
            raise ModelError("local model busy past the deadline", code="IF-MODEL-BUSY")
        try:
            yield
        finally:
            self._run.release()


class Resident:
    """ZC-HW-01/02: one resident model per role, loaded lazily, unloaded after idle time."""

    def __init__(self, idle_unload_s: float) -> None:
        self.idle = idle_unload_s
        self._lock = threading.Lock()
        self._obj: Any = None
        self._last = 0.0

    def get(self, loader: Any) -> Any:
        with self._lock:
            now = time.monotonic()
            if self._obj is not None and self.idle and now - self._last > self.idle:
                self._obj = None  # idle unload
            if self._obj is None:
                self._obj = loader()
            self._last = now
            return self._obj

    @property
    def loaded(self) -> bool:
        return self._obj is not None

    def sweep(self) -> None:
        with self._lock:
            if self._obj is not None and self.idle and time.monotonic() - self._last > self.idle:
                self._obj = None
