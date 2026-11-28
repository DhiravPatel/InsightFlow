-- ADR-051: feedback-to-fix loop (IF-SYS-118, ACC-M18..M20, SEC2-14).
-- Feedback now carries the provenance of the answer it rates (V01).
ALTER TABLE answer_feedback ADD COLUMN question TEXT NOT NULL DEFAULT '';
ALTER TABLE answer_feedback ADD COLUMN route TEXT NOT NULL DEFAULT '';
ALTER TABLE answer_feedback ADD COLUMN ir_shape TEXT NOT NULL DEFAULT '';
ALTER TABLE answer_feedback ADD COLUMN ir_hash TEXT;
ALTER TABLE answer_feedback ADD COLUMN metric_ids TEXT NOT NULL DEFAULT '[]';
ALTER TABLE answer_feedback ADD COLUMN corrected TEXT NOT NULL DEFAULT '';
-- The asker's identity (roles, org units, timezone), so a fix's golden case is asked as them.
ALTER TABLE answer_feedback ADD COLUMN principal_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE answer_feedback ADD COLUMN triaged_fix TEXT;   -- fix id that addressed it

-- Fix proposals (V03). Never activated without an owner's approval and a clean replay (V04).
CREATE TABLE fix_proposals (
    tenant_id     TEXT NOT NULL,
    fix_id        TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN
                    ('synonym', 'value_alias', 'verified_query', 'metric_version', 'clarification_rule')),
    payload_json  TEXT NOT NULL,
    case_id       TEXT NOT NULL,          -- the golden case this fix is judged by
    cluster_key   TEXT,
    proposed_by   TEXT NOT NULL,
    proposed_at   TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('proposed', 'active', 'blocked', 'rejected')),
    reviewed_by   TEXT,
    reviewed_at   TEXT,
    replay_json   TEXT,
    PRIMARY KEY (tenant_id, fix_id)
);

-- The adopter corpus: golden cases replayed before any fix activates and on drift runs.
CREATE TABLE corpus_cases (
    tenant_id      TEXT NOT NULL,
    case_id        TEXT NOT NULL,
    question       TEXT NOT NULL,
    principal_json TEXT NOT NULL,         -- the identity the case is asked as
    expect_json    TEXT NOT NULL,
    source         TEXT NOT NULL,         -- 'fix:<id>' or 'manual'
    added_by       TEXT NOT NULL,
    added_at       TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate', 'active', 'quarantined')),
    PRIMARY KEY (tenant_id, case_id)
);

CREATE TABLE replay_runs (
    tenant_id    TEXT NOT NULL,
    run_id       TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('fix', 'drift')),
    created_at   TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    PRIMARY KEY (tenant_id, run_id)
);
CREATE INDEX replay_runs_recent ON replay_runs (tenant_id, kind, created_at);

-- Schema-change impact (ACC-M20): affected items stay quarantined until re-validated.
CREATE TABLE quarantine (
    tenant_id   TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('metric', 'verified_query', 'case')),
    item_id     TEXT NOT NULL,
    reason      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (tenant_id, kind, item_id)
);
