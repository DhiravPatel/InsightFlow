"""Trusted identity contract (ADR-002).

A :class:`UserContext` is built only by host code from its own authenticated session. Nothing
in question text, documents, database values or model output can create or change it
(SEC2-01..03). It is immutable and validated at the boundary.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from insightflow.errors import AuthError

_ID_RE = r"^[A-Za-z0-9_.:@-]{1,128}$"
_ROLE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_ATTR_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")

AttributeValue = str | int | bool


class UserContext(BaseModel):
    """Host-supplied identity for one request. See ADR-002 for field semantics."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    tenant_id: str = Field(pattern=_ID_RE)
    user_id: str = Field(pattern=_ID_RE)
    roles: tuple[str, ...] = ()
    org_unit_ids: tuple[str, ...] = ()
    persona: str | None = None
    attributes: Mapping[str, AttributeValue] = Field(default_factory=dict)
    grants_valid_until: datetime | None = None
    locale: str = "en-IN"
    timezone: str = "UTC"
    can_view_sql: bool = False
    auth_source: Literal["embedded", "jwt", "mcp_local", "cli"] = "embedded"

    @field_validator("roles", "org_unit_ids")
    @classmethod
    def _ids(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if len(v) > 256:
            raise ValueError("at most 256 entries")
        for item in v:
            if not _ROLE_RE.match(item):
                raise ValueError(f"invalid identifier {item!r}")
        # Order-insensitive identity: sorted and de-duplicated so fingerprints are stable.
        return tuple(sorted(set(v)))

    @field_validator("attributes")
    @classmethod
    def _attributes(cls, v: Mapping[str, Any]) -> Mapping[str, AttributeValue]:
        if len(v) > 64:
            raise ValueError("at most 64 attributes")
        clean: dict[str, AttributeValue] = {}
        for key, value in v.items():
            if not isinstance(key, str) or not _ATTR_KEY_RE.match(key):
                raise ValueError(f"invalid attribute name {key!r}")
            if not isinstance(value, str | int | bool):
                raise ValueError(f"attribute {key!r} must be str, int or bool")
            if isinstance(value, str) and len(value) > 256:
                raise ValueError(f"attribute {key!r} is too long")
            clean[key] = value
        return MappingProxyType(dict(sorted(clean.items())))

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown IANA timezone {v!r}") from None
        return v

    @field_validator("locale")
    @classmethod
    def _locale(cls, v: str) -> str:
        if not _LOCALE_RE.match(v):
            raise ValueError(f"invalid BCP 47 locale {v!r}")
        return v

    @field_validator("persona")
    @classmethod
    def _persona(cls, v: str | None) -> str | None:
        if v is not None and not _ROLE_RE.match(v):
            raise ValueError("invalid persona id")
        return v

    @model_validator(mode="after")
    def _grant_tz(self) -> UserContext:
        g = self.grants_valid_until
        if g is not None and g.tzinfo is None:
            raise ValueError("grants_valid_until must be timezone-aware")
        return self

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def is_expired(self, now: datetime | None = None) -> bool:
        if self.grants_valid_until is None:
            return False
        return (now or datetime.now(UTC)) >= self.grants_valid_until

    def require_active(self, now: datetime | None = None) -> None:
        """OH-06: expired time-bound grants fail closed."""
        if self.is_expired(now):
            raise AuthError("access grant has expired", code="IF-AUTH-EXPIRED")

    def safe_summary(self) -> dict[str, object]:
        """Fields safe for logs and audit (no attribute values)."""
        return {
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "roles": list(self.roles),
            "attributes": sorted(self.attributes),
            "auth_source": self.auth_source,
        }


def require_context(ctx: UserContext | None) -> UserContext:
    """Deny when trusted identity is missing (§3 step 4, ``require_trusted_user_context``)."""
    if ctx is None:
        raise AuthError("trusted user context is required", code="IF-AUTH-MISSING-CONTEXT")
    if not isinstance(ctx, UserContext):
        raise AuthError(
            "context must be a UserContext built by the host", code="IF-AUTH-MISSING-CONTEXT"
        )
    return ctx
