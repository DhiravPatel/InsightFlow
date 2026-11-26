"""Metadata store: migrations, backup, corruption, tenancy (ADR-005, ZC-OPS-01/02, IF-SYS-075)."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from insightflow.catalog.connectors.base import CatalogSnapshot, IntrospectScope
from insightflow.catalog.discovery import discover
from insightflow.catalog.store import MetadataStore, Migration, builtin_migrations
from insightflow.context.runtime import OperationScope
from insightflow.errors import StoreError


def tables(path: Path) -> set[str]:
    con = sqlite3.connect(path)
    try:
        return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()


def test_fresh_store_applies_all_migrations_in_wal(tmp_path: Path) -> None:
    with MetadataStore(tmp_path / "c.db") as s:
        assert set(s.applied_versions()) == {m.version for m in builtin_migrations()}
        assert s.pending() == ()
        assert s.con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert s.integrity_check() == "ok"
    assert {"sources", "catalog_snapshots", "metric_versions", "metric_approvals"} <= tables(
        tmp_path / "c.db"
    )


def test_reopen_is_idempotent(tmp_path: Path) -> None:
    MetadataStore(tmp_path / "c.db").open().close()
    with MetadataStore(tmp_path / "c.db") as s:
        assert s.pending() == ()
    assert not list(tmp_path.glob("*.bak"))


def test_interrupted_migration_rolls_back_completely(tmp_path: Path) -> None:
    base = builtin_migrations()
    bad = Migration(len(base) + 1, "9999_bad.sql",
                    "CREATE TABLE half_done (x INTEGER);\nCREATE TABLE sources (dup INTEGER);\n")  # fmt: skip
    MetadataStore(tmp_path / "c.db").open().close()
    with pytest.raises(StoreError) as e:
        MetadataStore(tmp_path / "c.db", migrations=(*base, bad)).open()
    assert e.value.code == "IF-STORE-MIGRATION-FAILED"
    assert "half_done" not in tables(tmp_path / "c.db")
    with MetadataStore(tmp_path / "c.db") as s:
        assert max(s.applied_versions()) == len(base)
    # A pre-migration backup was taken before the failed attempt (ZC-OPS-02).
    backups = list(tmp_path.glob("c.db.pre-migration-*.bak"))
    assert len(backups) == 1 and "sources" in tables(backups[0])


def test_checksum_mismatch_and_newer_store_are_refused(tmp_path: Path) -> None:
    MetadataStore(tmp_path / "c.db").open().close()
    base = builtin_migrations()
    edited = (replace(base[0], sql=base[0].sql + "\n-- edited\n"), *base[1:])
    with pytest.raises(StoreError) as e:
        MetadataStore(tmp_path / "c.db", migrations=edited).open()
    assert e.value.code == "IF-STORE-MIGRATION-MISMATCH"
    with pytest.raises(StoreError) as e:
        MetadataStore(tmp_path / "c.db", migrations=base[:1]).open()
    assert e.value.code == "IF-STORE-TOO-NEW"


def test_corrupt_store_is_refused(tmp_path: Path) -> None:
    p = tmp_path / "c.db"
    p.write_bytes(b"this is not a sqlite database at all" * 100)
    with pytest.raises(StoreError) as e:
        MetadataStore(p).open()
    assert e.value.code == "IF-STORE-CORRUPT"


def test_dry_run_lists_pending_without_applying(tmp_path: Path) -> None:
    s = MetadataStore(tmp_path / "c.db").open(migrate=False)
    try:
        pending = s.migrate(dry_run=True)
        assert [m.version for m in pending] == [m.version for m in builtin_migrations()]
        assert s.applied_versions() == {}
    finally:
        s.close()


def _snapshot(conn: Any) -> CatalogSnapshot:
    return discover(conn, IntrospectScope(), OperationScope())


def test_snapshot_versioning_roundtrip_and_tenancy(tmp_path: Path, rst: Any) -> None:
    from insightflow.catalog.connectors.sqlite import SQLiteConnector

    snap = _snapshot(SQLiteConnector("pos", rst.sqlite_path))
    with MetadataStore(tmp_path / "c.db") as s:
        with pytest.raises(StoreError) as e:
            s.save_snapshot("acme", snap)
        assert e.value.code == "IF-STORE-UNKNOWN-SOURCE"
        s.upsert_source("acme", "pos", "sqlite", "/data/pos.db", {"dialect": "sqlite"})
        assert s.save_snapshot("acme", snap) == (1, True)
        assert s.save_snapshot("acme", snap) == (1, False)  # unchanged content
        changed = replace(snap, tables=snap.tables[:-1])
        assert s.save_snapshot("acme", changed) == (2, True)
        version, loaded = s.latest_snapshot("acme", "pos")  # type: ignore[misc]
        assert version == 2 and loaded.content_hash == changed.content_hash
        assert s.latest_snapshot("globex", "pos") is None  # tenant isolation
        n = s.con.execute(
            "SELECT COUNT(*) FROM catalog_columns WHERE tenant_id='acme' AND version=1"
        ).fetchone()[0]
        assert n == sum(len(t.columns) for t in snap.tables)


def test_backup_restore_roundtrip(tmp_path: Path) -> None:
    with MetadataStore(tmp_path / "c.db") as s:
        s.upsert_source("acme", "pos", "sqlite", "x", {})
        dest = s.backup(tmp_path / "backup" / "c.db")
        with pytest.raises(StoreError):
            s.backup(dest)  # never overwrite
    with MetadataStore(dest) as restored:
        assert restored.con.execute("SELECT source_id FROM sources").fetchall() == [("pos",)]
        assert restored.integrity_check() == "ok"


def test_versions_cannot_change_without_bump(tmp_path: Path) -> None:
    with MetadataStore(tmp_path / "c.db") as s:
        assert s.record_metric_version("acme", "net_sales", 1, {"expr": "a"}, "o")
        assert not s.record_metric_version("acme", "net_sales", 1, {"expr": "a"}, "o")
        with pytest.raises(StoreError) as e:
            s.record_metric_version("acme", "net_sales", 1, {"expr": "b"}, "o")
        assert e.value.code == "IF-STORE-VERSION-CONFLICT"
        assert s.record_metric_version("globex", "net_sales", 1, {"expr": "b"}, "o")  # other tenant
        assert s.save_semantic_model("acme", "m", 1, "a: 1")
        with pytest.raises(StoreError):
            s.save_semantic_model("acme", "m", 1, "a: 2")


def test_fifty_table_discovery_is_stable(tmp_path: Path) -> None:
    """M2 exit criterion: a 50-table catalog snapshot hashes identically across runs."""
    from insightflow.catalog.connectors.sqlite import SQLiteConnector

    db = tmp_path / "wide.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t00 (id INTEGER PRIMARY KEY, name TEXT, created_at TIMESTAMP)")
    for i in range(1, 50):
        con.execute(
            f"CREATE TABLE t{i:02d} (id INTEGER PRIMARY KEY, t{i - 1:02d}_id INTEGER "
            f"REFERENCES t{i - 1:02d} (id), amount DECIMAL(10,2), note TEXT, email TEXT)"
        )
    con.commit()
    con.close()
    c = SQLiteConnector("wide", db)
    first = discover(c, IntrospectScope(), OperationScope())
    second = discover(c, IntrospectScope(), OperationScope())
    assert len(first.tables) == 50 and len(first.relationships) == 49
    assert first.content_hash == second.content_hash
    with MetadataStore(tmp_path / "c.db") as s:
        s.upsert_source("acme", "wide", "sqlite", str(db), {})
        assert s.save_snapshot("acme", first) == (1, True)
        assert s.save_snapshot("acme", second) == (1, False)
        assert s.latest_snapshot("acme", "wide")[1].content_hash == first.content_hash  # type: ignore[index]
