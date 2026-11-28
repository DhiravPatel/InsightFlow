"""PostgreSQL connector (IF-SYS-011) on pg8000 (BSD-3-Clause, pure Python; ADR-008, ADR-052).

DSN: ``postgresql://user:password@host:5432/database?schema=public&sslmode=disable``. Use
``env:VAR`` in config so the password is never written to a file. ``sslmode`` is ``disable``,
``require`` (encrypt, no certificate check) or ``verify-full`` (encrypt and verify against the
system trust store).

* **Read-only, twice over.** The session is ``default_transaction_read_only = on``, and
  every statement runs inside ``BEGIN READ ONLY`` … ``ROLLBACK``. A credential that *can*
  write still cannot write through InsightFlow, and the privilege report says so
  (IF-SYS-114-V02).
* **Deadlines.** ``SET LOCAL statement_timeout`` per statement, from the operation's
  remaining time.
* **Cancellation.** A second, short-lived connection calls ``pg_cancel_backend`` on this
  session's backend pid.
* **Statements.** Only sealed ``CompiledQuery`` objects run. Placeholders are rewritten to
  pg8000's ``:name`` style through unique sentinels, so no literal in the SQL is touched.
* **Errors.** SQLSTATE classes map to stable codes; raw server messages stay in ``internal``.
"""

from __future__ import annotations

import contextlib
import re
import ssl
import threading
import time
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlglot import exp, parse_one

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

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")


@dataclass(frozen=True)
class PgDsn:
    user: str
    password: str | None
    host: str
    port: int
    database: str
    schema: str
    sslmode: str

    @classmethod
    def parse(cls, dsn: str) -> PgDsn:
        u = urllib.parse.urlsplit(dsn)
        if u.scheme not in ("postgresql", "postgres"):
            raise ConnectorError(
                "a PostgreSQL DSN must start with postgresql://", code="IF-CONN-DSN"
            )
        q = dict(urllib.parse.parse_qsl(u.query))
        unknown = set(q) - {"schema", "sslmode", "application_name"}
        if unknown:
            raise ConnectorError(f"unknown DSN option(s) {sorted(unknown)}", code="IF-CONN-DSN")
        schema = q.get("schema", "public")
        if not _IDENT_RE.match(schema):
            raise ConnectorError("invalid schema name in DSN", code="IF-CONN-DSN")
        sslmode = q.get("sslmode", "disable")
        if sslmode not in ("disable", "require", "verify-full"):
            raise ConnectorError(
                "sslmode must be disable, require or verify-full", code="IF-CONN-DSN"
            )
        db = (u.path or "/").lstrip("/")
        if not u.username or not db:
            raise ConnectorError("the DSN needs a user and a database", code="IF-CONN-DSN")
        return cls(
            urllib.parse.unquote(u.username),
            urllib.parse.unquote(u.password) if u.password is not None else None,
            u.hostname or "127.0.0.1",
            u.port or 5432,
            db,
            schema,
            sslmode,
        )

    def ssl_context(self) -> ssl.SSLContext | None:
        if self.sslmode == "disable":
            return None
        ctx = ssl.create_default_context()
        if self.sslmode == "require":
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx


_SQLSTATE: tuple[tuple[str, str, str], ...] = (
    ("57014", "IF-EXEC-TIMEOUT", "query exceeded its deadline or was cancelled"),
    ("25006", "IF-EXEC-READONLY", "source is read-only"),
    ("42501", "IF-EXEC-PERMISSION", "operation not permitted"),
    ("42P01", "IF-EXEC-SCHEMA", "query references an unknown table or column"),
    ("42703", "IF-EXEC-SCHEMA", "query references an unknown table or column"),
    ("42601", "IF-EXEC-SYNTAX", "SQL syntax error"),
    ("40001", "IF-EXEC-BUSY", "the source asked to retry the transaction"),
    ("53", "IF-EXEC-RESOURCES", "the source is out of resources"),
    ("08", "IF-SOURCE-UNAVAILABLE", "the source is unreachable"),
    ("57P0", "IF-SOURCE-UNAVAILABLE", "the source is shutting down or restarting"),
)


