"""Connector contract and built-in connectors (ADR-008, ADR-052): SQLite, DuckDB, and
PostgreSQL and MySQL through the ``[postgres]`` / ``[mysql]`` extras."""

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
    """Build a connector from config."""
    path = resolve_dsn(cfg.dsn, base_dir)
    if cfg.kind == "sqlite":
        from insightflow.catalog.connectors.sqlite import SQLiteConnector

        return SQLiteConnector(cfg.id, path)
    if cfg.kind == "files":
        from insightflow.catalog.connectors.files import FilesConnector

        return FilesConnector(cfg.id, path, max_memory_mb=max_memory_mb)
    if cfg.kind == "duckdb":
        from insightflow.catalog.connectors.duckdb import DuckDBConnector

        return DuckDBConnector(cfg.id, path, max_memory_mb=max_memory_mb)
    if cfg.kind in ("postgres", "mysql"):
        extra = cfg.kind
        try:
            if cfg.kind == "postgres":
                import pg8000  # noqa: F401

                from insightflow.catalog.connectors.postgres import PostgresConnector

                return PostgresConnector(cfg.id, path)
            import pymysql  # noqa: F401

            from insightflow.catalog.connectors.mysql import MySQLConnector

            return MySQLConnector(cfg.id, path)
        except ImportError:
            raise ConnectorError(
                f"the {cfg.kind} connector needs the [{extra}] extra "
                f"(pip install 'insightflow[{extra}]')",
                code="IF-CONN-UNSUPPORTED",
            ) from None
    raise ConnectorError(
        f"connector kind {cfg.kind!r} is not supported", code="IF-CONN-UNSUPPORTED"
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
