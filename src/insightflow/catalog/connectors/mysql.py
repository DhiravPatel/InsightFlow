"""MySQL connector (IF-SYS-012) on PyMySQL (MIT, pure Python; ADR-008, ADR-052).

DSN: ``mysql://user:password@host:3306/database?ssl=disable``. ``ssl`` is ``disable``,
``require`` (encrypt, no certificate check) or ``verify`` (encrypt and verify). Use
``env:VAR`` in config so the password is never written to a file. The database's tables are
the catalog; MySQL has no schemas below a database.

* **Read-only:** ``SET SESSION TRANSACTION READ ONLY``, and every statement runs in
  ``START TRANSACTION READ ONLY`` … ``ROLLBACK``.
* **Deadlines:** ``SET SESSION max_execution_time`` (milliseconds; SELECT only).
* **Cancellation:** a second, short-lived connection runs ``KILL QUERY <thread id>``.
* **Statements:** only sealed ``CompiledQuery`` objects. Placeholders become
  ``%(name)s`` through unique sentinels, and literal ``%`` signs are doubled, so the
  driver's own escaping binds the values.
* **Sessions:** ``sql_mode`` includes ``ANSI_QUOTES`` so identifiers are double-quoted as the
  compiler emits them, and ``time_zone = '+00:00'`` so timestamps compare as stored.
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

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,63}$")
SESSION_SQL_MODE = (
    "ANSI_QUOTES,ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO"
)


@dataclass(frozen=True)
class MyDsn:
    user: str
    password: str | None
    host: str
    port: int
    database: str
    ssl: str

    @classmethod
    def parse(cls, dsn: str) -> MyDsn:
        u = urllib.parse.urlsplit(dsn)
        if u.scheme != "mysql":
            raise ConnectorError("a MySQL DSN must start with mysql://", code="IF-CONN-DSN")
        q = dict(urllib.parse.parse_qsl(u.query))
        unknown = set(q) - {"ssl"}
        if unknown:
            raise ConnectorError(f"unknown DSN option(s) {sorted(unknown)}", code="IF-CONN-DSN")
        mode = q.get("ssl", "disable")
        if mode not in ("disable", "require", "verify"):
            raise ConnectorError("ssl must be disable, require or verify", code="IF-CONN-DSN")
        db = (u.path or "/").lstrip("/")
        if not u.username or not db or not _IDENT_RE.match(db):
            raise ConnectorError(
                "the DSN needs a user and a valid database name", code="IF-CONN-DSN"
            )
        return cls(
            urllib.parse.unquote(u.username),
            urllib.parse.unquote(u.password) if u.password is not None else None,
            u.hostname or "127.0.0.1",
            u.port or 3306,
            db,
            mode,
        )


_ERRNO: dict[int, tuple[str, str]] = {
    3024: ("IF-EXEC-TIMEOUT", "query exceeded its deadline"),
    1317: ("IF-EXEC-CANCELLED", "query cancelled"),
    1792: ("IF-EXEC-READONLY", "source is read-only"),
    1142: ("IF-EXEC-PERMISSION", "operation not permitted"),
    1044: ("IF-EXEC-PERMISSION", "operation not permitted"),
    1146: ("IF-EXEC-SCHEMA", "query references an unknown table or column"),
    1054: ("IF-EXEC-SCHEMA", "query references an unknown table or column"),
    1064: ("IF-EXEC-SYNTAX", "SQL syntax error"),
    1205: ("IF-EXEC-BUSY", "the source is busy (lock wait)"),
    1213: ("IF-EXEC-BUSY", "the source is busy (deadlock)"),
    2003: ("IF-SOURCE-UNAVAILABLE", "the source is unreachable"),
    2006: ("IF-SOURCE-UNAVAILABLE", "the source is unreachable"),
    2013: ("IF-SOURCE-UNAVAILABLE", "the source is unreachable"),
}


def _dist_version(name: str) -> str | None:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version(name)
    except PackageNotFoundError:
        return None


def _map_error(exc: Exception, why: str | None) -> ExecutionError:
    import pymysql

    raw = str(exc)
    errno = exc.args[0] if exc.args and isinstance(exc.args[0], int) else 0
    if errno == 1317 and why != "cancel":
        errno = 3024  # interrupted by our own deadline watchdog
    code, msg = _ERRNO.get(errno, ("IF-EXEC-FAILED", "query failed at the source"))
    if errno == 0 and isinstance(exc, OSError | pymysql.err.InterfaceError):  # socket gone
        code, msg = "IF-SOURCE-UNAVAILABLE", "the source is unreachable"
    err = ExecutionError(msg, code=code, internal=raw)
    err.retryable = code in ("IF-EXEC-BUSY", "IF-SOURCE-UNAVAILABLE")
    return err


def to_pyformat(sql: str, dialect: str = "mysql") -> str:
    """Placeholders to ``%(name)s``; every other ``%`` doubled (PyMySQL formats with ``%``)."""
    tree = parse_one(sql, read=dialect)
    names: list[str] = []

    def sub(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Placeholder) and node.name:
            names.append(node.name)
            return exp.Var(this=f"__IFP_{node.name}__")
        return node

    out = tree.transform(sub).sql(dialect=dialect).replace("%", "%%")
    for n in names:
        out = out.replace(f"__IFP_{n}__", f"%({n})s")
    return out


class MySQLConnector:
    def __init__(self, source_id: str, dsn: str, *, connect_timeout: float = 10.0) -> None:

        self.id = source_id
        self.dsn = MyDsn.parse(dsn)
        self._timeout = connect_timeout
        self._broken = False
        self._open_session()
        self._lock = threading.Lock()
        self._closed = False

    def _open_session(self) -> None:
        """Connect and pin the session (read-only, sql_mode, UTC). Used again after an outage."""
        import pymysql

        try:
            self._con = self._connect()
            with self._con.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute("SET SESSION sql_mode = %s", (SESSION_SQL_MODE,))
                cur.execute("SET SESSION time_zone = '+00:00'")
                cur.execute("SELECT CONNECTION_ID(), VERSION()")
                row = cur.fetchone()
        except (pymysql.MySQLError, OSError) as exc:
            raise ConnectorError(
                "cannot connect to the MySQL source", code="IF-CONN-OPEN", internal=str(exc)
            ) from None
        assert row is not None
        self._thread_id = int(row[0])
        self._server = str(row[1])
        self._broken = False

    def _connect(self) -> Any:
        import pymysql

        d = self.dsn
        ssl_arg: dict[str, Any] | None = None
        if d.ssl != "disable":
            ctx = ssl.create_default_context()
            if d.ssl == "require":
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            ssl_arg = {"ssl": ctx}
        kwargs: dict[str, Any] = {
            "user": d.user,
            "password": d.password or "",
            "host": d.host,
            "port": d.port,
            "database": d.database,
            "connect_timeout": self._timeout,
            "autocommit": False,
            "charset": "utf8mb4",
            "local_infile": False,
        }
        if ssl_arg:
            kwargs.update(ssl_arg)
        return pymysql.connect(**kwargs)

    def _kill_query(self) -> None:
        with contextlib.suppress(Exception):  # best effort; max_execution_time still applies
            other = self._connect()
            try:
                with other.cursor() as cur:
                    cur.execute(f"KILL QUERY {int(self._thread_id)}")
            finally:
                other.close()

    def _run(
        self, sql: str, params: dict[str, Any] | None, op: OperationScope | None
    ) -> tuple[list[Any], list[str], list[str]]:
        import pymysql

        why: list[str | None] = [None]
        remove = None
        timer: threading.Timer | None = None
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
            try:
                with self._con.cursor() as cur:
                    if op is not None:
                        assert op.deadline is not None
                        remaining = max(op.deadline.remaining(), 0.001)
                        cur.execute(
                            f"SET SESSION max_execution_time = {max(1, int(remaining * 1000))}"
                        )

                        def on_cancel() -> None:
                            why[0] = "cancel"
                            threading.Thread(target=self._kill_query, daemon=True).start()

                        def on_deadline() -> (
                            None
                        ):  # max_execution_time covers SELECT; this is a backstop
                            why[0] = "deadline"
                            threading.Thread(target=self._kill_query, daemon=True).start()

                        remove = op.cancel.add_callback(on_cancel)
                        timer = threading.Timer(remaining + 0.5, on_deadline)
                        timer.daemon = True
                        timer.start()
                    cur.execute("START TRANSACTION READ ONLY")
                    cur.execute(sql, params)
                    rows = list(cur.fetchall())
                    desc = cur.description or ()
                    return rows, [d[0] for d in desc], [str(d[1]) for d in desc]
            except (pymysql.MySQLError, OSError) as exc:
                mapped = _map_error(exc, why[0])
                if mapped.code == "IF-SOURCE-UNAVAILABLE":
                    self._broken = True
                raise mapped from None
            finally:
                if timer is not None:
                    timer.cancel()
                if remove is not None:
                    remove()
                if not self._broken:
                    with contextlib.suppress(
                        Exception
                    ):  # connection may be gone; next call reports it
                        self._con.rollback()

    # -- protocol ---------------------------------------------------------------------

    def capabilities(self) -> Capabilities:
        import pymysql

        return Capabilities(
            dialect="mysql",
            param_style="pyformat",
            supports_cancel=True,
            supports_read_only_session=True,
            supports_watermark=True,
            max_identifier_length=64,
            driver="pymysql",
            driver_version=_dist_version("PyMySQL") or str(pymysql.__version__),
        )

    def check_privileges(self) -> PrivilegeReport:
        grants, _n, _t = self._run("SHOW GRANTS", None, None)
        ro, _n, _t = self._run("SELECT @@SESSION.transaction_read_only", None, None)
        text = " ".join(str(g[0]).upper() for g in grants)
        can_write = any(
            p in text
            for p in ("ALL PRIVILEGES", "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE")
        )
        superish = "ALL PRIVILEGES ON *.*" in text or " SUPER" in text
        findings = []
        if superish:
            findings.append(
                PrivilegeFinding(
                    "warning",
                    "the credential has global privileges",
                    "Create a user with only SELECT on the reporting database: CREATE USER 'insightflow'@'localhost' IDENTIFIED BY '...'; GRANT SELECT ON <db>.* TO 'insightflow'@'localhost';",
                )
            )
        if can_write:
            findings.append(
                PrivilegeFinding(
                    "warning",
                    "the credential can modify data or schema",
                    "InsightFlow runs every statement in a READ ONLY transaction, but grant only SELECT for least privilege.",
                )
            )
        if not findings:
            findings.append(PrivilegeFinding("info", "the credential has only read privileges", ""))
        return PrivilegeReport(self.id, bool(ro and int(ro[0][0]) == 1), can_write, tuple(findings))

    def introspect(self, scope: IntrospectScope, op: OperationScope) -> CatalogSnapshot:
        db = self.dsn.database
        objs, _n, _t = self._run(
            "SELECT TABLE_NAME, TABLE_TYPE, TABLE_ROWS FROM information_schema.TABLES WHERE TABLE_SCHEMA = %(db)s ORDER BY 1",
            {"db": db},
            op,
        )
        truncated = len(objs) > scope.max_tables
        objs = objs[: scope.max_tables]
        cols, _n, _t = self._run(
            "SELECT TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION, COLUMN_TYPE, IS_NULLABLE = 'YES', COLUMN_KEY "
            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %(db)s ORDER BY 1, 3",
            {"db": db},
            op,
        )
        by_table: dict[str, list[Any]] = {}
        for r in cols:
            by_table.setdefault(str(r[0]), []).append(r)
        cons, _n, _t = self._run(
            "SELECT k.TABLE_NAME, t.CONSTRAINT_TYPE, k.CONSTRAINT_NAME, k.COLUMN_NAME, k.ORDINAL_POSITION, "
            "k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE k "
            "JOIN information_schema.TABLE_CONSTRAINTS t ON t.CONSTRAINT_NAME = k.CONSTRAINT_NAME AND "
            "t.TABLE_SCHEMA = k.TABLE_SCHEMA AND t.TABLE_NAME = k.TABLE_NAME WHERE k.TABLE_SCHEMA = %(db)s "
            "ORDER BY 1, 3, 5",
            {"db": db},
            op,
        )
        groups: dict[tuple[str, str, str], list[Any]] = {}
        for r in cons:
            groups.setdefault((str(r[0]), str(r[1]), str(r[2])), []).append(r)
        tables = []
        for name, ttype, est in objs:
            op.check()
            name = str(name)
            mine = [(k, v) for k, v in groups.items() if k[0] == name]
            pk = next((tuple(str(r[3]) for r in v) for k, v in mine if k[1] == "PRIMARY KEY"), ())
            uniques = tuple(
                sorted(tuple(str(r[3]) for r in v) for k, v in mine if k[1] == "UNIQUE")
            )
            fks = tuple(
                ForeignKey(tuple(str(r[3]) for r in v), str(v[0][5]), tuple(str(r[6]) for r in v))
                for k, v in mine
                if k[1] == "FOREIGN KEY"
            )
            tcols = by_table.get(name, [])
            if len(tcols) > scope.max_columns_per_table:
                tcols, truncated = tcols[: scope.max_columns_per_table], True
            tables.append(
                TableInfo(
                    schema=None,
                    name=name,
                    kind="view" if str(ttype).upper() == "VIEW" else "table",
                    columns=tuple(
                        ColumnInfo(
                            name=str(c[1]),
                            ordinal=int(c[2]) - 1,
                            data_type=str(c[3]),
                            logical_type=logical_type_of(str(c[3])),
                            nullable=bool(c[4]),
                            primary_key=str(c[1]) in pk,
                        )
                        for c in tcols
                    ),
                    primary_key=pk,
                    unique_sets=uniques,
                    foreign_keys=fks,
                    row_count_estimate=int(est) if est is not None else None,
                )
            )
        return CatalogSnapshot(self.id, "mysql", tuple(tables), truncated=truncated)

    def execute(self, query: CompiledQuery, op: OperationScope) -> ResultSet:
        query.verify_seal()
        if query.dialect != "mysql":
            raise ExecutionError(
                f"query compiled for {query.dialect}, not mysql", code="IF-EXEC-DIALECT"
            )
        op.check()
        started = time.monotonic()
        rows, names, types = self._run(to_pyformat(query.sql), dict(query.params), op)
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
            if not (_IDENT_RE.match(t) and _IDENT_RE.match(col)):
                raise ConnectorError(
                    f"invalid watermark identifier for {t!r}", code="IF-CONN-WATERMARK"
                )
            rows, _n, _t = self._run(f"SELECT max(`{col}`) FROM `{t}`", None, op)  # noqa: S608
            per_table[t] = str(rows[0][0] if rows else None)
        if per_table and len(per_table) == len(tables):
            return DataVersion(
                "watermark", "|".join(f"{k}={per_table[k]}" for k in sorted(per_table)), per_table
            )
        rows, _n, _t = self._run(
            "SELECT COALESCE(MAX(UPDATE_TIME), MAX(CREATE_TIME)) FROM information_schema.TABLES WHERE TABLE_SCHEMA = %(db)s",
            {"db": self.dsn.database},
            op,
        )
        return DataVersion("none", f"mysql-tables:{rows[0][0] if rows else None}", per_table)

    @property
    def server_version(self) -> str:
        return self._server

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                with contextlib.suppress(Exception):  # already gone
                    self._con.close()
