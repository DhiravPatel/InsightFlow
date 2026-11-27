-- ADR-028: confidence calibrations (IF-SYS-111-V02..V04). Append-only versions; the newest
-- row is active. tenant_id '*' applies to every tenant.
CREATE TABLE confidence_calibrations (
    tenant_id   TEXT NOT NULL,
    version     TEXT NOT NULL,       -- "iso-" + content hash
    created_at  TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    source      TEXT NOT NULL,       -- e.g. "eval rst+rtl seed 42 tiny"
    body_json   TEXT NOT NULL,       -- Calibration.to_json(): PAV blocks, support, ECE
    PRIMARY KEY (tenant_id, version)
);
CREATE INDEX confidence_calibrations_recent ON confidence_calibrations (tenant_id, created_at);
