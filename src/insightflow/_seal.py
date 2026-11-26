"""Process-local seal binding SQL text to the safety gateway's approval (ADR-008).

The SQL safety gateway (``insightflow.compile.gateway``) signs every statement it approves;
connectors refuse statements whose seal does not verify. The key is random per process and
never leaves memory, so a seal cannot be forged from outside the process or replayed across
processes. This is defence in depth, not a cryptographic trust boundary against code running
inside the same interpreter: its purpose is to make "pass a raw string to a connector"
impossible by accident and conspicuous in review (only the gateway imports :func:`sign`).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Iterable

_KEY = secrets.token_bytes(32)


def _message(dialect: str, sql: str, param_names: Iterable[str]) -> bytes:
    names = ",".join(sorted(param_names))
    return f"{dialect}\x1f{sql}\x1f{names}".encode()


def sign(dialect: str, sql: str, param_names: Iterable[str]) -> str:
    return hmac.new(_KEY, _message(dialect, sql, param_names), hashlib.sha256).hexdigest()


def verify(dialect: str, sql: str, param_names: Iterable[str], seal: str) -> bool:
    return hmac.compare_digest(sign(dialect, sql, param_names), seal)
