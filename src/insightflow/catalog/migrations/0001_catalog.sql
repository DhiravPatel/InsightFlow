-- ADR-005: catalog tables (M2). Every tenant-scoped table leads with tenant_id.
CREATE TABLE sources (
    tenant_id   TEXT NOT NULL,
    source_id   TEXT NOT NULL,
    kind        TEXT NOT NULL,
    dsn_ref     TEXT NOT NULL,          -- env var name or redacted path; never a secret
    capabilities_json TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (tenant_id, source_id)
);

CREATE TABLE catalog_snapshots (
    tenant_id     TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    version       INTEGER NOT NULL,
    content_hash  TEXT NOT NULL,
    dialect       TEXT NOT NULL,
    truncated     INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    discovered_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, source_id, version),
    FOREIGN KEY (tenant_id, source_id) REFERENCES sources (tenant_id, source_id)
);

CREATE TABLE catalog_tables (
    tenant_id   TEXT NOT NULL,
    source_id   TEXT NOT NULL,
    version     INTEGER NOT NULL,
    table_name  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    row_count_estimate INTEGER,
    PRIMARY KEY (tenant_id, source_id, version, table_name),
    FOREIGN KEY (tenant_id, source_id, version)
        REFERENCES catalog_snapshots (tenant_id, source_id, version) ON DELETE CASCADE
);

CREATE TABLE catalog_columns (
    tenant_id    TEXT NOT NULL,
    source_id    TEXT NOT NULL,
    version      INTEGER NOT NULL,
    table_name   TEXT NOT NULL,
    column_name  TEXT NOT NULL,
    ordinal      INTEGER NOT NULL,
    data_type    TEXT NOT NULL,
    logical_type TEXT NOT NULL,
    nullable     INTEGER NOT NULL,
    primary_key  INTEGER NOT NULL,
    pii_class    TEXT,
    free_text    INTEGER NOT NULL,
    PRIMARY KEY (tenant_id, source_id, version, table_name, column_name),
    FOREIGN KEY (tenant_id, source_id, version, table_name)
        REFERENCES catalog_tables (tenant_id, source_id, version, table_name) ON DELETE CASCADE
);

CREATE TABLE catalog_relationships (
    tenant_id     TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    version       INTEGER NOT NULL,
    left_table    TEXT NOT NULL,
    left_columns  TEXT NOT NULL,
    right_table   TEXT NOT NULL,
    right_columns TEXT NOT NULL,
    cardinality   TEXT NOT NULL,
    origin        TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('unreviewed', 'approved', 'rejected')),
    PRIMARY KEY (tenant_id, source_id, version, left_table, left_columns, right_table, right_columns),
    FOREIGN KEY (tenant_id, source_id, version)
        REFERENCES catalog_snapshots (tenant_id, source_id, version) ON DELETE CASCADE
);
