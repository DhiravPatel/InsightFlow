"""Answer cache v2 (IF-SYS-112, SEC2-07).

Key = SHA-256 over tenant, policy fingerprint (which includes the hierarchy version), the
compiled statements *with their bound parameters* (so "today" asked on different days never
collides), IR hash, data version, metric versions + approvals, locale and persona (V01).
Entries live in InsightFlow's own DuckDB file with a size cap and least-recently-used
eviction (V03). Only ``answered`` responses are cached.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb


def _encode(value: Any) -> Any:
    """JSON default hook that keeps result types exact (a cache hit must equal a fresh answer)."""
    if isinstance(value, Decimal):
        return {"__t": "decimal", "v": str(value)}
    if isinstance(value, datetime):
        return {"__t": "datetime", "v": value.isoformat()}
    if isinstance(value, date):
        return {"__t": "date", "v": value.isoformat()}
    if isinstance(value, tuple | set | frozenset):
        return list(value)
    raise TypeError(f"cannot cache value of type {type(value).__name__}")


def _decode(obj: dict[str, Any]) -> Any:
    t = obj.get("__t")
    if t == "decimal":
        return Decimal(obj["v"])
    if t == "datetime":
        return datetime.fromisoformat(obj["v"])
    if t == "date":
        return date.fromisoformat(obj["v"])
    return obj


def cache_key(parts: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


class AnswerCache:
    def __init__(self, path: str | Path, *, max_mb: int) -> None:
        self.path = Path(path)
        self.max_bytes = max_mb * 1024 * 1024
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(
            str(self.path),
            config={
                "enable_external_access": False,
                "autoinstall_known_extensions": False,
                "autoload_known_extensions": False,
            },
        )
        self._con.execute(
            "CREATE TABLE IF NOT EXISTS answers (key VARCHAR PRIMARY KEY, "
            "tenant_id VARCHAR NOT NULL, created_at TIMESTAMP NOT NULL, "
            "last_used TIMESTAMP NOT NULL, size_bytes BIGINT NOT NULL, body VARCHAR NOT NULL)"
        )

    @property
    def enabled(self) -> bool:
        return self.max_bytes > 0

    def get(self, key: str, tenant_id: str) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        with self._lock:
            row = self._con.execute(
                "SELECT body FROM answers WHERE key = ? AND tenant_id = ?", [key, tenant_id]
            ).fetchone()
            if row is None:
                return None
            self._con.execute(
                "UPDATE answers SET last_used = ? WHERE key = ?",
                [datetime.now(UTC).replace(tzinfo=None), key],
            )
        body: dict[str, Any] = json.loads(row[0], object_hook=_decode)
        return body

    def put(self, key: str, tenant_id: str, body: Mapping[str, Any]) -> None:
        if not self.enabled:
            return
        text = json.dumps(body, sort_keys=True, default=_encode)
        size = len(text.encode())
        if size > self.max_bytes:
            return
        now = datetime.now(UTC).replace(tzinfo=None)
        with self._lock:
            self._con.execute(
                "INSERT OR REPLACE INTO answers VALUES (?, ?, ?, ?, ?, ?)",
                [key, tenant_id, now, now, size, text],
            )
            self._evict()

    def _evict(self) -> None:
        total = self._con.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM answers").fetchone()
        used = int(total[0]) if total else 0
        while used > self.max_bytes:
            victim = self._con.execute(
                "SELECT key, size_bytes FROM answers ORDER BY last_used ASC, created_at ASC LIMIT 1"
            ).fetchone()
            if victim is None:
                break
            self._con.execute("DELETE FROM answers WHERE key = ?", [victim[0]])
            used -= int(victim[1])

    def size_bytes(self) -> int:
        with self._lock:
            row = self._con.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM answers").fetchone()
        return int(row[0]) if row else 0

    def clear_tenant(self, tenant_id: str) -> None:
        with self._lock:
            self._con.execute("DELETE FROM answers WHERE tenant_id = ?", [tenant_id])

    def close(self) -> None:
        with self._lock:
            self._con.close()
