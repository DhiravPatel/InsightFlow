"""Shared policy engine (U-04, IF-SYS-065..068, IF-SYS-109, OH-01..07, P-00).

``PolicyEngine.decide(ctx)`` turns a trusted :class:`UserContext` into a
:class:`PolicyDecision`: the metrics and dimensions the principal may use, whether they may
see SQL, their row scope, and a fingerprint over everything that shaped the decision.
``PolicyDecision.authorize(query)`` is called for every IR query node before compilation and
returns the row filters the compiler must inject. Personas never appear here (P-00): access
comes only from grants and the org hierarchy.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import ValidationError

from insightflow.context.user_context import UserContext
from insightflow.errors import InsightFlowError
from insightflow.ir.nodes import MetricQuery
from insightflow.policy.hierarchy import Hierarchy
from insightflow.policy.model import KeyValue, PolicyFile
from insightflow.semantic.lint import ResolvedModel


class PolicyDeniedError(InsightFlowError):
    """Access denied. ``detail`` is safe for the user and never reveals existence (R1)."""

    code = "IF-POLICY-DENIED"


class PolicyError(InsightFlowError):
    code = "IF-POLICY-INVALID"


GENERIC_DENIAL = "That information is not available to you."


@dataclass(frozen=True, slots=True)
class RowFilter:
    dimension: str
    values: tuple[KeyValue, ...]


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    tenant_id: str
    user_id: str
    policy_version: int
    hierarchy_version: str
    metrics: frozenset[str]
    dimensions: frozenset[str]
    can_view_sql: bool
    unscoped: bool
    row_filters: tuple[RowFilter, ...]
    fingerprint: str
    deny_as_not_found: bool = True
    reasons: tuple[str, ...] = field(default_factory=tuple)
    #: Readable document collections (IX.8.3).
    collections: frozenset[str] = frozenset()
    #: Org units whose documents the principal may read: its scope plus their ancestors
    #: (company-wide SOPs reach store staff). ``None`` = unscoped.
    doc_units: frozenset[str] | None = None
    #: Physical tables readable by constrained text-to-SQL (IX.8.2).
    tables: frozenset[str] = frozenset()
    #: SEC2-10: export permission (separate from view) and the per-export row cap
    #: (``None`` = the configured default).
    can_export: bool = False
    max_export_rows: int | None = None

    @property
    def sees_anything(self) -> bool:
        """R1 / IF-SYS-099-V03: false when no metric is visible or the row scope is empty."""
        if not self.metrics and not self.collections:
            return False
        if not self.metrics:
            return True  # documents only
        return self.unscoped or all(f.values for f in self.row_filters)

    def deny(self, internal: str) -> PolicyDeniedError:
        msg = GENERIC_DENIAL if self.deny_as_not_found else internal
        return PolicyDeniedError(msg, internal=internal)

    def authorize(self, q: MetricQuery, model: ResolvedModel) -> tuple[RowFilter, ...]:
        """Check one query; return the row filters to inject (empty for company aggregates)."""
        for m in q.metrics:
            if m not in self.metrics:
                raise self.deny(f"metric {m!r} not granted")
        used_dims = set(q.dimensions) | {
            f.field.id for f in q.filters if f.field.kind == "dimension"
        }
        used_dims |= {
            o.field.id for o in q.order if o.field.kind == "dimension" and o.field.id != "period"
        }
        for d in sorted(used_dims):
            if d not in self.dimensions:
                raise self.deny(f"dimension {d!r} not granted")
        if any(f.field.kind == "column" for f in q.filters):
            raise self.deny("column filters are not permitted on metric queries")
        if q.scope == "company":
            # OH-04: only explicitly published aggregates, and never a breakdown (SEC2-06).
            for m in q.metrics:
                metric = model.model.metric(m)
                if metric is None or metric.visibility != "company_aggregate_allowed":
                    raise self.deny(f"metric {m!r} is not published as a company aggregate")
            if q.dimensions or any(f.field.kind == "dimension" for f in q.filters):
                raise self.deny("company aggregates cannot be broken down or filtered")
            return ()
        if self.unscoped:
            return ()
        if not all(f.values for f in self.row_filters):
            raise self.deny("principal has an empty row scope")
        return self.row_filters


class PolicyEngine:
    def __init__(self, policy: PolicyFile) -> None:
        self.policy = policy
        self.hierarchy = Hierarchy(policy.org)

    @classmethod
    def from_file(cls, path: str | Path) -> PolicyEngine:
        p = Path(path)
        try:
            doc = yaml.safe_load(p.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise PolicyError(f"cannot read policy file {p}: {exc}") from None
        return cls.from_mapping(doc)

    @classmethod
    def from_mapping(cls, doc: object) -> PolicyEngine:
        if not isinstance(doc, dict) or "policy" not in doc:
            raise PolicyError("policy file must have a top-level 'policy:' mapping")
        try:
            return cls(PolicyFile.model_validate(doc["policy"]))
        except ValidationError as exc:
            first = exc.errors()[0]
            raise PolicyError(f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}") from None

    def bound_members(self, dimension: str) -> frozenset[KeyValue]:
        """Every data key any org unit carries for ``dimension`` (SEC2-06 group sizes)."""
        out: set[KeyValue] = set()
        for u in self.policy.org.units:
            out.update(u.keys.get(dimension, ()))
        return frozenset(out)

    @classmethod
    def deny_all(cls) -> PolicyEngine:
        """No policy configured: nothing is visible (deny by default)."""
        return cls(PolicyFile(version=1))

    def decide(
        self, ctx: UserContext, model: ResolvedModel, *, now: datetime | None = None
    ) -> PolicyDecision:
        now = now or datetime.now(UTC)
        roles = set(ctx.roles)
        grants = [g for g in self.policy.grants if roles & set(g.roles)]
        all_metrics = {m.id for m in model.model.metrics}
        all_dims = {d.id for d in model.model.dimensions}
        metrics: set[str] = set()
        dims: set[str] = set()
        for g in grants:
            metrics |= all_metrics if "*" in g.metrics else (set(g.metrics) & all_metrics)
            granted = all_dims if "*" in g.dimensions else (set(g.dimensions) & all_dims)
            dims |= granted - set(g.exclude_dimensions)
        unscoped = any(g.row_scope == "all" for g in grants)
        collections: set[str] = set()
        tables: set[str] = set()
        for g in grants:
            collections |= {"*"} if "*" in g.collections else set(g.collections)
            tables |= {"*"} if "*" in g.tables else set(g.tables)
        filters: tuple[RowFilter, ...] = ()
        doc_units: frozenset[str] | None = None
        if not unscoped:
            scope = self.hierarchy.scope_for(ctx.user_id, now=now, extra_units=ctx.org_unit_ids)
            reach = set(scope.units)
            for u in scope.units:
                reach |= self.hierarchy.ancestors(u)
            doc_units = frozenset(reach)
            filters = tuple(
                RowFilter(
                    b.dimension, tuple(sorted(scope.keys.get(b.dimension, frozenset()), key=str))
                )
                for b in self.policy.org.bindings
            )
            if not filters:
                # Hierarchy-scoped grant with no bindings configured: nothing can be scoped,
                # so nothing is visible (fail closed).
                filters = (RowFilter("__unbound__", ()),)
        body = {
            "tenant": ctx.tenant_id,
            "user": ctx.user_id,
            "roles": sorted(roles),
            "attributes": dict(ctx.attributes),
            "policy_version": self.policy.version,
            "hierarchy": self.hierarchy.version,
            "metrics": sorted(metrics),
            "dimensions": sorted(dims),
            "unscoped": unscoped,
            "filters": [[f.dimension, [str(v) for v in f.values]] for f in filters],
            "sql": any(g.can_view_sql for g in grants),
            "collections": sorted(collections),
            "doc_units": None if doc_units is None else sorted(doc_units),
            "tables": sorted(tables),
        }
        exporters = [g for g in grants if g.can_export]
        caps = [g.max_export_rows for g in exporters if g.max_export_rows is not None]
        export_cap = max(caps) if caps and len(caps) == len(exporters) else None
        if exporters:  # only then, so fingerprints of non-exporting principals are unchanged
            body["export"] = [True, export_cap]
        fp = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
        return PolicyDecision(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            policy_version=self.policy.version,
            hierarchy_version=self.hierarchy.version,
            metrics=frozenset(metrics),
            dimensions=frozenset(dims),
            can_view_sql=bool(body["sql"]),
            unscoped=unscoped,
            row_filters=filters,
            fingerprint=fp,
            deny_as_not_found=self.policy.deny_as_not_found,
            collections=frozenset(collections),
            doc_units=doc_units,
            tables=frozenset(tables),
            can_export=bool(exporters),
            max_export_rows=export_cap,
        )
