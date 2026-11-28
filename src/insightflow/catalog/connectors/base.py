"""Connector contract (ADR-008; IF-SYS-009, IF-SYS-010).

Connectors execute only :class:`CompiledQuery` objects sealed by the SQL safety gateway,
stream results under row/byte/deadline/cancel limits, map driver errors to typed codes, and
never expose raw driver messages outside ``ExecutionError.internal``.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from insightflow import _seal
from insightflow.context.runtime import OperationScope
from insightflow.errors import ConnectorError, ExecutionError

LogicalType = Literal[
    "integer", "decimal", "float", "string", "boolean", "date", "timestamp", "binary", "unknown"
]
Dialect = Literal["sqlite", "duckdb", "postgres", "mysql"]


# --- capabilities and reports ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Capabilities:
    dialect: Dialect
    param_style: Literal["named_colon", "named_dollar", "pyformat"]
    supports_cancel: bool
    supports_read_only_session: bool
    supports_watermark: bool
    max_identifier_length: int
    driver: str
    driver_version: str


@dataclass(frozen=True, slots=True)
class PrivilegeFinding:
    severity: Literal["info", "warning"]
    message: str
    remediation: str


@dataclass(frozen=True, slots=True)
class PrivilegeReport:
    """IF-SYS-114-V02: does the credential allow writes? (InsightFlow itself never writes.)"""

    source_id: str
    session_read_only: bool
    credential_can_write: bool | None  # None = could not be determined
    findings: tuple[PrivilegeFinding, ...]

    @property
    def has_warnings(self) -> bool:
        return any(f.severity == "warning" for f in self.findings)


# --- catalog snapshot ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ColumnInfo:
    name: str
    ordinal: int
    data_type: str  # as declared by the source
    logical_type: LogicalType
    nullable: bool
    primary_key: bool = False
    pii_class: str | None = None  # email, phone, person_name, address, gov_id, dob, ip, ...
    free_text: bool = False


@dataclass(frozen=True, slots=True)
class ForeignKey:
    columns: tuple[str, ...]
    ref_table: str
    ref_columns: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TableInfo:
    schema: str | None
    name: str
    kind: Literal["table", "view"]
    columns: tuple[ColumnInfo, ...]
    primary_key: tuple[str, ...] = ()
    unique_sets: tuple[tuple[str, ...], ...] = ()
    foreign_keys: tuple[ForeignKey, ...] = ()
    row_count_estimate: int | None = None

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name


@dataclass(frozen=True, slots=True)
class Relationship:
    """A candidate join. Discovery never certifies meaning: status starts ``unreviewed``."""

    left_table: str
    left_columns: tuple[str, ...]
    right_table: str
    right_columns: tuple[str, ...]
    cardinality: Literal["many_to_one", "one_to_one", "one_to_many", "many_to_many", "unknown"]
    source: Literal["foreign_key", "name_match"]
    status: Literal["unreviewed", "approved", "rejected"] = "unreviewed"


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    source_id: str
    dialect: Dialect
    tables: tuple[TableInfo, ...]
    relationships: tuple[Relationship, ...] = ()
    truncated: bool = False  # True when max_tables / max_columns limits cut discovery short

    def to_json_obj(self) -> dict[str, Any]:
        from dataclasses import asdict

        return asdict(self)

    @property
    def content_hash(self) -> str:
        body = json.dumps(self.to_json_obj(), sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def table(self, qualified_name: str) -> TableInfo | None:
        for t in self.tables:
            if t.qualified_name == qualified_name or t.name == qualified_name:
                return t
        return None


@dataclass(frozen=True, slots=True)
class IntrospectScope:
    schemas: tuple[str, ...] | None = None  # None = all non-system schemas
    max_tables: int = 2000
    max_columns_per_table: int = 1000


# --- queries and results ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OutputColumn:
    name: str
    role: Literal["dimension", "dimension_key", "period", "metric", "cell_count"]
    logical_type: LogicalType
    ref: str | None = None  # metric or dimension id
    unit: str | None = None
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class CompiledQuery:
    """A gateway-approved, parameterized, read-only statement. Construct via the gateway."""

    dialect: Dialect
    sql: str
    params: Mapping[str, Any]
    output: tuple[OutputColumn, ...]
    tables: tuple[str, ...]
    seal: str
    certified: bool = False
    warnings: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    ir_node_id: str | None = None
    #: Resolved time window as ISO wall-clock bounds in the principal's zone (start, end).
    window: tuple[str, str] | None = None
    compiler_version: str = ""

    def verify_seal(self) -> None:
        if not _seal.verify(self.dialect, self.sql, self.params.keys(), self.seal):
            raise ExecutionError(
                "statement was not approved by the SQL safety gateway",
                code="IF-EXEC-UNSEALED",
            )

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.dialect}\x1f{self.sql}".encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class ResultColumn:
    name: str
    logical_type: LogicalType
    source_type: str | None = None


@dataclass(frozen=True, slots=True)
class ResultSet:
    columns: tuple[ResultColumn, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool
    truncation_reason: Literal["max_rows", "max_bytes"] | None
    elapsed_ms: float
    bytes_estimate: int
    query_fingerprint: str
    source_id: str

    @property
    def row_count(self) -> int:
        return len(self.rows)


@dataclass(frozen=True, slots=True)
class DataVersion:
    """IF-SYS-112-V02: watermark when available, else a coarse source stamp."""

    kind: Literal["watermark", "file_stat", "none"]
    value: str
    per_table: Mapping[str, str] = field(default_factory=dict)


@runtime_checkable
class Connector(Protocol):
    id: str

    def capabilities(self) -> Capabilities: ...
    def check_privileges(self) -> PrivilegeReport: ...
    def introspect(self, scope: IntrospectScope, op: OperationScope) -> CatalogSnapshot: ...
    def execute(self, query: CompiledQuery, op: OperationScope) -> ResultSet: ...
    def data_version(
        self, tables: Sequence[str], op: OperationScope, watermarks: dict[str, str] | None = None
    ) -> DataVersion: ...
    def close(self) -> None: ...


# --- helpers shared by implementations -------------------------------------------------


def resolve_dsn(dsn: str, base_dir: Path | None = None) -> str:
    """``env:VAR`` -> value of VAR; ``secretfile:PATH`` -> the file's content (stripped), e.g.
    a mounted container secret that is rotated in place and re-read on reload/SIGHUP
    (ZC-OPS-05); relative paths resolved against ``base_dir``."""
    if dsn.startswith("secretfile:"):
        ref = Path(dsn[len("secretfile:") :]).expanduser()
        if not ref.is_absolute() and base_dir is not None:
            ref = base_dir / ref
        try:
            content = ref.read_text(encoding="utf-8").strip()
        except OSError:
            raise ConnectorError(
                f"secret file {ref.name!r} cannot be read", code="IF-CONN-DSN-MISSING"
            ) from None
        if not content or content.startswith(("env:", "secretfile:")):
            raise ConnectorError(
                f"secret file {ref.name!r} is empty or indirect", code="IF-CONN-DSN-MISSING"
            )
        dsn = content
    elif dsn.startswith("env:"):
        var = dsn[4:]
        value = os.environ.get(var)
        if not value:
            raise ConnectorError(
                f"environment variable {var!r} is not set", code="IF-CONN-DSN-MISSING"
            )
        dsn = value
    if dsn.startswith(("postgresql://", "postgres://", "mysql://")):
        return dsn  # a server URL, not a path
    for prefix in ("sqlite:///", "duckdb:///", "file:"):
        if dsn.startswith(prefix):
            dsn = dsn[len(prefix) :]
            break
    p = Path(dsn).expanduser()
    if not p.is_absolute() and base_dir is not None:
        p = base_dir / p
    return str(p)


def dsn_reference(dsn: str) -> str:
    """What may be persisted about a DSN: the env-var name, the secret file's path, or the
    path. Never a secret."""
    if dsn.startswith(("env:", "secretfile:")):
        return dsn
    from insightflow.obs.logging import redact_text

    return redact_text(dsn)


def estimate_bytes(row: Sequence[Any]) -> int:
    size = 0
    for v in row:
        if v is None:
            size += 1
        elif isinstance(v, str | bytes):
            size += len(v)
        elif isinstance(v, Decimal | datetime | date):
            size += 16
        else:
            size += 8
    return size


_TYPE_PATTERNS: tuple[tuple[tuple[str, ...], LogicalType], ...] = (
    (("bool",), "boolean"),
    (("timestamp", "datetime"), "timestamp"),
    (("date",), "date"),
    (("decimal", "numeric", "money"), "decimal"),
    (("int",), "integer"),
    (("real", "floa", "doub"), "float"),
    (("char", "clob", "text", "string", "uuid", "json", "enum"), "string"),
    (("blob", "binary", "bytea"), "binary"),
)


def logical_type_of(declared: str | None) -> LogicalType:
    """Map a declared source type to a logical type (SQLite affinity rules first)."""
    if not declared:
        return "unknown"
    d = declared.lower()
    for needles, lt in _TYPE_PATTERNS:
        if any(n in d for n in needles):
            return lt
    return "unknown"
