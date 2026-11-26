"""DuckDB connector (IF-SYS-014).

The database is opened ``read_only`` with external access disabled (no file reads outside
the database, no httpfs), extension auto-install/auto-load off (no runtime downloads) and the
configuration locked so a statement cannot re-enable any of it. Deadlines and cancellation
use ``interrupt()`` on a per-operation cursor.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import duckdb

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

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")
_SYSTEM_SCHEMAS = frozenset({"information_schema", "pg_catalog"})


def _map_error(exc: Exception, why: str | None) -> ExecutionError:
    raw = str(exc)
    if isinstance(exc, duckdb.InterruptException) or "interrupt" in raw.lower():
        if why == "cancel":
            return ExecutionError("query cancelled", code="IF-EXEC-CANCELLED", internal=raw)
        return ExecutionError("query exceeded its deadline", code="IF-EXEC-TIMEOUT", internal=raw)
    if isinstance(exc, duckdb.CatalogException | duckdb.BinderException):
        return ExecutionError(
            "query references an unknown table or column", code="IF-EXEC-SCHEMA", internal=raw
        )
    if isinstance(exc, duckdb.PermissionException):
        return ExecutionError("operation not permitted", code="IF-EXEC-PERMISSION", internal=raw)
    if isinstance(exc, duckdb.ParserException):
        return ExecutionError("SQL syntax error", code="IF-EXEC-SYNTAX", internal=raw)
    if "read-only" in raw.lower() or "read only" in raw.lower():
        return ExecutionError("source is read-only", code="IF-EXEC-READONLY", internal=raw)
    if isinstance(exc, duckdb.IOException) and "lock" in raw.lower():
        err = ExecutionError("source is busy or locked", code="IF-EXEC-BUSY", internal=raw)
        err.retryable = True
        return err
    return ExecutionError("query failed at the source", code="IF-EXEC-FAILED", internal=raw)


class DuckDBConnector:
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
        if not self.path.is_file():
            raise ConnectorError(
                f"DuckDB database not found for source {source_id!r}", code="IF-CONN-NOT-FOUND"
            )
        config: dict[str, Any] = {
            "enable_external_access": False,
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "max_memory": f"{max_memory_mb}MB",
            "lock_configuration": True,
        }
        if threads is not None:
            config["threads"] = threads
        try:
            self._con = duckdb.connect(str(self.path), read_only=True, config=config)
        except duckdb.Error as exc:
            raise ConnectorError(
                "cannot open DuckDB source", code="IF-CONN-OPEN", internal=str(exc)
            ) from None
        self._lock = threading.Lock()
        self._closed = False

    def _cursor(self) -> duckdb.DuckDBPyConnection:
        with self._lock:
            if self._closed:
                raise ConnectorError(f"connector {self.id!r} is closed", code="IF-CONN-CLOSED")
            return self._con.cursor()

    def _run(
        self, cur: duckdb.DuckDBPyConnection, sql: str, params: Any, op: OperationScope | None
    ) -> list[str | None]:
        """Execute with deadline/cancel wired to ``interrupt``. Returns the interrupt reason."""
        why: list[str | None] = [None]
        timer: threading.Timer | None = None
        remove = None
        if op is not None:
            assert op.deadline is not None

            def on_deadline() -> None:
                why[0] = "deadline"
                cur.interrupt()

            def on_cancel() -> None:
                why[0] = "cancel"
                cur.interrupt()

            timer = threading.Timer(max(op.deadline.remaining(), 0.0), on_deadline)
            timer.daemon = True
            timer.start()
            remove = op.cancel.add_callback(on_cancel)
        try:
            cur.execute(sql, params)
        except duckdb.Error as exc:
            raise _map_error(exc, why[0]) from None
        finally:
            if timer is not None:
                timer.cancel()
            if remove is not None:
                remove()
        return why

    # -- protocol ---------------------------------------------------------------------

    def capabilities(self) -> Capabilities:
        return Capabilities(
            dialect="duckdb",
            param_style="named_dollar",
            supports_cancel=True,
            supports_read_only_session=True,
            supports_watermark=True,
            max_identifier_length=255,
            driver="duckdb",
            driver_version=duckdb.__version__,
        )

    def check_privileges(self) -> PrivilegeReport:
        writable = os.access(self.path, os.W_OK)
        findings = [
            PrivilegeFinding(
                "warning",
                "the database file is writable by this OS user",
                "InsightFlow opens it read_only with external access disabled; for least "
                "privilege make the file read-only for this user or use a read-only copy.",
            )
            if writable
            else PrivilegeFinding("info", "database file is read-only for this user", "")
        ]
        cur = self._cursor()
        try:
            cur.execute(
                "SELECT current_setting('access_mode'), current_setting('enable_external_access')"
            )
            row = cur.fetchone()
        finally:
            cur.close()
        read_only = bool(row and str(row[0]).lower() == "read_only")
        if row and row[1] not in (False, "false"):
            findings.append(PrivilegeFinding("warning", "external access is enabled", ""))
        return PrivilegeReport(self.id, read_only, writable, tuple(findings))

    def introspect(self, scope: IntrospectScope, op: OperationScope) -> CatalogSnapshot:
        cur = self._cursor()
        truncated = False
        try:
            self._run(
                cur,
                "SELECT schema_name, table_name, 'table', estimated_size FROM duckdb_tables() "
                "WHERE NOT internal UNION ALL SELECT schema_name, view_name, 'view', NULL "
                "FROM duckdb_views() WHERE NOT internal ORDER BY 1, 2",
                None,
                op,
            )
            objects = [
                r
                for r in cur.fetchall()
                if r[0] not in _SYSTEM_SCHEMAS and (scope.schemas is None or r[0] in scope.schemas)
            ]
            if len(objects) > scope.max_tables:
                objects, truncated = objects[: scope.max_tables], True
            self._run(
                cur,
                "SELECT schema_name, table_name, column_name, column_index, data_type, "
                "is_nullable FROM duckdb_columns() ORDER BY 1, 2, 4",
                None,
                op,
            )
            columns: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
            for r in cur.fetchall():
                columns.setdefault((r[0], r[1]), []).append(r)
            self._run(
                cur,
                "SELECT schema_name, table_name, constraint_type, "
                "constraint_column_names, referenced_table, referenced_column_names "
                "FROM duckdb_constraints() WHERE constraint_type IN "
                "('PRIMARY KEY','UNIQUE','FOREIGN KEY')",
                None,
                op,
            )
            constraints: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
            for r in cur.fetchall():
                constraints.setdefault((r[0], r[1]), []).append(r)
        finally:
            cur.close()
        single_schema = len({o[0] for o in objects}) <= 1
        tables: list[TableInfo] = []
        for schema, name, kind, est in objects:
            op.check()
            cons = constraints.get((schema, name), [])
            pk = next((tuple(c[3]) for c in cons if c[2] == "PRIMARY KEY"), ())
            uniques = tuple(sorted(tuple(c[3]) for c in cons if c[2] == "UNIQUE"))
            fks = tuple(
                ForeignKey(tuple(c[3]), str(c[4]), tuple(c[5]))
                for c in cons
                if c[2] == "FOREIGN KEY"
            )
            cols = columns.get((schema, name), [])
            if len(cols) > scope.max_columns_per_table:
                cols, truncated = cols[: scope.max_columns_per_table], True
            tables.append(
                TableInfo(
                    schema=None if single_schema and schema == "main" else schema,
                    name=name,
                    kind=kind,
                    columns=tuple(
                        ColumnInfo(
                            name=c[2],
                            ordinal=int(c[3]) - 1,
                            data_type=str(c[4]),
                            logical_type=logical_type_of(str(c[4])),
                            nullable=bool(c[5]),
                            primary_key=c[2] in pk,
                        )
                        for c in cols
                    ),
                    primary_key=pk,
                    unique_sets=uniques,
                    foreign_keys=fks,
                    row_count_estimate=int(est) if est is not None else None,
                )
            )
        return CatalogSnapshot(self.id, "duckdb", tuple(tables), truncated=truncated)

    def execute(self, query: CompiledQuery, op: OperationScope) -> ResultSet:
        query.verify_seal()
        if query.dialect != "duckdb":
            raise ExecutionError(
                f"query compiled for {query.dialect}, not duckdb", code="IF-EXEC-DIALECT"
            )
        op.check()
        started = time.monotonic()
        cur = self._cursor()
        try:
            why = self._run(cur, query.sql, dict(query.params), op)
            desc = cur.description or []
            names = [d[0] for d in desc]
            types = [str(d[1]) for d in desc]

            def fetchmany(n: int) -> list[tuple[Any, ...]]:
                try:
                    return cur.fetchmany(n)
                except duckdb.Error as exc:
                    raise _map_error(exc, why[0]) from None

            return collect(
                fetchmany=fetchmany,
                names=names,
                source_types=types,
                query=query,
                op=op,
                source_id=self.id,
                started=started,
            )
        finally:
            cur.close()

    def data_version(
        self, tables: Sequence[str], op: OperationScope, watermarks: dict[str, str] | None = None
    ) -> DataVersion:
        watermarks = watermarks or {}
        per_table: dict[str, str] = {}
        cur = self._cursor()
        try:
            for t in tables:
                col = watermarks.get(t)
                if col is None:
                    continue
                parts = t.split(".")
                if not all(_IDENT_RE.match(x) for x in [*parts, col]) or len(parts) > 2:
                    raise ConnectorError(
                        f"invalid watermark identifier for {t!r}", code="IF-CONN-WATERMARK"
                    )
                qualified = ".".join(f'"{x}"' for x in parts)
                self._run(cur, f'SELECT max("{col}") FROM {qualified}', None, op)  # noqa: S608
                row = cur.fetchone()
                per_table[t] = str(row[0] if row else None)
        finally:
            cur.close()
        if per_table and len(per_table) == len(tables):
            return DataVersion(
                "watermark", "|".join(f"{k}={per_table[k]}" for k in sorted(per_table)), per_table
            )
        st = self.path.stat()
        return DataVersion("file_stat", f"db:{st.st_mtime_ns}:{st.st_size}", per_table)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._con.close()
