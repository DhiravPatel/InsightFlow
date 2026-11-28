"""Connector contract suite, run against SQLite and DuckDB (IF-SYS-009/013/014, ADR-008)."""

from __future__ import annotations

import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any

import pytest

from insightflow import _seal
from insightflow.catalog.connectors import create_connector
from insightflow.catalog.connectors.base import (
    CompiledQuery,
    IntrospectScope,
    OutputColumn,
    resolve_dsn,
)
from insightflow.catalog.connectors.duckdb import DuckDBConnector
from insightflow.catalog.connectors.sqlite import SQLiteConnector
from insightflow.config.schema import ConnectorConfig
from insightflow.context.runtime import CancelToken, Limits, OperationScope
from insightflow.errors import ConnectorError, ExecutionError


def raw(
    conn: Any, sql: str, params: dict[str, Any] | None = None, output: tuple[OutputColumn, ...] = ()
) -> CompiledQuery:
    """Seal arbitrary SQL *bypassing the gateway* to test connector-level defences."""
    dialect = conn.capabilities().dialect
    params = params or {}
    return CompiledQuery(dialect, sql, params, output, (), _seal.sign(dialect, sql, params.keys()))


def op(**kw: Any) -> OperationScope:
    return OperationScope(Limits(**kw))


def test_capabilities(conn: Any) -> None:
    caps = conn.capabilities()
    assert caps.dialect in ("sqlite", "duckdb")
    assert caps.supports_cancel and caps.supports_read_only_session


def test_introspect_reports_tables_keys_and_foreign_keys(conn: Any) -> None:
    snap = conn.introspect(IntrospectScope(), op())
    names = {t.name for t in snap.tables}
    assert {
        "bills",
        "bill_items",
        "outlets",
        "items",
        "categories",
        "customers",
        "payments",
    } <= names
    bills = snap.table("bills")
    assert bills is not None and bills.primary_key == ("bill_id",)
    assert {(f.columns, f.ref_table) for f in bills.foreign_keys} >= {(("outlet_id",), "outlets")}
    cols = {c.name: c for c in bills.columns}
    assert cols["settled_at"].logical_type == "timestamp"
    assert cols["sub_total"].logical_type in ("decimal", "float")
    assert cols["customer_id"].nullable and not cols["bill_id"].nullable


def test_introspect_respects_table_limit(conn: Any) -> None:
    snap = conn.introspect(IntrospectScope(max_tables=2), op())
    assert len(snap.tables) == 2 and snap.truncated


def test_unsealed_and_tampered_queries_are_refused(conn: Any) -> None:
    good = raw(conn, "SELECT 1 AS x")
    tampered = CompiledQuery(good.dialect, "SELECT 2 AS x", {}, (), (), good.seal)
    forged = CompiledQuery(good.dialect, "SELECT 1 AS x", {}, (), (), "0" * 64)
    for q in (tampered, forged):
        with pytest.raises(ExecutionError) as e:
            conn.execute(q, op())
        assert e.value.code == "IF-EXEC-UNSEALED"


def test_wrong_dialect_refused(conn: Any) -> None:
    other = "duckdb" if conn.capabilities().dialect == "sqlite" else "sqlite"
    q = CompiledQuery(other, "SELECT 1", {}, (), (), _seal.sign(other, "SELECT 1", ()))  # type: ignore[arg-type]
    with pytest.raises(ExecutionError) as e:
        conn.execute(q, op())
    assert e.value.code == "IF-EXEC-DIALECT"


@pytest.mark.security
@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO outlets VALUES (99, 'x', 'y')",
        "UPDATE bills SET sub_total = 0",
        "DELETE FROM bills",
        "DROP TABLE bills",
        "CREATE TABLE evil (x INTEGER)",
    ],
)
def test_writes_are_impossible_even_when_sealed(conn: Any, sql: str) -> None:
    with pytest.raises(ExecutionError) as e:
        conn.execute(raw(conn, sql), op())
    assert e.value.code in ("IF-EXEC-PERMISSION", "IF-EXEC-READONLY", "IF-EXEC-FAILED")
    count = conn.execute(raw(conn, "SELECT COUNT(*) AS n FROM bills"), op()).rows[0][0]
    assert count == 3000


