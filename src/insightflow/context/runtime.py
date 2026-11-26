"""Runtime primitives shared by every layer: deadlines, cancellation and execution limits.

These live in the lowest layer (ADR-001) so connectors, the compiler and the executor can all
accept them without importing each other.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from insightflow.errors import ExecutionError


class CancelToken:
    """Thread-safe, one-shot cancellation signal with callbacks.

    Callbacks run once, on the thread that calls :meth:`cancel`, or immediately when added
    to an already-cancelled token. A failing callback never prevents the others from running.
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[], None]] = []
        self.reason: str | None = None

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self, reason: str = "cancelled") -> None:
        with self._lock:
            if self._event.is_set():
                return
            self.reason = reason
            self._event.set()
            callbacks, self._callbacks = self._callbacks, []
        for cb in callbacks:
            try:
                cb()
            except Exception:  # noqa: S112 - a broken callback must not block cancellation
                continue

    def add_callback(self, cb: Callable[[], None]) -> Callable[[], None]:
        """Register ``cb``; returns a function that unregisters it."""
        run_now = False
        with self._lock:
            if self._event.is_set():
                run_now = True
            else:
                self._callbacks.append(cb)
        if run_now:
            cb()

        def remove() -> None:
            with self._lock:
                if cb in self._callbacks:
                    self._callbacks.remove(cb)

        return remove

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise ExecutionError(f"operation cancelled ({self.reason})", code="IF-EXEC-CANCELLED")


@dataclass(frozen=True, slots=True)
class Deadline:
    """An absolute monotonic deadline."""

    at: float

    @classmethod
    def after(cls, seconds: float) -> Deadline:
        if seconds <= 0:
            raise ValueError("deadline must be in the future")
        return cls(time.monotonic() + seconds)

    def remaining(self) -> float:
        return self.at - time.monotonic()

    @property
    def expired(self) -> bool:
        return self.remaining() <= 0

    def raise_if_expired(self) -> None:
        if self.expired:
            raise ExecutionError(
                "deadline exceeded",
                code="IF-EXEC-TIMEOUT",
            )


@dataclass(frozen=True, slots=True)
class Limits:
    """Per-operation resource limits (v1 R08). Values come from ``runtime`` config."""

    max_rows: int = 10_000
    max_bytes: int = 64 * 1024 * 1024
    timeout_s: float = 30.0

    def __post_init__(self) -> None:
        if self.max_rows < 1 or self.max_bytes < 1 or self.timeout_s <= 0:
            raise ValueError("limits must be positive")


@dataclass(slots=True)
class OperationScope:
    """Deadline + cancellation for one operation. Created per request."""

    limits: Limits = field(default_factory=Limits)
    cancel: CancelToken = field(default_factory=CancelToken)
    deadline: Deadline | None = None

    def __post_init__(self) -> None:
        if self.deadline is None:
            self.deadline = Deadline.after(self.limits.timeout_s)

    def check(self) -> None:
        self.cancel.raise_if_cancelled()
        assert self.deadline is not None
        self.deadline.raise_if_expired()
