"""Signed context tokens for sidecar mode (XIII.2 step 7, ADR-048).

The host backend authenticates its own user, then signs that user's identity into a short-
lived token and sends it as ``Authorization: Bearer <token>``. The sidecar trusts *only* the
token: nothing in the request body can set tenant, roles or scope (SEC2-01..03).

The format is a compact JWS (JWT) with exactly one algorithm, HS256, implemented on the
standard library (``hmac`` + ``hashlib``) so the sidecar adds no dependency. Deliberately not
supported: ``alg: none``, asymmetric algorithms, ``jku``/``x5u``/``jwk`` headers (no key is
ever fetched), nested or encrypted tokens. Rules:

* header ``alg`` must be ``HS256``; ``typ``, when present, must be ``JWT``; ``kid`` optional;
* ``exp``, ``iat`` and ``sub`` (user id) and ``tenant_id`` are required; ``aud`` must match;
* the token lifetime ``exp - iat`` may not exceed ``max_ttl_s`` (default 15 minutes);
* clock skew of ``leeway_s`` (default 30 s) is tolerated on ``exp``, ``nbf`` and ``iat``;
* signatures are compared in constant time against every configured secret, which allows
  rotation (current + previous) without a ``kid`` lookup;
* secrets must be at least 32 bytes.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from insightflow.context.user_context import UserContext
from insightflow.errors import AuthError

AUDIENCE = "insightflow-sidecar"
MAX_TOKEN_BYTES = 8192
MIN_SECRET_BYTES = 32
_CLAIMS = {
    "sub",
    "tenant_id",
    "roles",
    "org_unit_ids",
    "persona",
    "attributes",
    "locale",
    "timezone",
    "can_view_sql",
    "grants_valid_until",
    "exp",
    "iat",
    "nbf",
    "aud",
    "iss",
    "jti",
}


_B64_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    if not text or any(c not in _B64_ALPHABET for c in text):
        raise AuthError("malformed context token", code="IF-AUTH-TOKEN-MALFORMED")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise AuthError("malformed context token", code="IF-AUTH-TOKEN-MALFORMED") from None


def check_secret(secret: bytes) -> bytes:
    if len(secret) < MIN_SECRET_BYTES:
        raise AuthError(
            f"sidecar secret must be at least {MIN_SECRET_BYTES} bytes",
            code="IF-AUTH-WEAK-SECRET",
        )
    return secret


def sign_context_token(
    ctx: UserContext | Mapping[str, Any],
    secret: bytes,
    *,
    ttl_s: int = 300,
    audience: str = AUDIENCE,
    now: float | None = None,
    kid: str | None = None,
) -> str:
    """Sign a context token (Python hosts and tests; Node hosts use ``@insightflow/sdk``)."""
    check_secret(secret)
    if isinstance(ctx, UserContext):
        claims: dict[str, Any] = {
            "sub": ctx.user_id,
            "tenant_id": ctx.tenant_id,
            "roles": list(ctx.roles),
            "org_unit_ids": list(ctx.org_unit_ids),
            "attributes": dict(ctx.attributes),
            "locale": ctx.locale,
            "timezone": ctx.timezone,
            "can_view_sql": ctx.can_view_sql,
        }
        if ctx.persona is not None:
            claims["persona"] = ctx.persona
        if ctx.grants_valid_until is not None:
            claims["grants_valid_until"] = int(ctx.grants_valid_until.timestamp())
    else:
        claims = dict(ctx)
    t = int(now if now is not None else time.time())
    claims.update({"iat": t, "exp": t + ttl_s, "aud": audience})
    header: dict[str, str] = {"alg": "HS256", "typ": "JWT"}
    if kid is not None:
        header["kid"] = kid
    signing = (
        _b64e(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64e(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
    )
    sig = hmac.new(secret, signing.encode("ascii"), hashlib.sha256).digest()
    return signing + "." + _b64e(sig)


def verify_context_token(
    token: str,
    secrets: Sequence[bytes],
    *,
    audience: str = AUDIENCE,
    now: float | None = None,
    leeway_s: int = 30,
    max_ttl_s: int = 900,
) -> UserContext:
    """Verify ``token`` and build the trusted :class:`UserContext` (``auth_source="jwt"``).

    Every failure raises :class:`AuthError` with a stable code; the message never echoes
    token content."""
    if not secrets:
        raise AuthError("no sidecar secret configured", code="IF-AUTH-NO-SECRET")
    if not token or len(token) > MAX_TOKEN_BYTES:
        raise AuthError("missing or oversized context token", code="IF-AUTH-TOKEN-MALFORMED")
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError("malformed context token", code="IF-AUTH-TOKEN-MALFORMED")
    try:
        header = json.loads(_b64d(parts[0]))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise AuthError("malformed context token", code="IF-AUTH-TOKEN-MALFORMED") from None
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise AuthError("unsupported token algorithm", code="IF-AUTH-TOKEN-ALG")
    if header.get("typ", "JWT") != "JWT" or set(header) - {"alg", "typ", "kid"}:
        raise AuthError("unsupported token header", code="IF-AUTH-TOKEN-ALG")
    signature = _b64d(parts[2])
    signing = (parts[0] + "." + parts[1]).encode("ascii")
    ok = False
    for secret in secrets:
        expected = hmac.new(check_secret(secret), signing, hashlib.sha256).digest()
        ok |= hmac.compare_digest(expected, signature)
    if not ok:
        raise AuthError("invalid context token signature", code="IF-AUTH-TOKEN-SIGNATURE")
    try:
        claims = json.loads(_b64d(parts[1]))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise AuthError("malformed context token", code="IF-AUTH-TOKEN-MALFORMED") from None
    if not isinstance(claims, dict):
        raise AuthError("malformed context token", code="IF-AUTH-TOKEN-MALFORMED")
    unknown = set(claims) - _CLAIMS
    if unknown:
        raise AuthError("context token has unknown claims", code="IF-AUTH-TOKEN-CLAIMS")
    t = now if now is not None else time.time()
    exp, iat = claims.get("exp"), claims.get("iat")
    if (
        not isinstance(exp, int)
        or not isinstance(iat, int)
        or isinstance(exp, bool)
        or isinstance(iat, bool)
    ):
        raise AuthError("context token needs integer exp and iat", code="IF-AUTH-TOKEN-CLAIMS")
    if t > exp + leeway_s:
        raise AuthError("context token has expired", code="IF-AUTH-TOKEN-EXPIRED")
    if iat > t + leeway_s:
        raise AuthError("context token is issued in the future", code="IF-AUTH-TOKEN-CLAIMS")
    if exp - iat > max_ttl_s:
        raise AuthError("context token lifetime is too long", code="IF-AUTH-TOKEN-TTL")
    nbf = claims.get("nbf")
    if nbf is not None and (not isinstance(nbf, int) or t + leeway_s < nbf):
        raise AuthError("context token is not valid yet", code="IF-AUTH-TOKEN-CLAIMS")
    aud = claims.get("aud")
    if aud != audience and not (isinstance(aud, list) and audience in aud):
        raise AuthError("context token audience mismatch", code="IF-AUTH-TOKEN-AUDIENCE")
    gvu = claims.get("grants_valid_until")
    if gvu is not None and (not isinstance(gvu, int) or isinstance(gvu, bool)):
        raise AuthError("grants_valid_until must be epoch seconds", code="IF-AUTH-TOKEN-CLAIMS")
    for name, kind in (("roles", list), ("org_unit_ids", list), ("attributes", dict)):
        if not isinstance(claims.get(name, kind()), kind):
            raise AuthError(f"{name} has the wrong type", code="IF-AUTH-TOKEN-CLAIMS")
    try:
        ctx = UserContext(
            tenant_id=claims.get("tenant_id"),
            user_id=claims.get("sub"),
            roles=tuple(claims.get("roles", ())),
            org_unit_ids=tuple(claims.get("org_unit_ids", ())),
            persona=claims.get("persona"),
            attributes=claims.get("attributes", {}),
            locale=claims.get("locale", "en-IN"),
            timezone=claims.get("timezone", "UTC"),
            can_view_sql=claims.get("can_view_sql", False) is True,
            grants_valid_until=None if gvu is None else datetime.fromtimestamp(gvu, UTC),
            auth_source="jwt",
        )
    except (ValidationError, TypeError, ValueError):
        raise AuthError("context token claims are invalid", code="IF-AUTH-TOKEN-CLAIMS") from None
    return ctx
