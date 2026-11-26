-- ADR-005: audit log (M7), value index (M8), verified query library (M8).
CREATE TABLE audit_events (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id    TEXT NOT NULL,
    at           TEXT NOT NULL,
    actor        TEXT NOT NULL,
    action       TEXT NOT NULL,
    outcome      TEXT NOT NULL,
    request_id   TEXT,
    payload_json TEXT NOT NULL,      -- redacted; never raw values or SQL parameters
    prev_hash    TEXT NOT NULL,
    hash         TEXT NOT NULL UNIQUE
);
CREATE INDEX audit_events_tenant ON audit_events (tenant_id, seq);
CREATE TRIGGER audit_events_no_update BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
CREATE TRIGGER audit_events_no_delete BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;

CREATE TABLE value_index_meta (
    tenant_id   TEXT NOT NULL,
    dimension   TEXT NOT NULL,
    value_id    INTEGER NOT NULL,
    original    TEXT NOT NULL,
    normalized  TEXT NOT NULL,
    key_json    TEXT,                 -- dimension key (for org-scope filtering, VI-05)
    frequency   INTEGER NOT NULL,
    last_seen   TEXT NOT NULL,
    PRIMARY KEY (tenant_id, dimension, value_id)
);
CREATE VIRTUAL TABLE value_index USING fts5(
    normalized, tenant_id UNINDEXED, dimension UNINDEXED, value_id UNINDEXED,
    tokenize = 'trigram'
);
CREATE TABLE value_index_runs (
    tenant_id  TEXT NOT NULL,
    dimension  TEXT NOT NULL,
    values_n   INTEGER NOT NULL,
    truncated  INTEGER NOT NULL,
    built_at   TEXT NOT NULL,
    PRIMARY KEY (tenant_id, dimension)
);
CREATE TABLE value_aliases (
    tenant_id  TEXT NOT NULL,
    dimension  TEXT NOT NULL,
    alias      TEXT NOT NULL,         -- normalized alias text
    value      TEXT NOT NULL,         -- original indexed value it maps to
    version    INTEGER NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, dimension, alias)
);

CREATE TABLE verified_queries (
    tenant_id      TEXT NOT NULL,
    entry_id       TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('proposed', 'active', 'quarantined', 'rejected')),
    canonical      TEXT NOT NULL,
    entry_json     TEXT NOT NULL,
    owner          TEXT NOT NULL,
    proposed_by    TEXT NOT NULL,
    approved_by    TEXT,
    approved_at    TEXT,
    metric_versions_json TEXT NOT NULL,
    test_hash      TEXT NOT NULL,
    shared         INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, entry_id)
);
CREATE VIRTUAL TABLE vql_text USING fts5(
    text, tenant_id UNINDEXED, entry_id UNINDEXED, tokenize = 'unicode61'
);