@pytest.mark.security
def test_sqlite_blocks_attach_pragma_and_unknown_functions(rst: Any, tmp_path: Path) -> None:
    c = SQLiteConnector("s", rst.sqlite_path)
    for sql in (f"ATTACH DATABASE '{tmp_path / 'x.db'}' AS x", "PRAGMA writable_schema = ON",
                "SELECT load_extension('x')", "SELECT readfile('/etc/hosts')",
                "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT max(x) FROM c"):  # fmt: skip
        with pytest.raises(ExecutionError):
            c.execute(raw(c, sql), op(timeout_s=2))
    assert not (tmp_path / "x.db").exists()


@pytest.mark.security
def test_duckdb_blocks_file_access_and_settings(rst: Any) -> None:
    c = DuckDBConnector("d", rst.duckdb_path)
    try:
        for sql in ("SELECT * FROM read_csv('/etc/hosts')", "SET enable_external_access = true",
                    "INSTALL httpfs", "COPY bills TO '/tmp/insightflow-exfil.csv'"):  # fmt: skip
            with pytest.raises(ExecutionError):
                c.execute(raw(c, sql), op())
        assert not Path("/tmp/insightflow-exfil.csv").exists()
    finally:
        c.close()


def test_max_rows_truncates_and_flags(conn: Any) -> None:
    res = conn.execute(raw(conn, "SELECT bill_id FROM bills ORDER BY bill_id"), op(max_rows=10))
    assert res.row_count == 10 and res.truncated and res.truncation_reason == "max_rows"
    assert [r[0] for r in res.rows] == list(range(1, 11))


def test_max_bytes_truncates_and_flags(conn: Any) -> None:
    res = conn.execute(raw(conn, "SELECT customer_name, email FROM customers"), op(max_bytes=200))
    assert res.truncated and res.truncation_reason == "max_bytes"
    assert res.bytes_estimate <= 200


def test_bound_parameters_are_values_not_sql(conn: Any) -> None:
    style = conn.capabilities().param_style
    ph = ":p1" if style == "named_colon" else "$p1"
    evil = "Koramangala' OR '1'='1"
    res = conn.execute(
        raw(conn, f"SELECT COUNT(*) FROM outlets WHERE outlet_name = {ph}", {"p1": evil}), op()
    )
    assert res.rows[0][0] == 0


def _slow_sql(conn: Any) -> str:
    return "SELECT COUNT(*) FROM bill_items a, bill_items b, bill_items c"


def test_deadline_interrupts_long_query(conn: Any) -> None:
    started = time.monotonic()
    with pytest.raises(ExecutionError) as e:
        conn.execute(raw(conn, _slow_sql(conn)), op(timeout_s=0.3))
    elapsed = time.monotonic() - started
    assert e.value.code == "IF-EXEC-TIMEOUT"
    assert elapsed < 0.3 + 0.5, elapsed  # returns within 500 ms of the deadline


def test_cancel_interrupts_within_500ms(conn: Any) -> None:
    import threading

    scope = OperationScope(Limits(timeout_s=30), CancelToken())
    threading.Timer(0.2, scope.cancel.cancel).start()
    started = time.monotonic()
    with pytest.raises(ExecutionError) as e:
        conn.execute(raw(conn, _slow_sql(conn)), scope)
    assert e.value.code == "IF-EXEC-CANCELLED"
    assert time.monotonic() - started < 0.2 + 0.5


def test_error_messages_are_mapped_not_leaked(conn: Any) -> None:
    with pytest.raises(ExecutionError) as e:
        conn.execute(raw(conn, "SELECT nope FROM bills"), op())
    assert e.value.code == "IF-EXEC-SCHEMA"
    assert "nope" not in e.value.detail and e.value.internal


