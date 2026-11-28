-- ADR-056: dashboards (DB-01, DB-02, IF-SYS-044). Tiles store IR, never results: every view
-- re-executes each tile under the *viewer's* own policy.
CREATE TABLE dashboards (
    tenant_id     TEXT NOT NULL,
    dashboard_id  TEXT NOT NULL,
    owner_id      TEXT NOT NULL,
    title         TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('pinned', 'persona')),
    persona       TEXT,
    shared_roles  TEXT NOT NULL DEFAULT '[]',   -- roles that may open it (each sees own data)
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (tenant_id, dashboard_id)
);

CREATE TABLE dashboard_tiles (
    tenant_id     TEXT NOT NULL,
    dashboard_id  TEXT NOT NULL,
    tile_id       TEXT NOT NULL,
    position      INTEGER NOT NULL,
    title         TEXT NOT NULL,
    ir_json       TEXT NOT NULL,                 -- validated IR document; no result data
    ir_hash       TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    question      TEXT NOT NULL DEFAULT '',
    created_by    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (tenant_id, dashboard_id, tile_id),
    FOREIGN KEY (tenant_id, dashboard_id) REFERENCES dashboards (tenant_id, dashboard_id)
        ON DELETE CASCADE
);
CREATE INDEX dashboard_tiles_order ON dashboard_tiles (tenant_id, dashboard_id, position);
