"""Connector contract and built-in connectors (ADR-008). Order: SQLite, DuckDB, then
PostgreSQL and MySQL in milestone M20."""

from __future__ import annotations

from pathlib import Path

from insightflow.catalog.connectors.base import (
    Capabilities,
    CatalogSnapshot,
    ColumnInfo,
    CompiledQuery,
    Connector,
    DataVersion,
    ForeignKey,
    IntrospectScope,
    OutputColumn,
    PrivilegeFinding,
    PrivilegeReport,
    Relationship,
    ResultColumn,
    ResultSet,
    TableInfo,
    dsn_reference,
    resolve_dsn,
)
from insightflow.config.schema import ConnectorConfig
from insightflow.errors import ConnectorError


def create_connector(
    cfg: ConnectorConfig, *, base_dir: Path | None = None, max_memory_mb: int = 1024
) -> Connector:
    """Build a connector from config. Postgres/MySQL are not available yet (PLAN M20)."""
    path = resolve_dsn(cfg.dsn, base_dir)
    if cfg.kind == "sqlite":
        from insightflow.catalog.connectors.sqlite import SQLiteConnector

        return SQLiteConnector(cfg.id, path)
    if cfg.kind == "duckdb":
        from insightflow.catalog.connectors.duckdb import DuckDBConnector

        return DuckDBConnector(cfg.id, path, max_memory_mb=max_memory_mb)
    raise ConnectorError(
        f"connector kind {cfg.kind!r} is not implemented yet (docs/PLAN.md M20)",
        code="IF-CONN-UNSUPPORTED",
    )


__all__ = [
    "Capabilities",
    "CatalogSnapshot",
    "ColumnInfo",
    "CompiledQuery",
    "Connector",
    "DataVersion",
    "ForeignKey",
    "IntrospectScope",
    "OutputColumn",
    "PrivilegeFinding",
    "PrivilegeReport",
    "Relationship",
    "ResultColumn",
    "ResultSet",
    "TableInfo",
    "create_connector",
    "dsn_reference",
    "resolve_dsn",
]