def _map_error(exc: Exception, why: str | None) -> ExecutionError:
    import pg8000

    raw = str(exc)
    state = ""
    if isinstance(exc, pg8000.DatabaseError) and exc.args and isinstance(exc.args[0], dict):
        state = str(exc.args[0].get("C", ""))
    if state == "57014" and why == "cancel":
        return ExecutionError("query cancelled", code="IF-EXEC-CANCELLED", internal=raw)
    for prefix, code, msg in _SQLSTATE:
        if state.startswith(prefix):
            err = ExecutionError(msg, code=code, internal=raw)
            err.retryable = code in ("IF-EXEC-BUSY", "IF-SOURCE-UNAVAILABLE", "IF-EXEC-RESOURCES")
            return err
    if isinstance(exc, pg8000.InterfaceError | OSError):
        err = ExecutionError(
            "the source is unreachable", code="IF-SOURCE-UNAVAILABLE", internal=raw
        )
        err.retryable = True
        return err
    return ExecutionError("query failed at the source", code="IF-EXEC-FAILED", internal=raw)


def to_native(sql: str, dialect: str = "postgres") -> str:
    """Rewrite placeholders to pg8000's ``:name`` style via sentinels, leaving literals alone."""
    tree = parse_one(sql, read=dialect)
    names: list[str] = []

    def sub(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Placeholder) and node.name:
            names.append(node.name)
            return exp.Var(this=f"__IFP_{node.name}__")
        return node

    out = tree.transform(sub).sql(dialect=dialect)
    for n in names:
        out = out.replace(f"__IFP_{n}__", f":{n}")
    return out


