"""Sidecar context tokens (ADR-048): HS256 only, short-lived, identity from the token only."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from insightflow import UserContext
from insightflow.errors import AuthError
from insightflow.integrations.tokens import sign_context_token, verify_context_token

SECRET = b"k" * 32
OLD = b"o" * 40
NOW = 1_800_000_000.0
DROP = object()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _forge(header: dict[str, Any], claims: dict[str, Any], secret: bytes = SECRET) -> str:
    signing = _b64(json.dumps(header).encode()) + "." + _b64(json.dumps(claims).encode())
    sig = hmac.new(secret, signing.encode(), hashlib.sha256).digest()
    return signing + "." + _b64(sig)


def _claims(**kw: Any) -> dict[str, Any]:
    base = {
        "sub": "mgr.south",
        "tenant_id": "acme",
        "roles": ["area_manager"],
        "iat": int(NOW),
        "exp": int(NOW) + 300,
        "aud": "insightflow-sidecar",
    }
    base.update(kw)
    return {k: v for k, v in base.items() if v is not DROP}


def _code(token: str, **kw: Any) -> str:
    with pytest.raises(AuthError) as exc:
        verify_context_token(token, [SECRET], now=kw.pop("now", NOW), **kw)
    return exc.value.code


def test_round_trip_builds_a_jwt_context() -> None:
    ctx = UserContext(
        tenant_id="acme",
        user_id="mgr.south",
        roles=("area_manager", "staff"),
        org_unit_ids=("south",),
        attributes={"region": "south", "level": 3, "pilot": True},
        timezone="Asia/Kolkata",
        locale="hi-IN",
        persona="manager",
        can_view_sql=False,
        grants_valid_until=datetime(2027, 1, 1, tzinfo=UTC),
    )
    out = verify_context_token(sign_context_token(ctx, SECRET, now=NOW), [SECRET], now=NOW)
    assert out.auth_source == "jwt"
    for field in UserContext.model_fields:
        if field != "auth_source":
            assert getattr(out, field) == getattr(ctx, field), field


def test_rotation_accepts_the_previous_secret() -> None:
    token = sign_context_token(_claims(), OLD, now=NOW)
    assert verify_context_token(token, [SECRET, OLD], now=NOW).user_id == "mgr.south"
    assert _code(token) == "IF-AUTH-TOKEN-SIGNATURE"


@pytest.mark.parametrize("alg", ["none", "HS512", "RS256", "ES256", "hs256", None])
def test_only_hs256(alg: str | None) -> None:
    header: dict[str, Any] = {"typ": "JWT"}
    if alg is not None:
        header["alg"] = alg
    assert _code(_forge(header, _claims())) == "IF-AUTH-TOKEN-ALG"


def test_unsigned_token_rejected() -> None:
    token = _forge({"alg": "none"}, _claims()).rsplit(".", 1)[0] + "."
    assert _code(token) in ("IF-AUTH-TOKEN-ALG", "IF-AUTH-TOKEN-MALFORMED")


@pytest.mark.parametrize("extra", [{"jku": "http://x.invalid/k"}, {"jwk": {}}, {"x5u": "u"}])
def test_key_fetching_headers_rejected(extra: dict[str, Any]) -> None:
    assert _code(_forge({"alg": "HS256", **extra}, _claims())) == "IF-AUTH-TOKEN-ALG"


def test_tampered_payload_rejected() -> None:
    token = sign_context_token(_claims(), SECRET, now=NOW)
    h, _p, s = token.split(".")
    evil = _b64(json.dumps(_claims(roles=["governance"])).encode())
    assert _code(f"{h}.{evil}.{s}") == "IF-AUTH-TOKEN-SIGNATURE"


@pytest.mark.parametrize(
    ("claims", "code"),
    [
        (_claims(exp=int(NOW) - 31), "IF-AUTH-TOKEN-EXPIRED"),
        (_claims(iat=int(NOW) + 120, exp=int(NOW) + 300), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(exp=int(NOW) + 3600), "IF-AUTH-TOKEN-TTL"),
        (_claims(aud="someone-else"), "IF-AUTH-TOKEN-AUDIENCE"),
        (_claims(aud=DROP), "IF-AUTH-TOKEN-AUDIENCE"),
        (_claims(nbf=int(NOW) + 120), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(admin=True), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(exp="soon"), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(exp=True), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(tenant_id=DROP), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(sub=DROP), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(sub="bad user id with spaces"), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(roles="area_manager"), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(org_unit_ids="south"), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(attributes=[["region", "south"]]), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(timezone="Mars/Olympus"), "IF-AUTH-TOKEN-CLAIMS"),
        (_claims(grants_valid_until="2027"), "IF-AUTH-TOKEN-CLAIMS"),
    ],
)
def test_claim_rules(claims: dict[str, Any], code: str) -> None:
    assert _code(_forge({"alg": "HS256", "typ": "JWT"}, claims)) == code


def test_leeway_tolerates_small_skew() -> None:
    token = _forge({"alg": "HS256"}, _claims(exp=int(NOW) - 10))
    assert verify_context_token(token, [SECRET], now=NOW).tenant_id == "acme"


def test_can_view_sql_must_be_literally_true() -> None:
    token = _forge({"alg": "HS256"}, _claims(can_view_sql="yes"))
    assert verify_context_token(token, [SECRET], now=NOW).can_view_sql is False


@pytest.mark.parametrize("token", ["", "a.b", "a.b.c.d", "!!!.###.$$$", "x" * 9000])
def test_malformed(token: str) -> None:
    assert _code(token) == "IF-AUTH-TOKEN-MALFORMED"


def test_weak_or_missing_secret() -> None:
    with pytest.raises(AuthError) as exc:
        sign_context_token(_claims(), b"short", now=NOW)
    assert exc.value.code == "IF-AUTH-WEAK-SECRET"
    with pytest.raises(AuthError) as exc:
        verify_context_token("a.b.c", [], now=NOW)
    assert exc.value.code == "IF-AUTH-NO-SECRET"


def test_error_messages_never_echo_the_token() -> None:
    token = sign_context_token(_claims(roles=["topsecretrole"]), OLD, now=NOW)
    with pytest.raises(AuthError) as exc:
        verify_context_token(token, [SECRET], now=NOW)
    assert "topsecretrole" not in str(exc.value) and token not in str(exc.value)


@settings(max_examples=300, deadline=None)
@given(st.integers(min_value=0), st.integers(min_value=0, max_value=7))
def test_any_bit_flip_is_rejected(pos: int, bit: int) -> None:
    token = sign_context_token(_claims(), SECRET, now=NOW).encode()
    i = pos % len(token)
    flipped = bytearray(token)
    flipped[i] ^= 1 << bit
    try:
        text = flipped.decode("ascii")
    except UnicodeDecodeError:
        return
    if text == token.decode():
        return
    try:
        ctx = verify_context_token(text, [SECRET], now=NOW)
    except AuthError:
        return
    # base64url padding bits can flip without changing the decoded bytes; such a token is
    # the same signed token, so it must carry exactly the signed identity.
    assert (ctx.user_id, ctx.tenant_id, ctx.roles) == ("mgr.south", "acme", ("area_manager",))