def test_data_version_watermark_and_stat(conn: Any) -> None:
    wm = conn.data_version(["bills"], op(), {"bills": "settled_at"})
    assert wm.kind == "watermark" and wm.per_table["bills"].startswith("2026-10")
    st = conn.data_version(["bills"], op())
    assert st.kind == "file_stat" and st.value
    with pytest.raises(ConnectorError):
        conn.data_version(["bills"], op(), {"bills": 'x"; DROP TABLE bills; --'})


def test_closed_connector_refuses_work(rst: Any) -> None:
    for c in (SQLiteConnector("s", rst.sqlite_path), DuckDBConnector("d", rst.duckdb_path)):
        c.close()
        with pytest.raises(ConnectorError):
            c.execute(raw(c, "SELECT 1"), op())


def test_privilege_report_warns_on_writable_file_and_not_when_read_only(
    rst: Any, tmp_path: Path
) -> None:
    for kind, src in (("sqlite", rst.sqlite_path), ("duckdb", rst.duckdb_path)):
        copy = tmp_path / f"copy.{kind}"
        shutil.copy(src, copy)
        cfg = ConnectorConfig(id="c", kind=kind, dsn=str(copy))  # type: ignore[arg-type]
        c = create_connector(cfg)
        writable = c.check_privileges()
        c.close()
        assert (
            writable.session_read_only and writable.credential_can_write and writable.has_warnings
        )
        os.chmod(copy, stat.S_IRUSR | stat.S_IRGRP)
        try:
            c = create_connector(cfg)
            ro = c.check_privileges()
            c.close()
            assert ro.session_read_only and not ro.credential_can_write and not ro.has_warnings
        finally:
            os.chmod(copy, stat.S_IRUSR | stat.S_IWUSR)


def test_dsn_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IF_TEST_DSN", "sqlite:///data/pos.db")
    assert resolve_dsn("env:IF_TEST_DSN") == "data/pos.db" or resolve_dsn(
        "env:IF_TEST_DSN"
    ).endswith("data/pos.db")
    assert resolve_dsn("rel.db", tmp_path) == str(tmp_path / "rel.db")
    with pytest.raises(ConnectorError) as e:
        resolve_dsn("env:IF_TEST_MISSING_VAR")
    assert e.value.code == "IF-CONN-DSN-MISSING"


def test_missing_database_and_unsupported_kind(tmp_path: Path) -> None:
    with pytest.raises(ConnectorError) as e:
        create_connector(ConnectorConfig(id="x", kind="sqlite", dsn=str(tmp_path / "none.db")))
    assert e.value.code == "IF-CONN-NOT-FOUND"
    with pytest.raises(ConnectorError) as e:
        create_connector(ConnectorConfig(id="x", kind="postgres", dsn="env:IF_UNSET"))
    assert e.value.code in ("IF-CONN-UNSUPPORTED", "IF-CONN-DSN-MISSING")


def test_sqlite_cancel_is_reported_as_cancel_even_before_the_progress_handler(
    rst: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (M20): under CPU load the interrupt landed before the progress handler ran,
    so a cancelled query was reported as IF-EXEC-TIMEOUT. With the progress handler made too
    sparse to ever run first, the cancel must still be reported as a cancel."""
    import threading

    from insightflow.catalog.connectors import sqlite as sqlite_mod

    monkeypatch.setattr(sqlite_mod, "_PROGRESS_STEPS", 2**30)
    c = SQLiteConnector("s", rst.sqlite_path)
    scope = OperationScope(Limits(timeout_s=30), CancelToken())
    threading.Timer(0.2, scope.cancel.cancel).start()
    started = time.monotonic()
    with pytest.raises(ExecutionError) as e:
        c.execute(raw(c, _slow_sql(c)), scope)
    assert e.value.code == "IF-EXEC-CANCELLED"
    assert time.monotonic() - started < 0.2 + 0.5
