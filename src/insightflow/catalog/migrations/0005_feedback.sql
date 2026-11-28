-- ADR-048: answer feedback from the UI kit (UI-01). Comments are free text and may hold
-- personal data, so they live here (erasable per user) and never in the append-only audit
-- chain, which records only the rating, reason code and request id.
CREATE TABLE answer_feedback (
    tenant_id   TEXT NOT NULL,
    request_id  TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    rating      TEXT NOT NULL CHECK (rating IN ('up', 'down')),
    reason      TEXT,
    comment     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (tenant_id, request_id, user_id)
);
CREATE INDEX answer_feedback_recent ON answer_feedback (tenant_id, created_at);
