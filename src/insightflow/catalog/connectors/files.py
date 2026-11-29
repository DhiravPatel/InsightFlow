"""Folder of CSV / Parquet files as a read-only source (IF-SYS-019, ADR-057).

``dsn`` is a directory. Each ``<name>.csv``, ``<name>.csv.gz``, ``<name>.parquet`` and each
sub-directory of Parquet files (a partitioned dataset) becomes a view ``<name>`` over the files,
queried in place by an in-memory DuckDB (ZC-06: nothing is copied or imported).

The engine is sealed the moment the views exist:

* ``allowed_directories`` is the source directory only, then ``enable_external_access`` is
  turned off and the configuration locked. Reads elsewhere on disk, ``http(s)://`` and
  extension installs are refused by DuckDB itself;
* extension auto-install and auto-load are off (no runtime downloads);
* InsightFlow's safety gateway still admits only sealed ``SELECT`` statements, so no
  ``COPY``, ``ATTACH`` or DDL reaches the engine.

The data version is a hash of file names, sizes and modification times, so the answer cache
invalidates when a file is replaced. CSV columns are typed by DuckDB's sniffer.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import duckdb

from insightflow.catalog.connectors.base import (
    DataVersion,
    PrivilegeFinding,
    PrivilegeReport,
)
from insightflow.catalog.connectors.duckdb import DuckDBConnector
from insightflow.context.runtime import OperationScope
from insightflow.errors import ConnectorError

_NAME = re.compile(r"[^a-z0-9_]+")
MAX_TABLES = 500


def _view_name(stem: str) -> str:
    name = _NAME.sub("_", stem.lower()).strip("_")
    return name if name and not name[0].isdigit() else f"t_{name}"


def discover_files(root: Path) -> dict[str, tuple[str, str]]:
    """view name -> (reader, glob or file path) for the supported files directly in ``root``."""
    found: dict[str, tuple[str, str]] = {}
    for p in sorted(root.iterdir()):
        if p.name.startswith("."):
            continue
        low = p.name.lower()
        if p.is_file() and (low.endswith(".csv") or low.endswith(".csv.gz")):
            stem = p.name[: -len(".csv.gz")] if low.endswith(".csv.gz") else p.stem
            found.setdefault(_view_name(stem), ("read_csv", str(p)))
        elif p.is_file() and low.endswith(".parquet"):
            found.setdefault(_view_name(p.stem), ("read_parquet", str(p)))
        elif p.is_dir() and any(c.suffix.lower() == ".parquet" for c in p.rglob("*.parquet")):
            found.setdefault(_view_name(p.name), ("read_parquet", str(p / "**" / "*.parquet")))
    if len(found) > MAX_TABLES:
        raise ConnectorError(
            f"more than {MAX_TABLES} files in the source folder", code="IF-CONN-OPEN"
        )
    return found


def _quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


class FilesConnector(DuckDBConnector):
    def __init__(
        self,
        source_id: str,
        path: str | Path,
        *,
        max_memory_mb: int = 1024,
        threads: int | None = None,
    ) -> None:
        self.id = source_id
        self.path = Path(path)
        if not self.path.is_dir():
            raise ConnectorError(
                f"file folder not found for source {source_id!r}", code="IF-CONN-NOT-FOUND"
            )
        root = self.path.resolve()
        self.files = discover_files(root)
        if not self.files:
            raise ConnectorError(
                f"no CSV or Parquet files in the folder of source {source_id!r}",
                code="IF-CONN-NOT-FOUND",
            )
        config: dict[str, Any] = {
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "max_memory": f"{max_memory_mb}MB",
        }
        if threads is not None:
            config["threads"] = threads
        try:
            con = duckdb.connect(":memory:", config=config)
            con.execute(f"SET allowed_directories = [{_quote(str(root))}]")
            for name, (reader, target) in self.files.items():
                opts = (
                    ", header = true, sample_size = 20480"
                    if reader == "read_csv"
                    else (", hive_partitioning = true" if "**" in target else "")
                )
                # name is [a-z0-9_] by construction, reader is one of two literals, the path is
                # quoted: nothing here comes from a question or a model.
                con.execute(
                    f'CREATE VIEW "{name}" AS SELECT * FROM {reader}({_quote(target)}{opts})'  # noqa: S608
                )
            con.execute("SET enable_external_access = false")
            con.execute("SET lock_configuration = true")
        except duckdb.Error as exc:
            raise ConnectorError(
                "cannot open the file folder source", code="IF-CONN-OPEN", internal=str(exc)
            ) from None
        self._con = con
        self._lock = threading.Lock()
        self._closed = False

    def check_privileges(self) -> PrivilegeReport:
        writable = os.access(self.path, os.W_OK)
        findings = [
            PrivilegeFinding(
                "warning" if writable else "info",
                "the source folder is writable by this OS user"
                if writable
                else "the source folder is read-only for this user",
                "InsightFlow only reads the files (DuckDB views, external access locked to "
                "this folder); for least privilege make the folder read-only for this user."
                if writable
                else "",
            )
        ]
        return PrivilegeReport(self.id, True, writable, tuple(findings))

    def data_version(
        self, tables: Sequence[str], op: OperationScope, watermarks: dict[str, str] | None = None
    ) -> DataVersion:
        if watermarks:
            return super().data_version(tables, op, watermarks)
        h = hashlib.sha256()
        for name in sorted(self.files):
            _reader, target = self.files[name]
            base = Path(target.split(os.sep + "**", 1)[0]) if "**" in target else Path(target)
            paths = sorted(base.rglob("*.parquet")) if base.is_dir() else [base]
            for p in paths:
                st = p.stat()
                h.update(f"{name}|{p.name}|{st.st_size}|{st.st_mtime_ns}".encode())
        return DataVersion("file_stat", "files:" + h.hexdigest()[:32], {})
