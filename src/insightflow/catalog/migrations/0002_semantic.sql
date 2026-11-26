-- ADR-005: semantic model, metric versions, golden results, approvals (M3).
CREATE TABLE semantic_models (
    tenant_id   TEXT NOT NULL,
    model_id    TEXT NOT NULL,
    version     INTEGER NOT NULL,
    yaml_hash   TEXT NOT NULL,
    yaml_text   TEXT NOT NULL,
    loaded_at   TEXT NOT NULL,
    PRIMARY KEY (tenant_id, model_id, version)
);

CREATE TABLE metric_versions (
    tenant_id       TEXT NOT NULL,
    metric_id       TEXT NOT NULL,
    version         INTEGER NOT NULL,
    definition_hash TEXT NOT NULL,
    definition_json TEXT NOT NULL,
    owner           TEXT,
    first_seen_at   TEXT NOT NULL,
    PRIMARY KEY (tenant_id, metric_id, version)
);

CREATE TABLE golden_results (
    tenant_id   TEXT NOT NULL,
    metric_id   TEXT NOT NULL,
    version     INTEGER NOT NULL,
    test_id     TEXT NOT NULL,
    passed      INTEGER NOT NULL,
    result_hash TEXT NOT NULL,
    detail      TEXT NOT NULL,
    run_at      TEXT NOT NULL,
    PRIMARY KEY (tenant_id, metric_id, version, test_id),
    FOREIGN KEY (tenant_id, metric_id, version)
        REFERENCES metric_versions (tenant_id, metric_id, version)
);

CREATE TABLE metric_approvals (
    tenant_id   TEXT NOT NULL,
    metric_id   TEXT NOT NULL,
    version     INTEGER NOT NULL,
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    note        TEXT NOT NULL,
    PRIMARY KEY (tenant_id, metric_id, version),
    FOREIGN KEY (tenant_id, metric_id, version)
        REFERENCES metric_versions (tenant_id, metric_id, version)
);
