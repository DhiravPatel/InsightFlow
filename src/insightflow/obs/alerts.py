"""Operational and security alerts (ZC-OPS-04): log-level always, optional host webhook.

Every alert is logged on the ``insightflow.alerts`` logger at WARNING (or ERROR for
``critical``) with ``event="alert"``, so a host that already scrapes logs needs nothing else.
With ``observability.alerts.webhook_url`` set, alerts at or above ``min_severity`` are also
POSTed as JSON to that host-owned endpoint:

* under the zero-cost profile the URL must be loopback (config rule ZC-R8);
* the body is signed with HMAC-SHA256 in ``X-InsightFlow-Signature`` when ``secret_env``
  names an environment variable holding the secret;
* delivery runs on one background thread with a bounded queue (overflow is dropped and
  counted, never blocks an answer), 3 attempts with backoff, and a per-request timeout.

Alerts with the same ``dedupe_key`` within ``dedupe_seconds`` are suppressed (counted).
Details pass through the log redactor; callers never put question text, SQL or data values
in them.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import queue
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from insightflow.obs.logging import get_logger, redact_value
from insightflow.obs.metrics import Registry

Severity = Literal["info", "warning", "critical"]
_RANK = {"info": 0, "warning": 1, "critical": 2}
_log = get_logger("insightflow.alerts")


@dataclass(frozen=True, slots=True)
class Alert:
    kind: str
    severity: Severity
    summary: str
    details: Mapping[str, Any] = field(default_factory=dict)
    at: str = ""

    def body(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "summary": self.summary,
            "details": dict(self.details),
            "at": self.at,
            "source": "insightflow",
        }


class AlertSink:
    def __init__(
        self,
        *,
        webhook_url: str | None = None,
        secret_env: str | None = None,
        min_severity: Severity = "warning",
        dedupe_seconds: float = 600,
        timeout_s: float = 5,
        metrics: Registry | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        max_queue: int = 256,
    ) -> None:
        self.webhook_url = webhook_url
        self.secret_env = secret_env
        self.min_severity = min_severity
        self.dedupe_seconds = dedupe_seconds
        self.timeout_s = timeout_s
        self.metrics = metrics
        self._clock = clock
        self._sleep = sleep
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()
        self._queue: queue.Queue[Alert | None] = queue.Queue(maxsize=max_queue)
        self._worker: threading.Thread | None = None
        self.delivered = 0
        self.failed = 0
        self.dropped = 0
        self.suppressed = 0

    # -- public -----------------------------------------------------------------------

    def emit(
        self,
        kind: str,
        severity: Severity,
        summary: str,
        details: Mapping[str, Any] | None = None,
        *,
        dedupe_key: str | None = None,
    ) -> bool:
        """Log and (if configured) queue one alert. Returns False when deduplicated."""
        key = dedupe_key or f"{kind}:{summary}"
        now = self._clock()
        with self._lock:
            last = self._seen.get(key)
            if last is not None and now - last < self.dedupe_seconds:
                self.suppressed += 1
                self._count(kind, severity, "suppressed")
                return False
            self._seen[key] = now
            if len(self._seen) > 4096:  # bound memory: drop the oldest keys
                for k in sorted(self._seen, key=self._seen.__getitem__)[:1024]:
                    del self._seen[k]
        safe = {str(k): redact_value(str(k), v) for k, v in (details or {}).items()}
        alert = Alert(kind, severity, summary, safe, datetime.now(UTC).isoformat())
        log = _log.error if severity == "critical" else _log.warning
        log(
            "alert: %s",
            summary,
            extra={"event": "alert", "alert_kind": kind, "severity": severity, "details": safe},
        )
        self._count(kind, severity, "logged")
        if self.webhook_url and _RANK[severity] >= _RANK[self.min_severity]:
            self._start()
            try:
                self._queue.put_nowait(alert)
            except queue.Full:
                self.dropped += 1
                self._count(kind, severity, "dropped")
        return True

    def flush(self, timeout: float = 10) -> None:
        """Wait (bounded) until queued webhook deliveries are done."""
        deadline = time.monotonic() + timeout
        while self._queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.02)

    def close(self, timeout: float = 5) -> None:
        if self._worker is not None and self._worker.is_alive():
            with contextlib.suppress(queue.Full):
                self._queue.put(None, timeout=timeout)
            self._worker.join(timeout)

    # -- internals --------------------------------------------------------------------

    def _count(self, kind: str, severity: str, outcome: str) -> None:
        if self.metrics is not None:
            self.metrics.inc(
                "insightflow_alerts_total", kind=kind, severity=severity, outcome=outcome
            )

    def _start(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._run, name="insightflow-alerts", daemon=True
                )
                self._worker.start()

    def _run(self) -> None:
        while True:
            alert = self._queue.get()
            try:
                if alert is None:
                    return
                self._deliver(alert)
            finally:
                self._queue.task_done()

    def _deliver(self, alert: Alert) -> None:
        assert self.webhook_url is not None
        body = json.dumps(alert.body(), sort_keys=True, default=str).encode()
        headers = {"content-type": "application/json", "user-agent": "insightflow-alerts"}
        secret = os.environ.get(self.secret_env, "") if self.secret_env else ""
        if secret:
            headers["x-insightflow-signature"] = (
                "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            )
        for attempt in range(3):
            try:
                req = urllib.request.Request(  # noqa: S310 - http(s) by config schema
                    self.webhook_url, data=body, method="POST", headers=headers
                )
                # The URL is loopback under zero_cost (ZC-R8) and host-owned otherwise.
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:  # noqa: S310
                    if resp.status < 300:
                        self.delivered += 1
                        self._count(alert.kind, alert.severity, "delivered")
                        return
            except OSError:
                pass
            self._sleep(0.5 * (2**attempt))
        self.failed += 1
        self._count(alert.kind, alert.severity, "failed")
        _log.warning(
            "alert webhook delivery failed",
            extra={"event": "alert.delivery_failed", "alert_kind": alert.kind},
        )
