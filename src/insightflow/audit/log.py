"""Tamper-evident audit log (IF-SYS-071, ADR-005).

Append-only table (UPDATE/DELETE are blocked by triggers) whose rows form a SHA-256 hash
chain per store: ``hash = sha256(prev_hash || canonical(event))``. :func:`verify` recomputes
the chain and reports the first broken link, so silent edits made outside InsightFlow are
detectable. Payloads are redacted: no customer values, SQL parameters or secrets.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from insightflow.catalog.store import MetadataStore
from insightflow.obs.logging import redact_value

GENESIS = "0" * 64


@dataclass(frozen=True, slots=True)
class AuditEvent:
    tenant_id: str
    actor: str
    action: str
    outcome: str
    request_id: str | None = None
    payload: dict[str, Any] | None = None


def _canonical(seq_fields: dict[str, Any]) -> str:
    return json.dumps(seq_fields, sort_keys=True, separators=(",", ":"), default=str)


class AuditLog:
    def __init__(self, store: MetadataStore) -> None:
        self.store = store

    def append(self, event: AuditEvent) -> str:
        payload = {k: redact_value(k, v) for k, v in (event.payload or {}).items()}
        at = datetime.now(UTC).isoformat(timespec="microseconds")
        with self.store.transaction() as con:
            row = con.execute("SELECT hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
            prev = row[0] if row else GENESIS
            body = {
                "tenant_id": event.tenant_id,
                "at": at,
                "actor": event.actor,
                "action": event.action,
                "outcome": event.outcome,
                "request_id": event.request_id,
                "payload": payload,
            }
            digest = hashlib.sha256((prev + _canonical(body)).encode()).hexdigest()
            con.execute(
                "INSERT INTO audit_events (tenant_id, at, actor, action, outcome, request_id, "
                "payload_json, prev_hash, hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event.tenant_id,
                    at,
                    event.actor,
                    event.action,
                    event.outcome,
                    event.request_id,
                    _canonical(payload),
                    prev,
                    digest,
                ),
            )
        return digest

    def verify(self) -> tuple[bool, int | None]:
        """(chain intact, first bad seq)."""
        prev = GENESIS
        for seq, tenant, at, actor, action, outcome, req, payload, p_hash, h in self.store.query(
            "SELECT seq, tenant_id, at, actor, action, outcome, request_id, payload_json, "
            "prev_hash, hash FROM audit_events ORDER BY seq"
        ):
            body = {
                "tenant_id": tenant,
                "at": at,
                "actor": actor,
                "action": action,
                "outcome": outcome,
                "request_id": req,
                "payload": json.loads(payload),
            }
            expected = hashlib.sha256((prev + _canonical(body)).encode()).hexdigest()
            if p_hash != prev or h != expected:
                return False, int(seq)
            prev = h
        return True, None

    def events(self, tenant_id: str, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.store.query(
            "SELECT seq, at, actor, action, outcome, request_id, payload_json FROM audit_events "
            "WHERE tenant_id = ? ORDER BY seq DESC LIMIT ?",
            (tenant_id, limit),
        )
        return [
            {
                "seq": r[0],
                "at": r[1],
                "actor": r[2],
                "action": r[3],
                "outcome": r[4],
                "request_id": r[5],
                "payload": json.loads(r[6]),
            }
            for r in rows
        ]
