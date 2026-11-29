"""IF-SYS-019: a folder of CSV / Parquet files as a read-only source, queried in place."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from insightflow.catalog.connectors import create_connector
from insightflow.catalog.connectors.base import IntrospectScope
from insightflow.config.schema import ConnectorConfig
from insightflow.context.runtime import CancelToken, Deadline, Limits, OperationScope
from insightflow.errors import ConnectorError, ExecutionError

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import compat_matrix  # noqa: E402


def op() -> OperationScope:
    return OperationScope(Limits(), CancelToken(), Deadline.after(30))


@pytest.mark.parametrize("fmt", ["csv", "parquet"])
def test_rst_golden_tests_pass_on_a_file_folder(fmt: str) -> None:
    r = compat_matrix.run_pack((f"files-{fmt}", None), "rst")
    assert r["tests"] > 0 and r["passed"] == r["tests"], r["failed"]


@pytest.fixture(scope="module")
def folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from insightflow.packs import load_pack

    w = tmp_path_factory.mktemp("files")
    ds = load_pack("rst").generate(seed=42, size="tiny")
    return compat_matrix.export_folder(ds.write_duckdb(w / "f.duckdb"), w / "export", "parquet")


def connector(path: Path) -> Any:
    return create_connector(ConnectorConfig(id="pos", kind="files", dsn=str(path)))


def raw(conn: Any, sql: str) -> Any:
    from insightflow import _seal
    from insightflow.catalog.connectors.base import CompiledQuery

    return CompiledQuery("duckdb", sql, {}, (), (), _seal.sign("duckdb", sql, ()))


def test_introspection_views_and_partitioned_folder(folder: Path) -> None:
    c = connector(folder)
    try:
        snap = c.introspect(IntrospectScope(), op())
        names = {t.name for t in snap.tables}
        assert {"bills", "bill_items", "outlets", "items", "payments"} <= names
        assert (folder / "bill_items").is_dir() or (
            folder / "bills"
        ).is_dir()  # one partitioned dataset
        assert all(t.kind == "view" for t in snap.tables)
        rows = c.execute(raw(c, "SELECT count(*) AS n FROM outlets"), op()).rows
        assert rows[0][0] == 5
    finally:
        c.close()


@pytest.mark.security
def test_engine_is_sealed_to_the_folder(folder: Path, tmp_path: Path) -> None:
    outside = tmp_path / "secret.csv"
    outside.write_text("pin\n1234\n")
    c = connector(folder)
    try:
        for sql in (f"SELECT * FROM read_csv('{outside}')", "SELECT * FROM read_csv('https://example.com/x.csv')",
                    "SELECT * FROM read_text('/etc/hosts')"):  # fmt: skip
            with pytest.raises(ExecutionError):
                c.execute(raw(c, sql), op())
        for sql in (
            "SET enable_external_access = true",
            "SET allowed_directories = ['/']",
            "INSTALL httpfs",
        ):
            with pytest.raises(ExecutionError):
                c.execute(
                    raw(c, sql), op()
                )  # connector refuses; the gateway never lets these through
        assert c.check_privileges().session_read_only is True
    finally:
        c.close()


def test_data_version_follows_file_changes(folder: Path) -> None:
    c = connector(folder)
    try:
        v1 = c.data_version(["outlets"], op())
        target = folder / "outlets.parquet"
        st = target.stat()
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        v2 = c.data_version(["outlets"], op())
        assert v1.kind == "file_stat" and v1.value != v2.value
    finally:
        c.close()


def test_missing_or_empty_folder(tmp_path: Path) -> None:
    for p in (tmp_path / "nope", tmp_path):
        with pytest.raises(ConnectorError) as e:
            connector(p)
        assert e.value.code == "IF-CONN-NOT-FOUND"
