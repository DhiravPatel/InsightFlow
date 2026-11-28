"""Answer cache v2 (IF-SYS-112, SEC2-07).

Key = SHA-256 over tenant, policy fingerprint (which includes the hierarchy version), the
compiled statements *with their bound parameters* (so "today" asked on different days never
collides), IR hash, data version, metric versions + approvals, locale and persona (V01).
Entries live in InsightFlow's own DuckDB file with a size cap and least-recently-used
eviction (V03). Only ``answered`` responses are cached.

The cache is derived data, so it never stops an answer (M20 fault injection, ADR-053): a
file that DuckDB cannot open or read is moved aside as ``<name>.corrupt-<UTC time>`` and a
fresh cache is created; if that also fails the cache is disabled for the process. A read or
write error at run time counts as a miss or a skipped write and is logged.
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

from insightflow.obs.logging import get_logger

_log = get_logger(__name__)
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS answers (key VARCHAR PRIMARY KEY, "
    "tenant_id VARCHAR NOT NULL, created_at TIMESTAMP NOT NULL, "
    "last_used TIMESTAMP NOT NULL, size_bytes BIGINT NOT NULL, body VARCHAR NOT NULL)"
)
_CONFIG = {
    "enable_external_access": False,
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
}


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
        self.recovered_from: Path | None = None  # where a corrupt file was moved, if any
        self.errors = 0  # run-time read/write failures treated as misses
        self._con: duckdb.DuckDBPyConnection | None = None
        try:
            self._con = self._open()
        except duckdb.Error as exc:
            self.recovered_from = self._set_aside()
            _log.warning(
                "answer cache unreadable (%s); moved to %s and recreated",
                type(exc).__name__,
                self.recovered_from,
            )
            try:
                self._con = self._open()
            except duckdb.Error as exc2:
                _log.warning("answer cache disabled: %s", type(exc2).__name__)
                self.max_bytes = 0

    def _open(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(str(self.path), config=_CONFIG)  # type: ignore[arg-type]
        try:
            con.execute(_SCHEMA)
            con.execute("SELECT count(*), COALESCE(SUM(size_bytes), 0) FROM answers").fetchone()
        except duckdb.Error:
            con.close()
            raise
        return con

    def _set_aside(self) -> Path:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        dest = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        if self.path.exists():
            self.path.replace(dest)
        wal = self.path.with_name(self.path.name + ".wal")
        if wal.exists():
            wal.replace(dest.with_name(dest.name + ".wal"))
        return dest

    def _failed(self, what: str, exc: Exception) -> None:
        self.errors += 1
        _log.warning("answer cache %s failed (%s); continuing without it", what, type(exc).__name__)

    @property
    def enabled(self) -> bool:
        return self.max_bytes > 0 and self._con is not None

    @property
    def con(self) -> duckdb.DuckDBPyConnection:
        assert self._con is not None
        return self._con

    def get(self, key: str, tenant_id: str) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        with self._lock:
            try:
                row = self.con.execute(
                    "SELECT body FROM answers WHERE key = ? AND tenant_id = ?", [key, tenant_id]
                ).fetchone()
                if row is None:
                    return None
                self.con.execute(
                    "UPDATE answers SET last_used = ? WHERE key = ?",
                    [datetime.now(UTC).replace(tzinfo=None), key],
                )
            except duckdb.Error as exc:
                self._failed("read", exc)
                return None
        try:
            body: dict[str, Any] = json.loads(row[0], object_hook=_decode)
        except (ValueError, TypeError, KeyError) as exc:  # damaged entry: drop it, answer fresh
            self._failed("decode", exc)
            self.discard(key)
            return None
        return body

    def discard(self, key: str) -> None:
        if not self.enabled:
            return
        with self._lock:
            try:
                self.con.execute("DELETE FROM answers WHERE key = ?", [key])
            except duckdb.Error as exc:
                self._failed("delete", exc)

    def put(self, key: str, tenant_id: str, body: Mapping[str, Any]) -> None:
        if not self.enabled:
            return
        text = json.dumps(body, sort_keys=True, default=_encode)
        size = len(text.encode())
        if size > self.max_bytes:
            return
        now = datetime.now(UTC).replace(tzinfo=None)
        with self._lock:
            try:
                self.con.execute(
                    "INSERT OR REPLACE INTO answers VALUES (?, ?, ?, ?, ?, ?)",
                    [key, tenant_id, now, now, size, text],
                )
                self._evict()
            except duckdb.Error as exc:
                self._failed("write", exc)

    def _evict(self) -> None:
        total = self.con.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM answers").fetchone()
        used = int(total[0]) if total else 0
        while used > self.max_bytes:
            victim = self.con.execute(
                "SELECT key, size_bytes FROM answers ORDER BY last_used ASC, created_at ASC LIMIT 1"
            ).fetchone()
            if victim is None:
                break
            self.con.execute("DELETE FROM answers WHERE key = ?", [victim[0]])
            used -= int(victim[1])

    def size_bytes(self) -> int:
        if self._con is None:
            return 0
        with self._lock:
            row = self.con.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM answers").fetchone()
        return int(row[0]) if row else 0

    def clear_tenant(self, tenant_id: str) -> None:
        if self._con is None:
            return
        with self._lock:
            self.con.execute("DELETE FROM answers WHERE tenant_id = ?", [tenant_id])

    def close(self) -> None:
        with self._lock:
            if self._con is not None:
                self._con.close()
                self._con = None
