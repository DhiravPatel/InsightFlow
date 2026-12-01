"""Folder of CSV / Parquet files as a read-only source (IF-SYS-019, ADR-057).

``dsn`` is a directory. Each ``<name>.csv``, ``<name>.csv.gz``, ``<name>.parquet`` and each
sub-directory of Parquet files (a partitioned dataset) becomes a view ``<name>`` over the files,
queried in place by an in-memory DuckDB (ZC-06: nothing is copied or imported).

Sealing:

* ``allowed_directories`` is the source directory plus a private, per-connector temp
  directory for spills; ``enable_external_access`` is turned off *before* any view is bound,
  then the configuration is locked. Reads elsewhere on disk, ``http(s)://`` and extension
  installs are refused by DuckDB itself, including while CSV headers are sniffed;
* extension auto-install and auto-load are off (no runtime downloads);
* ``allowed_directories`` also permits writes, so the connector itself executes only a single
  ``SELECT`` statement per query (no ``COPY``, ``ATTACH``, ``EXPORT`` or DDL), on top of the
  safety gateway's sealed-``SELECT`` rule.

What is served, and what is skipped (each skip is reported by ``check_privileges`` and so by
``insightflow connect``, never silently):

* symbolic links (the target could be outside the folder);
* names containing glob characters (``* ? [ ] { }``), which DuckDB would expand;
* files under ``_*`` or ``.*`` path components inside a dataset (Spark ``_temporary``, Delta
  ``_delta_log``, writers' hidden temp files): they are not data;
* two files that map to the same view name (``orders.csv`` and ``orders.parquet``): neither
  is served, because either choice could be the stale one;
* a partitioned dataset whose folder path above the dataset already holds ``key=value``
  segments: hive parsing would add them as columns, overwriting real ones. Single files are
  read with hive parsing off.

CSV column types come from a full scan of the file (not a sample), so a decimal after the
first rows is not rounded into an integer column. Views are rebuilt when their files change
(size, modification time, the set of files), so new partitions and retyped CSVs are seen.

The data version hashes the relative path, size and modification time of every file behind
the queried views; a file that disappears changes the version instead of failing the ask.
Watermark columns are not needed and are ignored: file statistics are exact.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from insightflow.catalog.connectors.base import (
    CatalogSnapshot,
    CompiledQuery,
    DataVersion,
    IntrospectScope,
    PrivilegeFinding,
    PrivilegeReport,
    ResultSet,
)
from insightflow.catalog.connectors.duckdb import DuckDBConnector
from insightflow.context.runtime import OperationScope
from insightflow.errors import ConnectorError, ExecutionError

log = logging.getLogger(__name__)

_NAME = re.compile(r"[^a-z0-9_]+")
_GLOB = re.compile(r"[*?\[\]{}]")
_HIVE = re.compile(r"^[^=]+=[^=]*$")
MAX_TABLES = 500


def _view_name(stem: str) -> str:
    name = _NAME.sub("_", stem.lower()).strip("_")
    if not name:  # no ASCII letters or digits (e.g. a Devanagari name): stable and unique
        return "t_" + hashlib.sha256(stem.encode()).hexdigest()[:8]
    return name if not name[0].isdigit() else f"t_{name}"


@dataclass(frozen=True, slots=True)
class FileView:
    reader: str  # read_csv | read_parquet
    files: tuple[Path, ...]  # explicit list (a dataset's data files, sorted)
    base: Path  # the file itself, or the dataset directory
    hive: bool
    hive_types: tuple[tuple[str, str], ...] = ()  # partition key -> DuckDB type


@dataclass(frozen=True, slots=True)
class Discovery:
    views: dict[str, FileView]
    skipped: dict[str, str]  # path relative to the root -> reason


def _rel(root: Path, p: Path) -> str:
    try:
        return str(p.relative_to(root))
    except ValueError:
        return str(p)


def _dataset_files(d: Path) -> tuple[list[Path], list[tuple[Path, str]]]:
    files: list[Path] = []
    skipped: list[tuple[Path, str]] = []
    for cur, dirs, names in os.walk(d, followlinks=False):
        here = Path(cur)
        for sub in list(dirs):
            if sub.startswith(("_", ".")):
                dirs.remove(sub)
            elif (here / sub).is_symlink():
                dirs.remove(sub)
                skipped.append((here / sub, "symbolic link"))
        for n in names:
            p = here / n
            if not n.lower().endswith(".parquet") or n.startswith(("_", ".")):
                continue
            if p.is_symlink():
                skipped.append((p, "symbolic link"))
            elif _GLOB.search(_rel(d, p)):
                skipped.append((p, "name contains glob characters"))
            else:
                files.append(p)
    return sorted(files), skipped


def discover_files(root: Path) -> Discovery:
    """The views a folder serves, and every file it does not serve with the reason."""
    if _GLOB.search(str(root)):
        raise ConnectorError(
            "the source folder path contains glob characters (* ? [ ] { })", code="IF-CONN-OPEN"
        )
    hive_above = any(_HIVE.match(part) for part in root.parts)
    candidates: dict[str, list[tuple[Path, FileView]]] = {}
    skipped: dict[str, str] = {}
    for p in sorted(root.iterdir()):
        if p.name.startswith("."):
            continue
        low = p.name.lower()
        if p.is_symlink():
            if low.endswith((".csv", ".csv.gz", ".parquet")) or p.is_dir():
                skipped[p.name] = "symbolic link"
            continue
        view: FileView | None = None
        stem = ""
        if p.is_file() and low.endswith((".csv", ".csv.gz")):
            stem = p.name[: -len(".csv.gz")] if low.endswith(".csv.gz") else p.stem
            view = FileView("read_csv", (p,), p, False)
        elif p.is_file() and low.endswith(".parquet"):
            stem = p.stem
            view = FileView("read_parquet", (p,), p, False)
        elif p.is_dir() and not p.name.startswith("_"):
            files, bad = _dataset_files(p)
            for b, why in bad:
                skipped[_rel(root, b)] = why
            if not files:
                continue
            partitioned = any(
                _HIVE.match(part) for f in files for part in f.relative_to(p).parts[:-1]
            )
            if partitioned and (hive_above or _HIVE.match(p.name)):
                skipped[p.name] = (
                    "the folder path above this dataset contains key=value segments, which "
                    "hive partition parsing would add as columns"
                )
                continue
            stem = p.name
            types = _hive_types(p, files) if partitioned else ()
            view = FileView("read_parquet", tuple(files), p, partitioned, types)
        if view is None:
            continue
        if _GLOB.search(p.name):
            skipped[p.name] = "name contains glob characters"
            continue
        candidates.setdefault(_view_name(stem), []).append((p, view))
    views: dict[str, FileView] = {}
    for name, items in candidates.items():
        if len(items) > 1:
            others = ", ".join(sorted(i[0].name for i in items))
            for p, _v in items:
                skipped[p.name] = f"view name {name!r} is ambiguous ({others}); none is served"
            continue
        views[name] = items[0][1]
    if len(views) > MAX_TABLES:
        raise ConnectorError(
            f"more than {MAX_TABLES} files in the source folder", code="IF-CONN-OPEN"
        )
    return Discovery(views, skipped)


_NULL_PARTITIONS = {"", "null", "__hive_default_partition__"}


def _infer(values: set[str]) -> str:
    """The narrowest type every partition value parses as (DuckDB's own hive autocast leaves
    timestamps as VARCHAR, which then cannot be compared with a time window)."""
    from datetime import date, datetime

    vals = {v for v in values if v.lower() not in _NULL_PARTITIONS}
    if not vals:
        return "VARCHAR"
    padded = any(re.fullmatch(r"-?0\d+", v) for v in vals)  # codes like "007" stay text
    for typ, parse in (
        ("BIGINT", int),
        ("DOUBLE", float),
        ("DATE", date.fromisoformat),
        ("TIMESTAMP", datetime.fromisoformat),
    ):
        if padded and typ in ("BIGINT", "DOUBLE"):
            continue
        try:
            for v in vals:
                parse(v)
        except ValueError:
            continue
        return typ
    return "VARCHAR"


def _hive_types(base: Path, files: Sequence[Path]) -> tuple[tuple[str, str], ...]:
    from urllib.parse import unquote

    seen: dict[str, set[str]] = {}
    for f in files:
        for part in f.relative_to(base).parts[:-1]:
            if _HIVE.match(part):
                k, v = part.split("=", 1)
                seen.setdefault(k, set()).add(unquote(v))
    return tuple((k, _infer(v)) for k, v in sorted(seen.items()))


def _quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _fingerprint(root: Path, v: FileView) -> str:
    h = hashlib.sha256()
    for p in v.files:
        try:
            st = p.stat()
            h.update(f"{_rel(root, p)}|{st.st_size}|{st.st_mtime_ns}\n".encode())
        except OSError:
            h.update(f"{_rel(root, p)}|missing\n".encode())
    return h.hexdigest()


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
        self.root = self.path.resolve()
        found = discover_files(self.root)
        if not found.views:
            raise ConnectorError(
                f"no CSV or Parquet files in the folder of source {source_id!r}",
                code="IF-CONN-NOT-FOUND",
            )
        self._tmp = tempfile.mkdtemp(prefix="insightflow-files-")
        config: dict[str, Any] = {
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "max_memory": f"{max_memory_mb}MB",
            "temp_directory": self._tmp,
        }
        if threads is not None:
            config["threads"] = threads
        self._lock = threading.Lock()
        self._closed = False
        self.files: dict[str, FileView] = {}
        self.skipped: dict[str, str] = {}
        self._fp: dict[str, str] = {}
        try:
            con = duckdb.connect(":memory:", config=config)
            con.execute(f"SET allowed_directories = [{_quote(str(self.root))}]")
            con.execute("SET enable_external_access = false")  # before anything is bound
            con.execute("SET lock_configuration = true")
            self._con = con
            self._apply(found)
            if not self.files:
                raise ConnectorError(
                    f"no readable CSV or Parquet files in the folder of source {source_id!r}",
                    code="IF-CONN-NOT-FOUND",
                )
        except ConnectorError:
            shutil.rmtree(self._tmp, ignore_errors=True)
            raise
        except duckdb.Error as exc:
            shutil.rmtree(self._tmp, ignore_errors=True)
            raise ConnectorError(
                "cannot open the file folder source", code="IF-CONN-OPEN", internal=str(exc)
            ) from None

    # -- views ---------------------------------------------------------------------------

    def _view_sql(self, name: str, v: FileView) -> str:
        files = "[" + ", ".join(_quote(str(p)) for p in v.files) + "]"
        if v.reader == "read_csv":
            cols = self._con.execute(
                f"DESCRIBE SELECT * FROM read_csv({files}, header = true, sample_size = -1, "  # noqa: S608
                "hive_partitioning = false)"
            ).fetchall()
            types = ", ".join(f"{_quote(str(c[0]))}: {_quote(str(c[1]))}" for c in cols)
            opts = f", header = true, hive_partitioning = false, types = {{{types}}}"
        elif v.hive:
            types = ", ".join(f"{_quote(k)}: {_quote(t)}" for k, t in v.hive_types)
            opts = ", hive_partitioning = true" + (f", hive_types = {{{types}}}" if types else "")
        else:
            opts = ", hive_partitioning = false"
        # name is [a-z0-9_] by construction, the reader is one of two literals and every path
        # is quoted and free of glob characters: nothing here comes from a question or model.
        return f'CREATE OR REPLACE VIEW "{name}" AS SELECT * FROM {v.reader}({files}{opts})'  # noqa: S608

    def _apply(self, found: Discovery) -> None:
        """Create, rebuild or drop views so they match ``found``. Caller holds no cursor."""
        for name in [n for n in self.files if n not in found.views]:
            self._con.execute(f'DROP VIEW IF EXISTS "{name}"')
            self._fp.pop(name, None)
        skipped = dict(found.skipped)
        served: dict[str, FileView] = {}
        for name, v in found.views.items():
            fp = _fingerprint(self.root, v)
            if self._fp.get(name) == fp and self.files.get(name) == v:
                served[name] = v
                continue
            try:
                self._con.execute(self._view_sql(name, v))
            except duckdb.Error as exc:
                skipped[_rel(self.root, v.base)] = f"cannot be read: {str(exc).splitlines()[0]}"
                self._con.execute(f'DROP VIEW IF EXISTS "{name}"')
                self._fp.pop(name, None)
                continue
            self._fp[name] = fp
            served[name] = v
        for rel, why in skipped.items():
            if self.skipped.get(rel) != why:
                log.warning("files source %s: %s skipped: %s", self.id, rel, why)
        self.files, self.skipped = served, skipped

    def _sync(self) -> None:
        """Re-scan the folder; rebuild views whose files changed (new partitions, a CSV
        rewritten with new types) and drop views whose files are gone."""
        with self._lock:
            if self._closed:
                raise ConnectorError(f"connector {self.id!r} is closed", code="IF-CONN-CLOSED")
            try:
                found = discover_files(self.root)
            except (OSError, ConnectorError):
                return  # keep serving the last good views; data_version marks the change
            try:
                self._apply(found)
            except duckdb.Error as exc:
                log.warning("files source %s: refresh failed: %s", self.id, exc)

    # -- protocol ------------------------------------------------------------------------

    def introspect(self, scope: IntrospectScope, op: OperationScope) -> CatalogSnapshot:
        self._sync()
        return super().introspect(scope, op)

    def execute(self, query: CompiledQuery, op: OperationScope) -> ResultSet:
        query.verify_seal()
        try:
            stmts = duckdb.extract_statements(query.sql)
        except duckdb.Error:
            stmts = []
        if len(stmts) != 1 or stmts[0].type != duckdb.StatementType.SELECT:
            raise ExecutionError(
                "the files source runs a single SELECT statement only", code="IF-EXEC-READ-ONLY"
            )
        self._sync()
        return super().execute(query, op)

    def check_privileges(self) -> PrivilegeReport:
        writable = os.access(self.path, os.W_OK)
        findings = [
            PrivilegeFinding(
                "warning" if writable else "info",
                "the source folder is writable by this OS user"
                if writable
                else "the source folder is read-only for this user",
                "The connector executes only single SELECT statements and the engine reads "
                "only this folder; for least privilege make the folder read-only for this user."
                if writable
                else "",
            )
        ]
        for rel, why in sorted(self.skipped.items()):
            findings.append(PrivilegeFinding("warning", f"not served: {rel}: {why}", ""))
        cur = self._cursor()
        try:
            cur.execute("SELECT current_setting('enable_external_access')")
            row = cur.fetchone()
        finally:
            cur.close()
        sealed = bool(row) and row[0] in (False, "false")  # type: ignore[index]
        if not sealed:
            findings.append(PrivilegeFinding("warning", "external access is enabled", ""))
        # Read-only at the session level means: statements other than one SELECT are refused
        # by execute() (tested by writing inside the folder), and the engine is sealed.
        return PrivilegeReport(self.id, sealed, writable, tuple(findings))

    def data_version(
        self, tables: Sequence[str], op: OperationScope, watermarks: dict[str, str] | None = None
    ) -> DataVersion:
        self._sync()
        names = sorted({t.split(".")[-1].strip('"') for t in tables}) or sorted(self.files)
        h = hashlib.sha256()
        for name in names:
            v = self.files.get(name)
            h.update(f"{name}={_fingerprint(self.root, v) if v else 'absent'}\n".encode())
        return DataVersion("file_stat", "files:" + h.hexdigest()[:32], {})

    def close(self) -> None:
        super().close()
        shutil.rmtree(self._tmp, ignore_errors=True)
