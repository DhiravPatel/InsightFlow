"""Local metadata store: SQLite WAL with embedded, checksummed migrations (ADR-005).

* Every migration runs in one transaction; a failure leaves the store exactly as before.
* Before applying pending migrations to an existing store, a consistent snapshot is written
  with the SQLite online backup API (ZC-OPS-02).
* A store written by a newer InsightFlow (unknown migration versions) or whose applied
  migration checksums differ from the shipped files is refused, never "repaired" silently.
* All catalog/semantic APIs take ``tenant_id`` explicitly and every query filters on it.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from insightflow.catalog.connectors.base import (
    CatalogSnapshot,
    ColumnInfo,
    ForeignKey,
    Relationship,
    TableInfo,
)
from insightflow.errors import StoreError
from insightflow.obs.logging import get_logger

log = get_logger("insightflow.catalog.store")


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def builtin_migrations() -> tuple[Migration, ...]:
    pkg = resources.files("insightflow.catalog.migrations")
    found: list[Migration] = []
    for entry in pkg.iterdir():
        name = entry.name
        if name.endswith(".sql") and name[:4].isdigit():
            found.append(Migration(int(name[:4]), name, entry.read_text(encoding="utf-8")))
    found.sort(key=lambda m: m.version)
    versions = [m.version for m in found]
    if versions != list(range(1, len(found) + 1)):
        raise StoreError(f"migration versions must be contiguous from 1, got {versions}")
    return tuple(found)


def _split_sql(sql: str) -> list[str]:
    statements: list[str] = []
    buf = ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            stmt = buf.strip()
            if stmt and not all(
                ln.strip().startswith("--") or not ln.strip() for ln in stmt.splitlines()
            ):
                statements.append(stmt)
            buf = ""
    if buf.strip() and not all(
        ln.strip().startswith("--") or not ln.strip() for ln in buf.splitlines()
    ):
        raise StoreError("migration has an incomplete trailing statement")
    return statements


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class GoldenResultRecord:
    test_id: str
    passed: bool
    result_hash: str
    detail: str
    run_at: str


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    metric_id: str
    version: int
    approved_by: str
    approved_at: str
    note: str


class MetadataStore:
    def __init__(self, path: str | Path, *, migrations: Sequence[Migration] | None = None) -> None:
        self.path = Path(path)
        self._migrations = tuple(migrations) if migrations is not None else builtin_migrations()
        self._lock = threading.RLock()
        self._con: sqlite3.Connection | None = None

    # -- lifecycle --------------------------------------------------------------------

    def open(self, *, migrate: bool = True) -> MetadataStore:
        with self._lock:
            if self._con is not None:
                return self
            self.path.parent.mkdir(parents=True, exist_ok=True)
            existed = self.path.exists() and self.path.stat().st_size > 0
            try:
                con = sqlite3.connect(
                    self.path, isolation_level=None, check_same_thread=False, timeout=5.0
                )
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("PRAGMA foreign_keys=ON")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("PRAGMA busy_timeout=5000")
                check = con.execute("PRAGMA quick_check").fetchone()[0]
            except sqlite3.DatabaseError as exc:
                raise StoreError(
                    f"metadata store {self.path} is not a valid SQLite database",
                    code="IF-STORE-CORRUPT",
                    internal=str(exc),
                ) from None
            if check != "ok":
                con.close()
                raise StoreError(
                    f"metadata store {self.path} failed integrity check",
                    code="IF-STORE-CORRUPT",
                    internal=str(check),
                )
            con.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, "
                "name TEXT NOT NULL, checksum TEXT NOT NULL, applied_at TEXT NOT NULL)"
            )
            self._con = con
            try:
                self._verify_applied()
                if migrate and self.pending():
                    self.migrate_with_backup(backup=existed)
            except Exception:
                self.close()
                raise
            return self

    def close(self) -> None:
        with self._lock:
            if self._con is not None:
                self._con.close()
                self._con = None

    def __enter__(self) -> MetadataStore:
        return self.open()

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def con(self) -> sqlite3.Connection:
        if self._con is None:
            raise StoreError("metadata store is not open", code="IF-STORE-CLOSED")
        return self._con

    def transaction(self) -> Any:
        """Public write transaction (``BEGIN IMMEDIATE`` ... ``COMMIT``/``ROLLBACK``)."""
        return self._tx()

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        """Read from the store (InsightFlow's own metadata, never customer data)."""
        with self._lock:
            return list(self.con.execute(sql, params).fetchall())

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            con = self.con
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            else:
                con.execute("COMMIT")

    # -- migrations -------------------------------------------------------------------

    def applied_versions(self) -> dict[int, str]:
        with self._lock:
            rows = self.con.execute("SELECT version, checksum FROM schema_migrations").fetchall()
        return {int(v): str(c) for v, c in rows}

    def _verify_applied(self) -> None:
        applied = self.applied_versions()
        known = {m.version: m for m in self._migrations}
        too_new = sorted(v for v in applied if v not in known)
        if too_new:
            raise StoreError(
                f"metadata store has migrations {too_new} unknown to this InsightFlow version; "
                "upgrade InsightFlow or restore a backup",
                code="IF-STORE-TOO-NEW",
            )
        for v, checksum in applied.items():
            if known[v].checksum != checksum:
                raise StoreError(
                    f"applied migration {known[v].name} differs from the shipped file",
                    code="IF-STORE-MIGRATION-MISMATCH",
                )

    def pending(self) -> tuple[Migration, ...]:
        applied = self.applied_versions()
        return tuple(m for m in self._migrations if m.version not in applied)

    def migrate(self, *, dry_run: bool = False) -> tuple[Migration, ...]:
        pending = self.pending()
        if dry_run:
            return pending
        for m in pending:
            statements = _split_sql(m.sql)
            try:
                with self._tx() as con:
                    for stmt in statements:
                        con.execute(stmt)
                    con.execute(
                        "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
                        "VALUES (?, ?, ?, ?)",
                        (m.version, m.name, m.checksum, _now()),
                    )
            except sqlite3.Error as exc:
                raise StoreError(
                    f"migration {m.name} failed and was rolled back",
                    code="IF-STORE-MIGRATION-FAILED",
                    internal=str(exc),
                ) from None
            log.info("store.migrated", extra={"event": "store.migrated", "migration": m.name})
        return pending

    def migrate_with_backup(
        self, *, backup: bool = True
    ) -> tuple[tuple[Migration, ...], Path | None]:
        """ZC-OPS-02: snapshot an existing store before applying pending migrations."""
        if not self.pending():
            return (), None
        dest = None
        if backup and self.applied_versions():
            dest = self.backup(self._pre_migration_backup_path())
        return self.migrate(), dest

    def _pre_migration_backup_path(self) -> Path:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        return self.path.with_name(f"{self.path.name}.pre-migration-{stamp}.bak")

    def backup(self, dest: str | Path) -> Path:
        """Consistent online snapshot (ZC-OPS-01). Refuses to overwrite an existing file."""
        dest = Path(dest)
        if dest.exists():
            raise StoreError(f"backup destination {dest} already exists", code="IF-STORE-BACKUP")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            target = sqlite3.connect(dest)
            try:
                self.con.backup(target)
            finally:
                target.close()
        return dest

    def integrity_check(self) -> str:
        with self._lock:
            return str(self.con.execute("PRAGMA integrity_check").fetchone()[0])

    # -- catalog ----------------------------------------------------------------------

    def upsert_source(
        self, tenant_id: str, source_id: str, kind: str, dsn_ref: str, capabilities: dict[str, Any]
    ) -> None:
        now = _now()
        with self._tx() as con:
            con.execute(
                "INSERT INTO sources (tenant_id, source_id, kind, dsn_ref, capabilities_json, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (tenant_id, source_id) DO UPDATE SET kind=excluded.kind, "
                "dsn_ref=excluded.dsn_ref, capabilities_json=excluded.capabilities_json, "
                "updated_at=excluded.updated_at",
                (
                    tenant_id,
                    source_id,
                    kind,
                    dsn_ref,
                    json.dumps(capabilities, sort_keys=True),
                    now,
                    now,
                ),
            )

    def save_snapshot(self, tenant_id: str, snapshot: CatalogSnapshot) -> tuple[int, bool]:
        """Store a snapshot. Returns (version, created). Unchanged content -> no new version."""
        digest = snapshot.content_hash
        with self._tx() as con:
            row = con.execute(
                "SELECT version, content_hash FROM catalog_snapshots WHERE tenant_id=? AND "
                "source_id=? ORDER BY version DESC LIMIT 1",
                (tenant_id, snapshot.source_id),
            ).fetchone()
            if row is not None and row[1] == digest:
                return int(row[0]), False
            if (
                con.execute(
                    "SELECT 1 FROM sources WHERE tenant_id=? AND source_id=?",
                    (tenant_id, snapshot.source_id),
                ).fetchone()
                is None
            ):
                raise StoreError(
                    f"source {snapshot.source_id!r} is not registered for tenant",
                    code="IF-STORE-UNKNOWN-SOURCE",
                )
            version = (int(row[0]) + 1) if row else 1
            key = (tenant_id, snapshot.source_id, version)
            con.execute(
                "INSERT INTO catalog_snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    *key,
                    digest,
                    snapshot.dialect,
                    int(snapshot.truncated),
                    json.dumps(snapshot.to_json_obj(), sort_keys=True, default=str),
                    _now(),
                ),
            )
            for t in snapshot.tables:
                con.execute(
                    "INSERT INTO catalog_tables VALUES (?, ?, ?, ?, ?, ?)",
                    (*key, t.qualified_name, t.kind, t.row_count_estimate),
                )
                con.executemany(
                    "INSERT INTO catalog_columns VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            *key,
                            t.qualified_name,
                            c.name,
                            c.ordinal,
                            c.data_type,
                            c.logical_type,
                            int(c.nullable),
                            int(c.primary_key),
                            c.pii_class,
                            int(c.free_text),
                        )
                        for c in t.columns
                    ],
                )
            con.executemany(
                "INSERT INTO catalog_relationships VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        *key,
                        r.left_table,
                        ",".join(r.left_columns),
                        r.right_table,
                        ",".join(r.right_columns),
                        r.cardinality,
                        r.source,
                        r.status,
                    )
                    for r in snapshot.relationships
                ],
            )
        return version, True

    def latest_snapshot(self, tenant_id: str, source_id: str) -> tuple[int, CatalogSnapshot] | None:
        with self._lock:
            row = self.con.execute(
                "SELECT version, snapshot_json FROM catalog_snapshots WHERE tenant_id=? AND "
                "source_id=? ORDER BY version DESC LIMIT 1",
                (tenant_id, source_id),
            ).fetchone()
        if row is None:
            return None
        return int(row[0]), snapshot_from_obj(json.loads(row[1]))

    # -- semantic ---------------------------------------------------------------------

    def save_semantic_model(
        self, tenant_id: str, model_id: str, version: int, yaml_text: str
    ) -> bool:
        digest = hashlib.sha256(yaml_text.encode("utf-8")).hexdigest()
        with self._tx() as con:
            row = con.execute(
                "SELECT yaml_hash FROM semantic_models WHERE tenant_id=? AND "
                "model_id=? AND version=?",
                (tenant_id, model_id, version),
            ).fetchone()
            if row is not None:
                if row[0] != digest:
                    raise StoreError(
                        f"semantic model {model_id!r} version {version} already stored with "
                        "different content; bump semantic_model.version",
                        code="IF-STORE-VERSION-CONFLICT",
                    )
                return False
            con.execute(
                "INSERT INTO semantic_models VALUES (?, ?, ?, ?, ?, ?)",
                (tenant_id, model_id, version, digest, yaml_text, _now()),
            )
        return True

    def record_metric_version(
        self,
        tenant_id: str,
        metric_id: str,
        version: int,
        definition: dict[str, Any],
        owner: str | None,
    ) -> bool:
        body = json.dumps(definition, sort_keys=True, default=str)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        with self._tx() as con:
            row = con.execute(
                "SELECT definition_hash FROM metric_versions WHERE tenant_id=? AND "
                "metric_id=? AND version=?",
                (tenant_id, metric_id, version),
            ).fetchone()
            if row is not None:
                if row[0] != digest:
                    raise StoreError(
                        f"metric {metric_id!r} version {version} changed without a version bump",
                        code="IF-STORE-VERSION-CONFLICT",
                    )
                return False
            con.execute(
                "INSERT INTO metric_versions VALUES (?, ?, ?, ?, ?, ?, ?)",
                (tenant_id, metric_id, version, digest, body, owner, _now()),
            )
        return True

    def record_golden_result(
        self,
        tenant_id: str,
        metric_id: str,
        version: int,
        test_id: str,
        passed: bool,
        result_hash: str,
        detail: str,
    ) -> None:
        with self._tx() as con:
            con.execute(
                "INSERT INTO golden_results VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT "
                "(tenant_id, metric_id, version, test_id) DO UPDATE SET passed=excluded.passed, "
                "result_hash=excluded.result_hash, detail=excluded.detail, run_at=excluded.run_at",
                (
                    tenant_id,
                    metric_id,
                    version,
                    test_id,
                    int(passed),
                    result_hash,
                    detail[:4000],
                    _now(),
                ),
            )

    def golden_results(
        self, tenant_id: str, metric_id: str, version: int
    ) -> tuple[GoldenResultRecord, ...]:
        with self._lock:
            rows = self.con.execute(
                "SELECT test_id, passed, result_hash, detail, run_at FROM golden_results WHERE "
                "tenant_id=? AND metric_id=? AND version=? ORDER BY test_id",
                (tenant_id, metric_id, version),
            ).fetchall()
        return tuple(GoldenResultRecord(r[0], bool(r[1]), r[2], r[3], r[4]) for r in rows)

    def approve_metric(
        self, tenant_id: str, metric_id: str, version: int, approved_by: str, note: str = ""
    ) -> ApprovalRecord:
        now = _now()
        with self._tx() as con:
            con.execute(
                "INSERT INTO metric_approvals VALUES (?, ?, ?, ?, ?, ?)",
                (tenant_id, metric_id, version, approved_by, now, note),
            )
        return ApprovalRecord(metric_id, version, approved_by, now, note)

    def approval(self, tenant_id: str, metric_id: str, version: int) -> ApprovalRecord | None:
        with self._lock:
            r = self.con.execute(
                "SELECT approved_by, approved_at, note FROM metric_approvals WHERE tenant_id=? "
                "AND metric_id=? AND version=?",
                (tenant_id, metric_id, version),
            ).fetchone()
        return ApprovalRecord(metric_id, version, r[0], r[1], r[2]) if r else None

    def save_calibration(
        self, tenant_id: str, version: str, created_by: str, source: str, body_json: str
    ) -> None:
        with self._tx() as con:
            con.execute(
                "INSERT INTO confidence_calibrations VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT "
                "(tenant_id, version) DO UPDATE SET created_at=excluded.created_at",
                (tenant_id, version, _now(), created_by, source, body_json),
            )

    def latest_calibration(self, tenant_id: str = "*") -> tuple[str, str] | None:
        """(version, body_json) of the newest calibration for the tenant (or ``*``)."""
        with self._lock:
            r = self.con.execute(
                "SELECT version, body_json FROM confidence_calibrations WHERE tenant_id=? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (tenant_id,),
            ).fetchone()
        return (str(r[0]), str(r[1])) if r else None

    def approved_metric_versions(self, tenant_id: str) -> frozenset[tuple[str, int]]:
        with self._lock:
            rows = self.con.execute(
                "SELECT metric_id, version FROM metric_approvals WHERE tenant_id=?", (tenant_id,)
            ).fetchall()
        return frozenset((str(m), int(v)) for m, v in rows)


def snapshot_from_obj(obj: dict[str, Any]) -> CatalogSnapshot:
    tables = tuple(
        TableInfo(
            schema=t["schema"],
            name=t["name"],
            kind=t["kind"],
            columns=tuple(ColumnInfo(**c) for c in t["columns"]),
            primary_key=tuple(t["primary_key"]),
            unique_sets=tuple(tuple(u) for u in t["unique_sets"]),
            foreign_keys=tuple(
                ForeignKey(tuple(f["columns"]), f["ref_table"], tuple(f["ref_columns"]))
                for f in t["foreign_keys"]
            ),
            row_count_estimate=t["row_count_estimate"],
        )
        for t in obj["tables"]
    )
    rels = tuple(
        Relationship(
            r["left_table"],
            tuple(r["left_columns"]),
            r["right_table"],
            tuple(r["right_columns"]),
            r["cardinality"],
            r["source"],
            r["status"],
        )
        for r in obj["relationships"]
    )
    return CatalogSnapshot(obj["source_id"], obj["dialect"], tables, rels, obj["truncated"])
