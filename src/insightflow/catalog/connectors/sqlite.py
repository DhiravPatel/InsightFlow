"""SQLite connector (IF-SYS-013).

Read-only three ways: ``file:...?mode=ro`` URI, ``PRAGMA query_only=ON``, and an authorizer
callback that permits only reads and allow-listed functions (no ATTACH, no writes, no
PRAGMA, no recursive CTEs, no unknown functions). Each operation uses its own connection,
so the connector is safe to share between threads.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from insightflow.catalog.connectors._common import collect
from insightflow.catalog.connectors.base import (
    Capabilities,
    CatalogSnapshot,
    ColumnInfo,
    CompiledQuery,
    DataVersion,
    ForeignKey,
    IntrospectScope,
    PrivilegeFinding,
    PrivilegeReport,
    ResultSet,
    TableInfo,
    logical_type_of,
)
from insightflow.context.runtime import OperationScope
from insightflow.errors import ConnectorError, ExecutionError

#: Functions the compiler may emit for SQLite. Mirrors the gateway allow-list.
QUERY_FUNCTIONS = frozenset(
    {
        "count",
        "row_number",  # percentile ranking (M26); the gateway admits only that window shape
        "sum",
        "total",
        "avg",
        "min",
        "max",
        "coalesce",
        "ifnull",
        "nullif",
        "abs",
        "round",
        "date",
        "datetime",
        "strftime",
        "julianday",
        "printf",
        "format",
        "lower",
        "upper",
        "length",
        "substr",
        "trim",
        "iif",
        "like",
        "median",
    }
)
_INTROSPECT_PRAGMAS = frozenset(
    {"table_info", "table_xinfo", "foreign_key_list", "index_list", "index_info", "data_version"}
)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")
_PROGRESS_STEPS = 2_000

Mode = Literal["query", "introspect"]


def _authorizer(mode: Mode) -> Callable[[int, str | None, str | None, str | None, str | None], int]:
    ok, deny = sqlite3.SQLITE_OK, sqlite3.SQLITE_DENY

    def auth(action: int, a1: str | None, a2: str | None, db: str | None, src: str | None) -> int:
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ):
            return ok
        if action == sqlite3.SQLITE_FUNCTION:
            return ok if (a2 or "").lower() in QUERY_FUNCTIONS else deny
        if action == sqlite3.SQLITE_PRAGMA and mode == "introspect":
            name = (a1 or "").lower()
            if name == "query_only":  # reading is fine; setting it (a2 = value) is not
                return ok if a2 is None else deny
            return ok if name in _INTROSPECT_PRAGMAS else deny
        return deny

    return auth


def _map_error(exc: sqlite3.Error, why_interrupted: str | None) -> ExecutionError:
    msg = str(exc).lower()
    if "interrupted" in msg:
        if why_interrupted == "cancel":
            return ExecutionError("query cancelled", code="IF-EXEC-CANCELLED", internal=str(exc))
        return ExecutionError(
            "query exceeded its deadline", code="IF-EXEC-TIMEOUT", internal=str(exc)
        )
    if "no such table" in msg or "no such column" in msg:
        return ExecutionError(
            "query references an unknown table or column", code="IF-EXEC-SCHEMA", internal=str(exc)
        )
    if "not authorized" in msg or "prohibited" in msg:
        return ExecutionError(
            "statement not permitted on a read-only session",
            code="IF-EXEC-PERMISSION",
            internal=str(exc),
        )
    if "readonly" in msg or "read-only" in msg:
        return ExecutionError("source is read-only", code="IF-EXEC-READONLY", internal=str(exc))
    if "syntax error" in msg:
        return ExecutionError("SQL syntax error", code="IF-EXEC-SYNTAX", internal=str(exc))
    if "locked" in msg or "busy" in msg:
        err = ExecutionError("source is busy", code="IF-EXEC-BUSY", internal=str(exc))
        err.retryable = True
        return err
    return ExecutionError("query failed at the source", code="IF-EXEC-FAILED", internal=str(exc))


class SQLiteConnector:
    def __init__(self, source_id: str, path: str | Path, *, busy_timeout_s: float = 5.0) -> None:
        self.id = source_id
        self.path = Path(path)
        self._busy_timeout_s = busy_timeout_s
        self._closed = False
        if not self.path.is_file():
            raise ConnectorError(
                f"SQLite database not found for source {source_id!r}", code="IF-CONN-NOT-FOUND"
            )

    # -- connection -------------------------------------------------------------------

    @contextmanager
    def _connect(
        self, mode: Mode, op: OperationScope | None
    ) -> Iterator[tuple[sqlite3.Connection, list[str | None]]]:
        if self._closed:
            raise ConnectorError(f"connector {self.id!r} is closed", code="IF-CONN-CLOSED")
        uri = f"file:{quote(str(self.path.resolve()))}?mode=ro"
        try:
            con = sqlite3.connect(
                uri,
                uri=True,
                timeout=self._busy_timeout_s,
                isolation_level=None,
                check_same_thread=False,
            )
        except sqlite3.Error as exc:
            raise ConnectorError(
                "cannot open SQLite source", code="IF-CONN-OPEN", internal=str(exc)
            ) from None
        why: list[str | None] = [None]
        try:
            con.execute("PRAGMA query_only = ON")
            con.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            con.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 1_000_000)
            con.set_authorizer(_authorizer(mode))
            if op is not None:

                def progress() -> int:
                    if op.cancel.cancelled:
                        why[0] = "cancel"
                        return 1
                    assert op.deadline is not None
                    if op.deadline.expired:
                        why[0] = "deadline"
                        return 1
                    return 0

                def on_cancel() -> None:
                    # Record the reason before interrupting: the interrupt can land before
                    # the progress handler runs, and an unexplained interrupt maps to a
                    # timeout (seen under CPU load in the full suite).
                    why[0] = "cancel"
                    con.interrupt()

                con.set_progress_handler(progress, _PROGRESS_STEPS)
                remove = op.cancel.add_callback(on_cancel)
            else:

                def remove() -> None:
                    return None

            try:
                yield con, why
            finally:
                remove()
        finally:
            con.close()

    # -- protocol ---------------------------------------------------------------------

    def capabilities(self) -> Capabilities:
        return Capabilities(
            dialect="sqlite",
            param_style="named_colon",
            supports_cancel=True,
            supports_read_only_session=True,
            supports_watermark=True,
            max_identifier_length=128,
            driver="sqlite3",
            driver_version=sqlite3.sqlite_version,
        )

    def check_privileges(self) -> PrivilegeReport:
        findings: list[PrivilegeFinding] = []
        file_writable = os.access(self.path, os.W_OK)
        dir_writable = os.access(self.path.parent, os.W_OK)
        if file_writable:
            findings.append(
                PrivilegeFinding(
                    "warning",
                    "the database file is writable by this OS user",
                    "InsightFlow opens it read-only (mode=ro, query_only, authorizer); for least "
                    "privilege make the file read-only for this user (chmod a-w) or point the "
                    "connector at a read-only copy.",
                )
            )
        else:
            findings.append(
                PrivilegeFinding("info", "database file is read-only for this user", "")
            )
        if dir_writable and not file_writable:
            findings.append(
                PrivilegeFinding(
                    "info",
                    "the containing directory is writable (WAL/SHM files may be created)",
                    "",
                )
            )
        with self._connect("introspect", None) as (con, _):
            query_only = con.execute("PRAGMA query_only").fetchone()[0] == 1
        return PrivilegeReport(self.id, query_only, file_writable, tuple(findings))

    def introspect(self, scope: IntrospectScope, op: OperationScope) -> CatalogSnapshot:
        tables: list[TableInfo] = []
        truncated = False
        try:
            with self._connect("introspect", op) as (con, why):
                try:
                    objects = con.execute(
                        "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') "
                        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                    ).fetchall()
                except sqlite3.Error as exc:
                    raise _map_error(exc, why[0]) from None
                if len(objects) > scope.max_tables:
                    objects, truncated = objects[: scope.max_tables], True
                for name, kind in objects:
                    op.check()
                    if not _IDENT_RE.match(name):
                        truncated = True  # skip names we cannot quote safely
                        continue
                    cols = con.execute(f'PRAGMA table_info("{name}")').fetchall()
                    if len(cols) > scope.max_columns_per_table:
                        cols, truncated = cols[: scope.max_columns_per_table], True
                    pk = tuple(c[1] for c in sorted((c for c in cols if c[5]), key=lambda c: c[5]))
                    fks: dict[int, tuple[str, list[str], list[str]]] = {}
                    if kind == "table":
                        for row in con.execute(f'PRAGMA foreign_key_list("{name}")').fetchall():
                            fid, _seq, ref_table, frm, to = row[0], row[1], row[2], row[3], row[4]
                            entry = fks.setdefault(fid, (ref_table, [], []))
                            entry[1].append(frm)
                            entry[2].append(to or "")
                    uniques = self._unique_sets(con, name) if kind == "table" else ()
                    columns = tuple(
                        ColumnInfo(
                            name=c[1],
                            ordinal=c[0],
                            data_type=c[2] or "",
                            logical_type=logical_type_of(c[2]),
                            nullable=not c[3] and not c[5],
                            primary_key=bool(c[5]),
                        )
                        for c in cols
                    )
                    tables.append(
                        TableInfo(
                            schema=None,
                            name=name,
                            kind="view" if kind == "view" else "table",
                            columns=columns,
                            primary_key=pk,
                            unique_sets=uniques,
                            foreign_keys=tuple(
                                ForeignKey(tuple(f), ref, tuple(t or "" for t in to_cols))
                                for ref, f, to_cols in fks.values()
                            ),
                        )
                    )
        except sqlite3.Error as exc:
            raise _map_error(exc, None) from None
        return CatalogSnapshot(self.id, "sqlite", tuple(tables), truncated=truncated)

    @staticmethod
    def _unique_sets(con: sqlite3.Connection, table: str) -> tuple[tuple[str, ...], ...]:
        sets: list[tuple[str, ...]] = []
        for idx in con.execute(f'PRAGMA index_list("{table}")').fetchall():
            idx_name, unique = idx[1], idx[2]
            if unique and _IDENT_RE.match(idx_name):
                cols = con.execute(f'PRAGMA index_info("{idx_name}")').fetchall()
                sets.append(tuple(c[2] for c in sorted(cols)))
        return tuple(sorted(sets))

    def execute(self, query: CompiledQuery, op: OperationScope) -> ResultSet:
        query.verify_seal()
        if query.dialect != "sqlite":
            raise ExecutionError(
                f"query compiled for {query.dialect}, not sqlite", code="IF-EXEC-DIALECT"
            )
        op.check()
        params = {k: _adapt(v) for k, v in query.params.items()}
        started = time.monotonic()
        with self._connect("query", op) as (con, why):
            try:
                cur = con.execute(query.sql, params)
                names = [d[0] for d in cur.description or ()]
                return collect(
                    fetchmany=cur.fetchmany,
                    names=names,
                    source_types=[None] * len(names),
                    query=query,
                    op=op,
                    source_id=self.id,
                    started=started,
                )
            except sqlite3.Error as exc:
                raise _map_error(exc, why[0]) from None

    def data_version(
        self, tables: Sequence[str], op: OperationScope, watermarks: dict[str, str] | None = None
    ) -> DataVersion:
        watermarks = watermarks or {}
        per_table: dict[str, str] = {}
        with self._connect("introspect", op) as (con, why):
            for t in tables:
                col = watermarks.get(t)
                if col is None:
                    continue
                if not (_IDENT_RE.match(t) and _IDENT_RE.match(col)):
                    raise ConnectorError(
                        f"invalid watermark identifier for {t!r}", code="IF-CONN-WATERMARK"
                    )
                try:
                    # Identifiers are validated against _IDENT_RE above and double-quoted.
                    sql = f'SELECT max("{col}") FROM "{t}"'  # noqa: S608
                    v = con.execute(sql).fetchone()[0]
                except sqlite3.Error as exc:
                    raise _map_error(exc, why[0]) from None
                per_table[t] = str(v)
        if per_table and len(per_table) == len(tables):
            return DataVersion(
                "watermark", "|".join(f"{k}={per_table[k]}" for k in sorted(per_table)), per_table
            )
        stamps = []
        for suffix in ("", "-wal"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                st = p.stat()
                stamps.append(f"{suffix or 'db'}:{st.st_mtime_ns}:{st.st_size}")
        return DataVersion("file_stat", ";".join(stamps), per_table)

    def close(self) -> None:
        self._closed = True


def _adapt(v: object) -> object:
    """Python 3.12 deprecates sqlite3's default date adapters; bind ISO text explicitly."""
    from datetime import date, datetime
    from decimal import Decimal

    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v) if v != v.to_integral_value() else int(v)
    return v
