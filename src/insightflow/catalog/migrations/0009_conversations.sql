-- ADR-061: conversation state for follow-up questions (IF-SYS-031, privacy.persist_conversations).
-- One row per (tenant, user, conversation): the last answered IR only, never question text or
-- result data. Bound to the policy fingerprint and semantic-model version it was answered
-- under; a different principal, policy or model never resumes it.
CREATE TABLE conversation_turns (
    tenant_id           TEXT NOT NULL,
    user_id             TEXT NOT NULL,
    conversation_id     TEXT NOT NULL,
    policy_fingerprint  TEXT NOT NULL,
    model_version       TEXT NOT NULL,
    ir_json             TEXT NOT NULL,
    turns               INTEGER NOT NULL DEFAULT 1,
    updated_at          REAL NOT NULL,              -- unix seconds (expiry)
    PRIMARY KEY (tenant_id, user_id, conversation_id)
);

CREATE INDEX conversation_turns_by_age ON conversation_turns (updated_at);
CREATE INDEX conversation_turns_by_user ON conversation_turns (tenant_id, user_id, updated_at);