class PostgresConnector:
    def __init__(self, source_id: str, dsn: str, *, connect_timeout: float = 10.0) -> None:

        self.id = source_id
        self.dsn = PgDsn.parse(dsn)
        self._timeout = connect_timeout
        self._broken = False
        self._open_session()
        self._lock = threading.Lock()
        self._closed = False

    def _open_session(self) -> None:
        """Connect and pin the session: read-only, search_path. Used again after an outage."""
        import pg8000.native

        try:
            self._con = self._connect()
            self._con.run("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            self._con.run("SET default_transaction_read_only = on")
            self._con.run(f'SET search_path = "{self.dsn.schema}"')
            rows = self._con.run("SELECT pg_backend_pid(), version()")
        except (pg8000.native.Error, OSError) as exc:
            raise ConnectorError(
                "cannot connect to the PostgreSQL source", code="IF-CONN-OPEN", internal=str(exc)
            ) from None
        self._pid = int(rows[0][0])
        self._server = str(rows[0][1]).split(" on ")[0]
        self._broken = False

    def _connect(self) -> Any:
        import pg8000.native

        d = self.dsn
        return pg8000.native.Connection(
            user=d.user,
            password=d.password,
            host=d.host,
            port=d.port,
            database=d.database,
            ssl_context=d.ssl_context(),
            timeout=self._timeout,
            application_name="insightflow",
        )

    def _cancel_backend(self) -> None:
        with contextlib.suppress(Exception):  # best effort; the statement_timeout still applies
            other = self._connect()
            try:
                other.run("SELECT pg_cancel_backend(:pid)", pid=self._pid)
            finally:
                other.close()

    def _run(
        self, sql: str, params: dict[str, Any], op: OperationScope | None
    ) -> tuple[list[Any], list[str], list[str]]:
        """Run one statement in a read-only transaction; returns (rows, names, type oids)."""
        import pg8000.native

        why: list[str | None] = [None]
        remove = None
        with self._lock:
            if self._closed:
                raise ConnectorError(f"connector {self.id!r} is closed", code="IF-CONN-CLOSED")
            if self._broken:  # the server went away earlier: try once to come back
                try:
                    self._open_session()
                except ConnectorError as exc:
                    err = ExecutionError(
                        "the source is unreachable",
                        code="IF-SOURCE-UNAVAILABLE",
                        internal=exc.internal,
                    )
                    err.retryable = True
                    raise err from None
            if op is not None:
                assert op.deadline is not None
                ms = max(1, int(op.deadline.remaining() * 1000))

                def on_cancel() -> None:
                    why[0] = "cancel"
                    threading.Thread(target=self._cancel_backend, daemon=True).start()

                remove = op.cancel.add_callback(on_cancel)
            try:
                self._con.run("BEGIN READ ONLY")
                if op is not None:
                    self._con.run(f"SET LOCAL statement_timeout = {ms}")
                rows = self._con.run(sql, **params)
                cols = self._con.columns or []
                return (
                    rows or [],
                    [c["name"] for c in cols],
                    [str(c.get("type_oid", "")) for c in cols],
                )
            except (pg8000.native.Error, OSError) as exc:
                mapped = _map_error(exc, why[0])
                if mapped.code == "IF-SOURCE-UNAVAILABLE":
                    self._broken = True
                raise mapped from None
            finally:
                if not self._broken:
                    with contextlib.suppress(
                        Exception
                    ):  # connection may be gone; next call reports it
                        self._con.run("ROLLBACK")
                if remove is not None:
                    remove()

    # -- protocol ---------------------------------------------------------------------

    def capabilities(self) -> Capabilities:
        import pg8000

        return Capabilities(
            dialect="postgres",
            param_style="named_colon",
            supports_cancel=True,
            supports_read_only_session=True,
            supports_watermark=True,
            max_identifier_length=63,
            driver="pg8000",
            driver_version=pg8000.__version__,
        )

    def check_privileges(self) -> PrivilegeReport:
        rows, _n, _t = self._run(
            "SELECT current_setting('default_transaction_read_only'), "
            "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user), "
            "EXISTS (SELECT 1 FROM information_schema.tables t WHERE t.table_schema = :s AND "
            "(has_table_privilege(quote_ident(t.table_schema) || '.' || quote_ident(t.table_name), 'INSERT') OR "
            "has_table_privilege(quote_ident(t.table_schema) || '.' || quote_ident(t.table_name), 'UPDATE') OR "
            "has_table_privilege(quote_ident(t.table_schema) || '.' || quote_ident(t.table_name), 'DELETE')))",
            {"s": self.dsn.schema},
            None,
        )
        session_ro = str(rows[0][0]) == "on"
        superuser, can_write = bool(rows[0][1]), bool(rows[0][2])
        findings = []
        if superuser:
            findings.append(
                PrivilegeFinding(
                    "warning",
                    "the credential is a PostgreSQL superuser",
                    "Create a role with only SELECT on the reporting schema: CREATE ROLE insightflow LOGIN; GRANT USAGE ON SCHEMA <schema> TO insightflow; GRANT SELECT ON ALL TABLES IN SCHEMA <schema> TO insightflow;",
                )
            )
        if can_write:
            findings.append(
                PrivilegeFinding(
                    "warning",
                    "the credential can INSERT, UPDATE or DELETE tables in this schema",
                    "InsightFlow runs every statement in a READ ONLY transaction, but grant only SELECT for least privilege (REVOKE INSERT, UPDATE, DELETE ...).",
                )
            )
        if not findings:
            findings.append(
                PrivilegeFinding("info", "the credential has no write privilege on this schema", "")
            )
        return PrivilegeReport(self.id, session_ro, can_write or superuser, tuple(findings))

    def introspect(self, scope: IntrospectScope, op: OperationScope) -> CatalogSnapshot:
        schemas = list(scope.schemas) if scope.schemas else [self.dsn.schema]
        for s in schemas:
            if not _IDENT_RE.match(s):
                raise ConnectorError(f"invalid schema {s!r}", code="IF-CONN-SCHEMA")
        objs, _n, _t = self._run(
            "SELECT c.relnamespace::regnamespace::text, c.relname, CASE c.relkind WHEN 'v' THEN 'view' "
            "WHEN 'm' THEN 'view' ELSE 'table' END, c.reltuples::bigint FROM pg_class c "
            "WHERE c.relkind IN ('r','p','v','m') AND c.relnamespace::regnamespace::text = ANY(:s) "
            "ORDER BY 1, 2",
            {"s": schemas},
            op,
        )
        truncated = len(objs) > scope.max_tables
        objs = objs[: scope.max_tables]
        cols, _n, _t = self._run(
            "SELECT table_schema, table_name, column_name, ordinal_position, data_type, "
            "is_nullable = 'YES' FROM information_schema.columns WHERE table_schema = ANY(:s) "
            "ORDER BY 1, 2, 4",
            {"s": schemas},
            op,
        )
        by_table: dict[tuple[str, str], list[Any]] = {}
        for r in cols:
            by_table.setdefault((r[0], r[1]), []).append(r)
        # pg_constraint, not information_schema.table_constraints: the latter hides
        # constraints from a SELECT-only role, which is exactly the role InsightFlow should use.
        cons, _n, _t = self._run(
            "SELECT n.nspname, c.relname, CASE con.contype WHEN 'p' THEN 'PRIMARY KEY' WHEN 'u' THEN 'UNIQUE' "
            "ELSE 'FOREIGN KEY' END, con.conname, a.attname, k.ord, rc.relname, ra.attname "
            "FROM pg_constraint con JOIN pg_class c ON c.oid = con.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum "
            "LEFT JOIN pg_class rc ON rc.oid = con.confrelid "
            "LEFT JOIN pg_attribute ra ON ra.attrelid = con.confrelid AND ra.attnum = con.confkey[k.ord] "
            "WHERE con.contype IN ('p','u','f') AND n.nspname = ANY(:s) ORDER BY 1, 2, 4, 6",
            {"s": schemas},
            op,
        )
        groups: dict[tuple[str, str, str, str], list[Any]] = {}
        for r in cons:
            groups.setdefault((r[0], r[1], r[2], r[3]), []).append(r)
        single = len(schemas) == 1
        tables = []
        for schema, name, kind, est in objs:
            op.check()
            mine = [(k, v) for k, v in groups.items() if k[0] == schema and k[1] == name]
            pk = next((tuple(r[4] for r in v) for k, v in mine if k[2] == "PRIMARY KEY"), ())
            uniques = tuple(sorted(tuple(r[4] for r in v) for k, v in mine if k[2] == "UNIQUE"))
            fks = tuple(
                ForeignKey(tuple(r[4] for r in v), str(v[0][6]), tuple(str(r[7]) for r in v))
                for k, v in mine
                if k[2] == "FOREIGN KEY"
            )
            tcols = by_table.get((schema, name), [])
            if len(tcols) > scope.max_columns_per_table:
                tcols, truncated = tcols[: scope.max_columns_per_table], True
            tables.append(
                TableInfo(
                    schema=None if single else schema,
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
                        for c in tcols
                    ),
                    primary_key=pk,
                    unique_sets=uniques,
                    foreign_keys=fks,
                    row_count_estimate=int(est) if est is not None and int(est) >= 0 else None,
                )
            )
        return CatalogSnapshot(self.id, "postgres", tuple(tables), truncated=truncated)

    def execute(self, query: CompiledQuery, op: OperationScope) -> ResultSet:
        query.verify_seal()
        if query.dialect != "postgres":
            raise ExecutionError(
                f"query compiled for {query.dialect}, not postgres", code="IF-EXEC-DIALECT"
            )
        op.check()
        started = time.monotonic()
        rows, names, types = self._run(to_native(query.sql), dict(query.params), op)
        it = iter(rows)

        def fetchmany(n: int) -> list[tuple[Any, ...]]:
            out = []
            for _ in range(n):
                try:
                    out.append(tuple(next(it)))
                except StopIteration:
                    break
            return out

        return collect(
            fetchmany=fetchmany,
            names=names,
            source_types=types,
            query=query,
            op=op,
            source_id=self.id,
            started=started,
        )

    def data_version(
        self, tables: Sequence[str], op: OperationScope, watermarks: dict[str, str] | None = None
    ) -> DataVersion:
        watermarks = watermarks or {}
        per_table: dict[str, str] = {}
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
            rows, _n, _t = self._run(f'SELECT max("{col}") FROM {qualified}', {}, op)  # noqa: S608
            per_table[t] = str(rows[0][0] if rows else None)
        if per_table and len(per_table) == len(tables):
            return DataVersion(
                "watermark", "|".join(f"{k}={per_table[k]}" for k in sorted(per_table)), per_table
            )
        rows, _n, _t = self._run(
            "SELECT COALESCE(sum(n_tup_ins + n_tup_upd + n_tup_del), 0) FROM pg_stat_user_tables WHERE schemaname = :s",
            {"s": self.dsn.schema},
            op,
        )
        return DataVersion("none", f"pg-stat:{rows[0][0] if rows else 0}", per_table)

    @property
    def server_version(self) -> str:
        return self._server

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                with contextlib.suppress(Exception):  # already gone
                    self._con.close()
