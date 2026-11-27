"""Conversation state for follow-up questions (v1 §31, Part XIX P34).

Holds only the last answered IR document per conversation, keyed by tenant, user and the
host's conversation id, and bound to the policy fingerprint it was answered under: a different
principal, tenant or policy never sees it (it is simply absent). In memory, bounded (LRU) and
expiring; a host running several processes needs sticky sessions for follow-ups to resolve.
"""

from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

from insightflow.errors import InsightFlowError
from insightflow.ir.document import IRDocument

_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class ConversationError(InsightFlowError):
    code = "IF-CONVERSATION-ID"


@dataclass(frozen=True, slots=True)
class _Turn:
    document: IRDocument
    policy_fingerprint: str
    at: float


class ConversationStore:
    def __init__(self, *, max_conversations: int = 10_000, ttl_s: float = 1800.0) -> None:
        self.max = max_conversations
        self.ttl = ttl_s
        self._lock = threading.Lock()
        self._turns: OrderedDict[tuple[str, str, str], _Turn] = OrderedDict()

    @staticmethod
    def check_id(conversation_id: str) -> str:
        if not isinstance(conversation_id, str) or not _ID.match(conversation_id):
            raise ConversationError(
                "conversation_id must be 1-128 characters of letters, digits, _ . : -"
            )
        return conversation_id

    def get(
        self, tenant: str, user: str, conversation_id: str, policy_fingerprint: str
    ) -> IRDocument | None:
        key = (tenant, user, self.check_id(conversation_id))
        with self._lock:
            turn = self._turns.get(key)
            if turn is None:
                return None
            if time.monotonic() - turn.at > self.ttl:
                del self._turns[key]
                return None
            if turn.policy_fingerprint != policy_fingerprint:
                return None  # permissions changed since: start afresh
            self._turns.move_to_end(key)
            return turn.document

    def put(
        self,
        tenant: str,
        user: str,
        conversation_id: str,
        document: IRDocument,
        policy_fingerprint: str,
    ) -> None:
        key = (tenant, user, self.check_id(conversation_id))
        with self._lock:
            self._turns[key] = _Turn(document, policy_fingerprint, time.monotonic())
            self._turns.move_to_end(key)
            while len(self._turns) > self.max:
                self._turns.popitem(last=False)

    def forget(self, tenant: str, user: str, conversation_id: str) -> None:
        with self._lock:
            self._turns.pop((tenant, user, conversation_id), None)
