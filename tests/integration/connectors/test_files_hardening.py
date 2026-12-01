"""IF-SYS-019 review hardening of the files source: cache versions, CSV typing, hive paths,
glob characters, writes, symlinks, writer temp files and view-name collisions."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import duckdb
import pytest

from insightflow import _seal
from insightflow.catalog.connectors.base import CompiledQuery, IntrospectScope
from insightflow.catalog.connectors.files import FilesConnector
from insightflow.context.runtime import CancelToken, Deadline, Limits, OperationScope
from insightflow.errors import ExecutionError


def op() -> OperationScope:
    return OperationScope(Limits(), CancelToken(), Deadline.after(30))


def q(sql: str) -> CompiledQuery:
    return CompiledQuery("duckdb", sql, {}, (), (), _seal.sign("duckdb", sql, ()))


def rows(c: FilesConnector, sql: str) -> list[tuple[Any, ...]]:
    return list(c.execute(q(sql), op()).rows)


def parquet(path: Path, select: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    duckdb.connect().execute(f"COPY ({select}) TO '{path}' (FORMAT parquet)")


def test_in_place_rewrite_changes_the_version_even_with_watermarks(tmp_path: Path) -> None:
    f = tmp_path / "sales.csv"
    f.write_text("id,amount\n1,10\n")
    (tmp_path / "other.csv").write_text("id\n1\n")
    c = FilesConnector("f", tmp_path)
    try:
        wm = {"other": "id"}  # _cache_key passes the whole watermark map
        v1 = c.data_version(["sales"], op(), wm)
        dir_mtime = tmp_path.stat().st_mtime_ns
        with f.open("w") as fh:  # rewrite in place: the directory entry is unchanged
            fh.write("id,amount\n1,99\n")
        os.utime(f, ns=(f.stat().st_atime_ns, f.stat().st_mtime_ns + 1_000_000_000))
        assert tmp_path.stat().st_mtime_ns == dir_mtime
        assert c.data_version(["sales"], op(), wm).value != v1.value
        assert rows(c, "SELECT amount FROM sales") == [(99,)]
    finally:
        c.close()


def test_decimals_after_the_sniff_sample_are_not_rounded(tmp_path: Path) -> None:
    lines = ["id,amount", *(f"{i},{i}" for i in range(30_000)), "30000,12.75"]
    (tmp_path / "pay.csv").write_text("\n".join(lines) + "\n")
    c = FilesConnector("f", tmp_path)
    try:
        assert rows(c, "SELECT amount FROM pay WHERE id = 30000") == [(12.75,)]
    finally:
        c.close()


def test_key_value_segments_above_the_folder_are_not_columns(tmp_path: Path) -> None:
    root = tmp_path / "region=north"
    root.mkdir()
    (root / "bills.csv").write_text("id,region\n1,south\n")
    parquet(root / "ds" / "year=2025" / "d.parquet", "SELECT 1 AS v")
    parquet(root / "flat" / "d.parquet", "SELECT 2 AS v")
    c = FilesConnector("f", root)
    try:
        assert rows(c, "SELECT * FROM bills") == [(1, "south")]  # the file's value is kept
        assert rows(c, "SELECT * FROM flat") == [(2,)]  # no hive column from the path
        assert "ds" not in c.files and "key=value" in c.skipped["ds"]
        assert any("ds" in f.message for f in c.check_privileges().findings)
    finally:
        c.close()
    clean = tmp_path / "clean"
    parquet(clean / "ds" / "year=2025" / "d.parquet", "SELECT 1 AS v")
    c = FilesConnector("f", clean)
    try:
        assert rows(c, "SELECT v, year FROM ds") == [(1, 2025)]  # partitions inside: kept
    finally:
        c.close()


def test_glob_characters_never_select_other_files(tmp_path: Path) -> None:
    (tmp_path / "a[1].csv").write_text("x\n1\n")
    (tmp_path / "a1.csv").write_text("x\n2\n")
    c = FilesConnector("f", tmp_path)
    try:
        assert set(c.files) == {"a1"} and "glob" in c.skipped["a[1].csv"]
        assert rows(c, "SELECT x FROM a1") == [(2,)]
    finally:
        c.close()


@pytest.mark.security
def test_writes_inside_the_folder_are_refused(tmp_path: Path) -> None:
    src = tmp_path / "bills.csv"
    src.write_text("id\n1\n")
    before = src.read_bytes()
    c = FilesConnector("f", tmp_path)
    try:
        for sql in (
            f"COPY (SELECT 2 AS id) TO '{src}'",
            f"COPY (SELECT 2 AS id) TO '{tmp_path / 'new.csv'}'",
            f"ATTACH '{tmp_path / 'x.duckdb'}' AS x",
            f"EXPORT DATABASE '{tmp_path / 'exp'}'",
            "SELECT 1; SELECT 2",
            "CREATE TABLE t AS SELECT 1",
        ):
            with pytest.raises(ExecutionError) as e:
                c.execute(q(sql), op())
            assert e.value.code == "IF-EXEC-READ-ONLY", sql
        assert src.read_bytes() == before
        assert sorted(p.name for p in tmp_path.iterdir()) == ["bills.csv"]
        report = c.check_privileges()
        assert report.session_read_only is True  # sealed engine + SELECT-only execute
    finally:
        c.close()


@pytest.mark.security
def test_symlinks_are_not_followed(tmp_path: Path) -> None:
    secret = tmp_path / "outside" / "secret.csv"
    secret.parent.mkdir()
    secret.write_text("api_key_header,pin\nx,1234\n")
    root = tmp_path / "src"
    root.mkdir()
    (root / "ok.csv").write_text("id\n1\n")
    (root / "leak.csv").symlink_to(secret)
    (root / "everything").symlink_to("/", target_is_directory=True)
    c = FilesConnector("f", root)
    try:
        snap = c.introspect(IntrospectScope(), op())
        cols = {col.name for t in snap.tables for col in t.columns}
        assert {t.name for t in snap.tables} == {"ok"}
        assert "api_key_header" not in cols
        assert c.skipped == {"leak.csv": "symbolic link", "everything": "symbolic link"}
    finally:
        c.close()


def test_writer_temp_files_inside_a_dataset_are_ignored(tmp_path: Path) -> None:
    ds = tmp_path / "sales"
    parquet(ds / "part-0.parquet", "SELECT 10 AS amount")
    parquet(ds / "_temporary" / "0" / "part-0.parquet", "SELECT 10 AS amount")
    parquet(ds / ".part-1.parquet.tmp" / "x.parquet", "SELECT 10 AS amount")
    parquet(ds / "_delta_log" / "c.parquet", "SELECT 10 AS amount")
    c = FilesConnector("f", tmp_path)
    try:
        assert rows(c, "SELECT sum(amount) FROM sales") == [(10,)]
    finally:
        c.close()


def test_name_collisions_are_reported_not_silently_resolved(tmp_path: Path) -> None:
    (tmp_path / "orders.csv").write_text("id\n1\n")
    parquet(tmp_path / "orders.parquet", "SELECT 2 AS id")
    (tmp_path / "बिक्री.csv").write_text("id\n3\n")
    (tmp_path / "खर्च.csv").write_text("id\n4\n")
    c = FilesConnector("f", tmp_path)
    try:
        assert "orders" not in c.files
        assert "ambiguous" in c.skipped["orders.csv"] and "ambiguous" in c.skipped["orders.parquet"]
        hindi = sorted(n for n in c.files if n.startswith("t_"))
        assert len(hindi) == 2  # distinct, stable names for non-Latin file names
        assert sorted(
            rows(c, f"SELECT id FROM {hindi[0]} UNION ALL SELECT id FROM {hindi[1]}")
        ) == [(3,), (4,)]
    finally:
        c.close()


def test_removed_files_and_renamed_partitions_change_the_version(tmp_path: Path) -> None:
    parquet(tmp_path / "sales" / "region=a" / "data_0.parquet", "SELECT 1 AS v")
    (tmp_path / "items.csv").write_text("id\n1\n")
    gone = tmp_path / "old.csv"
    gone.write_text("id\n1\n")
    c = FilesConnector("f", tmp_path)
    try:
        v1 = c.data_version(["sales"], op())
        (tmp_path / "sales" / "region=a").rename(tmp_path / "sales" / "region=b")
        v2 = c.data_version(["sales"], op())
        assert v2.value != v1.value
        assert rows(c, "SELECT region FROM sales") == [("b",)]
        o1 = c.data_version(["old"], op())
        gone.unlink()
        o2 = c.data_version(["old"], op())  # no FileNotFoundError
        assert o2.value != o1.value
        assert rows(c, "SELECT id FROM items") == [(1,)]  # other questions still work
    finally:
        c.close()


def test_partition_values_are_typed_so_time_filters_bind(tmp_path: Path) -> None:
    """DuckDB's hive autocast leaves timestamps as text; a window filter then fails to bind
    (found by the compatibility matrix on the CRM, HRP, MKT, RTL and SAS packs)."""
    src = tmp_path / "src.duckdb"
    (tmp_path / "f").mkdir()
    con = duckdb.connect(str(src))
    con.execute("CREATE TABLE q AS SELECT TIMESTAMP '2025-04-01' + INTERVAL (i) MONTH AS ts, "
                "lpad(CAST(i AS VARCHAR), 3, '0') AS code, i AS amount FROM range(6) t(i)")  # fmt: skip
    con.execute(f"COPY q TO '{tmp_path / 'f' / 'quotas'}' (FORMAT PARQUET, PARTITION_BY (ts))")
    con.execute(f"COPY q TO '{tmp_path / 'f' / 'codes'}' (FORMAT PARQUET, PARTITION_BY (code))")
    con.close()
    c = FilesConnector("f", tmp_path / "f")
    try:
        assert dict(c.files["quotas"].hive_types) == {"ts": "TIMESTAMP"}
        assert dict(c.files["codes"].hive_types) == {"code": "VARCHAR"}  # "007" stays text
        sql = ("SELECT sum(amount) FROM quotas WHERE ts >= TIMESTAMP '2025-05-01' "
               "AND ts < TIMESTAMP '2025-07-01'")  # fmt: skip
        assert rows(c, sql) == [(3,)]
        assert rows(c, "SELECT min(code) FROM codes") == [("000",)]
    finally:
        c.close()
