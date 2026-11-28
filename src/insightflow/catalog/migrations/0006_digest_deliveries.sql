-- ADR-050: digest delivery log (IF-SYS-117-V04). One row per idempotency key
-- (digest, recipient, period); a delivered key is never sent again, a failed one is retried.
CREATE TABLE digest_deliveries (
    tenant_id        TEXT NOT NULL,
    idempotency_key  TEXT NOT NULL,          -- sha256(digest_id, recipient, period)
    digest_id        TEXT NOT NULL,
    recipient        TEXT NOT NULL,
    period_key       TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN ('delivered', 'failed', 'skipped')),
    attempts         INTEGER NOT NULL,
    target           TEXT NOT NULL,          -- file path, webhook origin or mail relay (no secrets)
    last_error       TEXT,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (tenant_id, idempotency_key)
);
CREATE INDEX digest_deliveries_by_digest ON digest_deliveries (tenant_id, digest_id, period_key);
