"""Conversation state for follow-up questions (IF-SYS-031, v1 §31, Part XIX P34).

Holds only the last answered IR document per conversation, keyed by tenant, user and the
host's conversation id. A turn is resumed only by the same tenant and user, under the same
policy fingerprint and the same semantic-model version it was answered under; otherwise it is
simply absent and the question is read on its own. Nothing else is kept: no question text, no
result rows.

Two stores share one interface:

* :class:`ConversationStore` - in memory, bounded (LRU) and expiring. Used when
  ``privacy.persist_conversations`` is false, and by tests.
* :class:`PersistentConversationStore` - the local metadata store (SQLite, migration 0009).
  Follow-ups survive a restart and work across sidecar workers sharing ``catalog.db``.
  Expired turns are purged on write and by :meth:`purge`; each user keeps at most
  ``max_per_user`` conversations and the store at most ``max_total``.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from insightflow.errors import InsightFlowError
from insightflow.ir.document import IRDocument, parse_document

if TYPE_CHECKING:
    from insightflow.catalog.store import MetadataStore

_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class ConversationError(InsightFlowError):
    code = "IF-CONVERSATION-ID"


def check_id(conversation_id: str) -> str:
    if not isinstance(conversation_id, str) or not _ID.match(conversation_id):
        raise ConversationError(
            "conversation_id must be 1-128 characters of letters, digits, _ . : -"
        )
    return conversation_id


class Conversations(Protocol):
    def get(
        self,
        tenant: str,
        user: str,
        conversation_id: str,
        policy_fingerprint: str,
        model_version: str = "",
    ) -> IRDocument | None: ...

    def put(
        self,
        tenant: str,
        user: str,
        conversation_id: str,
        document: IRDocument,
        policy_fingerprint: str,
        model_version: str = "",
    ) -> None: ...

    def forget(self, tenant: str, user: str, conversation_id: str | None = None) -> int: ...

    def purge(self) -> int: ...


@dataclass(frozen=True, slots=True)
class _Turn:
    document: IRDocument
    policy_fingerprint: str
    model_version: str
    at: float


class ConversationStore:
    """In memory, bounded and expiring (``persist_conversations: false``)."""

    def __init__(
        self, *, max_conversations: int = 10_000, ttl_s: float = 1800.0, max_per_user: int = 50
    ) -> None:
        self.max = max_conversations
        self.ttl = ttl_s
        self.max_per_user = max_per_user
        self._lock = threading.Lock()
        self._turns: OrderedDict[tuple[str, str, str], _Turn] = OrderedDict()

    check_id = staticmethod(check_id)

    def get(
        self,
        tenant: str,
        user: str,
        conversation_id: str,
        policy_fingerprint: str,
        model_version: str = "",
    ) -> IRDocument | None:
        key = (tenant, user, check_id(conversation_id))
        with self._lock:
            turn = self._turns.get(key)
            if turn is None:
                return None
            if time.monotonic() - turn.at > self.ttl:
                del self._turns[key]
                return None
            if turn.policy_fingerprint != policy_fingerprint or turn.model_version != model_version:
                return None  # permissions or definitions changed since: start afresh
            self._turns.move_to_end(key)
            return turn.document

    def put(
        self,
        tenant: str,
        user: str,
        conversation_id: str,
        document: IRDocument,
        policy_fingerprint: str,
        model_version: str = "",
    ) -> None:
        key = (tenant, user, check_id(conversation_id))
        with self._lock:
            self._turns[key] = _Turn(document, policy_fingerprint, model_version, time.monotonic())
            self._turns.move_to_end(key)
            mine = [k for k in self._turns if k[:2] == (tenant, user)]
            for k in mine[: max(0, len(mine) - self.max_per_user)]:
                del self._turns[k]  # oldest of this user's conversations first
            while len(self._turns) > self.max:
                self._turns.popitem(last=False)

    def forget(self, tenant: str, user: str, conversation_id: str | None = None) -> int:
        with self._lock:
            keys = [
                k
                for k in self._turns
                if k[:2] == (tenant, user) and (conversation_id is None or k[2] == conversation_id)
            ]
            for k in keys:
                del self._turns[k]
            return len(keys)

    def purge(self) -> int:
        now = time.monotonic()
        with self._lock:
            old = [k for k, t in self._turns.items() if now - t.at > self.ttl]
            for k in old:
                del self._turns[k]
            return len(old)


class PersistentConversationStore:
    """The local metadata store (``persist_conversations: true``, ZC-06: local SQLite only)."""

    def __init__(
        self,
        store: MetadataStore,
        *,
        ttl_s: float = 1800.0,
        max_per_user: int = 50,
        max_total: int = 10_000,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.store = store
        self.ttl = ttl_s
        self.max_per_user = max_per_user
        self.max = max_total
        self._now = clock or time.time

    check_id = staticmethod(check_id)

    def get(
        self,
        tenant: str,
        user: str,
        conversation_id: str,
        policy_fingerprint: str,
        model_version: str = "",
    ) -> IRDocument | None:
        cid = check_id(conversation_id)
        rows = self.store.query(
            "SELECT policy_fingerprint, model_version, ir_json, updated_at FROM conversation_turns "
            "WHERE tenant_id = ? AND user_id = ? AND conversation_id = ?",
            (tenant, user, cid),
        )
        if not rows:
            return None
        fp, mv, ir_json, at = rows[0]
        if self._now() - float(at) > self.ttl:
            self.forget(tenant, user, cid)
            return None
        if fp != policy_fingerprint or mv != model_version:
            return None
        try:  # stored IR is re-validated against the closed schema before reuse
            return parse_document(ir_json)
        except InsightFlowError:
            self.forget(tenant, user, cid)
            return None

    def put(
        self,
        tenant: str,
        user: str,
        conversation_id: str,
        document: IRDocument,
        policy_fingerprint: str,
        model_version: str = "",
    ) -> None:
        cid = check_id(conversation_id)
        now = self._now()
        body = json.dumps(document.model_dump(mode="json"), sort_keys=True)
        with self.store.transaction() as con:
            con.execute(
                "INSERT INTO conversation_turns VALUES (?, ?, ?, ?, ?, ?, 1, ?) "
                "ON CONFLICT (tenant_id, user_id, conversation_id) DO UPDATE SET "
                "policy_fingerprint = excluded.policy_fingerprint, "
                "model_version = excluded.model_version, ir_json = excluded.ir_json, "
                "turns = conversation_turns.turns + 1, updated_at = excluded.updated_at",
                (tenant, user, cid, policy_fingerprint, model_version, body, now),
            )
            con.execute("DELETE FROM conversation_turns WHERE updated_at < ?", (now - self.ttl,))
            con.execute(  # this user's oldest conversations beyond the cap
                "DELETE FROM conversation_turns WHERE tenant_id = ? AND user_id = ? AND "
                "conversation_id NOT IN (SELECT conversation_id FROM conversation_turns "
                "WHERE tenant_id = ? AND user_id = ? ORDER BY updated_at DESC LIMIT ?)",
                (tenant, user, tenant, user, self.max_per_user),
            )
            con.execute(  # the store's oldest conversations beyond the total cap
                "DELETE FROM conversation_turns WHERE rowid IN (SELECT rowid FROM "
                "conversation_turns ORDER BY updated_at DESC LIMIT -1 OFFSET ?)",
                (self.max,),
            )

    def forget(self, tenant: str, user: str, conversation_id: str | None = None) -> int:
        with self.store.transaction() as con:
            if conversation_id is None:
                cur = con.execute(
                    "DELETE FROM conversation_turns WHERE tenant_id = ? AND user_id = ?",
                    (tenant, user),
                )
            else:
                cur = con.execute(
                    "DELETE FROM conversation_turns WHERE tenant_id = ? AND user_id = ? "
                    "AND conversation_id = ?",
                    (tenant, user, conversation_id),
                )
            return int(cur.rowcount or 0)

    def purge(self) -> int:
        with self.store.transaction() as con:
            cur = con.execute(
                "DELETE FROM conversation_turns WHERE updated_at < ?", (self._now() - self.ttl,)
            )
            return int(cur.rowcount or 0)

    def count(self, tenant: str | None = None) -> int:
        rows = (
            self.store.query(
                "SELECT count(*) FROM conversation_turns WHERE tenant_id = ?", (tenant,)
            )
            if tenant is not None
            else self.store.query("SELECT count(*) FROM conversation_turns")
        )
        return int(rows[0][0])
