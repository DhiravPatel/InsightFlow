"""Policy file schema (ADR-017): grants, row scope and the org hierarchy (Part X).

A policy file is owner-authored YAML. Everything is deny-by-default: a principal sees only
metrics and dimensions some grant gives to one of their roles, and only rows inside their org
scope unless a grant explicitly declares ``row_scope: all``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ID = r"^[A-Za-z0-9_.:@-]{1,128}$"
KeyValue = str | int


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Grant(_Strict):
    roles: tuple[str, ...] = Field(min_length=1)
    #: Metric ids or ["*"].
    metrics: tuple[str, ...] = ()
    #: Dimension ids or ["*"]; ``exclude_dimensions`` removes from that set.
    dimensions: tuple[str, ...] = ()
    exclude_dimensions: tuple[str, ...] = ()
    can_view_sql: bool = False
    #: ``hierarchy`` (default) scopes rows by org membership; ``all`` is unscoped.
    row_scope: Literal["hierarchy", "all"] = "hierarchy"
    #: Document collections readable through RAG (IX.8.3) or ["*"]. Documents may further
    #: restrict themselves to roles and org units (checked in the retrieval query).
    collections: tuple[str, ...] = ()
    #: Physical tables readable by constrained text-to-SQL (IX.8.2) or ["*"]; columns of PII
    #: dimensions are never readable there.
    tables: tuple[str, ...] = ()
    #: SEC2-10: exporting an answer's rows is a separate permission from viewing them.
    can_export: bool = False
    #: Row cap per export for this grant (default: security.default_max_export_rows).
    max_export_rows: int | None = Field(default=None, ge=1, le=1_000_000)


class Binding(_Strict):
    """Org units of ``unit_type`` carry data keys for ``dimension`` (X.3 bindings)."""

    unit_type: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    dimension: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")


class OrgUnit(_Strict):
    id: str = Field(pattern=ID)
    parent: str | None = Field(default=None, pattern=ID)
    type: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    name: str = ""
    #: Data keys per bound dimension, e.g. {outlet: [3]}.
    keys: dict[str, tuple[KeyValue, ...]] = Field(default_factory=dict)


class Membership(_Strict):
    user: str = Field(pattern=ID)
    unit: str = Field(pattern=ID)
    role: str = Field(pattern=ID)
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    @model_validator(mode="after")
    def _window(self) -> Membership:
        for v in (self.valid_from, self.valid_until):
            if v is not None and v.tzinfo is None:
                raise ValueError("membership validity bounds must be timezone-aware")
        if self.valid_from and self.valid_until and self.valid_from >= self.valid_until:
            raise ValueError("valid_from must be before valid_until")
        return self


class OrgModel(_Strict):
    unit_types: tuple[str, ...] = ()
    #: Membership roles that scope to the whole subtree (OH-01); others scope to own unit.
    scoping_roles: tuple[str, ...] = ("manager",)
    bindings: tuple[Binding, ...] = ()
    units: tuple[OrgUnit, ...] = ()
    memberships: tuple[Membership, ...] = ()


class PolicyFile(_Strict):
    version: int = Field(ge=1)
    grants: tuple[Grant, ...] = ()
    org: OrgModel = Field(default_factory=OrgModel)
    #: Hide whether an item exists when access is denied (R1).
    deny_as_not_found: bool = True

    @field_validator("grants")
    @classmethod
    def _grants(cls, v: tuple[Grant, ...]) -> tuple[Grant, ...]:
        for g in v:
            if "*" in g.exclude_dimensions:
                raise ValueError("exclude_dimensions cannot be '*'")
        return v
