"""ADR-002 identity contract: UserContext, personas (P-00..P-02, IF-SYS-108-V01/V04), OH-06."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from insightflow.context import UserContext, require_context, resolve_persona
from insightflow.errors import AuthError


def ctx(**kw: object) -> UserContext:
    base: dict[str, object] = {"tenant_id": "acme", "user_id": "u-1"}
    base.update(kw)
    return UserContext(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tenant_id", ""),
        ("tenant_id", "acme corp"),
        ("tenant_id", "x" * 129),
        ("user_id", "u;drop"),
        ("timezone", "Mars/Olympus"),
        ("locale", "english please"),
        ("roles", ("ok", "bad role")),
        ("attributes", {"Bad-Key": "x"}),
        ("attributes", {"region": ["south"]}),
        ("grants_valid_until", datetime(2030, 1, 1)),  # naive datetime
    ],
)
def test_invalid_identity_is_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        ctx(**{field: value})


def test_context_is_immutable_and_normalized() -> None:
    c = ctx(roles=("b", "a", "a"), attributes={"z": 1, "a": "x"})
    assert c.roles == ("a", "b")
    assert list(c.attributes) == ["a", "z"]
    with pytest.raises(ValidationError):
        c.tenant_id = "other"  # type: ignore[misc]
    with pytest.raises(TypeError):
        c.attributes["a"] = "y"  # type: ignore[index]


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        ctx(is_admin=True)


def test_safe_summary_excludes_attribute_values() -> None:
    s = ctx(attributes={"salary_band": "secret-7"}).safe_summary()
    assert "secret-7" not in repr(s)
    assert s["attributes"] == ["salary_band"]


def test_missing_context_denies() -> None:
    with pytest.raises(AuthError) as e:
        require_context(None)
    assert e.value.code == "IF-AUTH-MISSING-CONTEXT"
    with pytest.raises(AuthError):
        require_context({"tenant_id": "acme"})  # type: ignore[arg-type]


def test_expired_grant_fails_closed() -> None:
    now = datetime(2026, 11, 1, tzinfo=UTC)
    c = ctx(grants_valid_until=now - timedelta(seconds=1))
    with pytest.raises(AuthError) as e:
        c.require_active(now)
    assert e.value.code == "IF-AUTH-EXPIRED"
    ctx(grants_valid_until=now + timedelta(hours=1)).require_active(now)


ROLE_MAP = {"cashier": "frontline", "store_mgr": "team_lead", "area_mgr": "manager",
            "cfo": "finance", "ceo": "founder"}  # fmt: skip


def test_unknown_roles_get_frontline_defaults() -> None:
    r = resolve_persona(ctx(roles=("intern",)), ROLE_MAP)  # type: ignore[arg-type]
    assert (r.persona, r.source) == ("frontline", "unknown_role_default")


def test_narrowest_granted_persona_wins() -> None:
    r = resolve_persona(ctx(roles=("ceo", "store_mgr")), ROLE_MAP)  # type: ignore[arg-type]
    assert r.persona == "team_lead"
    assert r.granted == ("team_lead", "founder")


def test_requested_persona_must_be_granted() -> None:
    granted = ctx(roles=("ceo", "store_mgr"), persona="founder")
    assert resolve_persona(granted, ROLE_MAP).persona == "founder"  # type: ignore[arg-type]
    with pytest.raises(AuthError) as e:
        resolve_persona(ctx(roles=("cashier",), persona="founder"), ROLE_MAP)  # type: ignore[arg-type]
    assert e.value.code == "IF-AUTH-PERSONA-NOT-GRANTED"
