"""Golden metric tests and certification (SM-01, SM-03, IF-SYS-113-V03, Part V Phase 1).

A golden test pins a metric query (dimensions, filters, absolute time window) to expected
rows. :func:`run_golden_tests` compiles each test through the normal compiler and safety
gateway, executes it on a read-only connector and compares results (order-insensitive unless
``ordered``; relative numeric tolerance per test, default 1e-9 as in ACC-T02).

:func:`certify` records an approval only when the metric meets the SM-01 prerequisites and
every golden test for its *current version* has passed (at least three).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from insightflow.catalog.connectors.base import Connector
from insightflow.catalog.store import ApprovalRecord, MetadataStore
from insightflow.compile.compiler import CompileOptions, compile_metric_query
from insightflow.context.runtime import Limits, OperationScope
from insightflow.errors import InsightFlowError, SemanticModelError
from insightflow.ir.nodes import (
    AbsoluteRange,
    FieldRef,
    Filter,
    MetricQuery,
    TimeSpec,
    TypedLiteral,
)
from insightflow.semantic.lint import MIN_GOLDEN_TESTS, ResolvedModel
from insightflow.semantic.model import GoldenTest, Metric, versioned_definition


@dataclass(frozen=True, slots=True)
class GoldenOutcome:
    test_id: str
    metric_id: str
    metric_version: int
    passed: bool
    detail: str
    result_hash: str


def _literal(value: Any, dim_type: str) -> TypedLiteral:
    if isinstance(value, bool):
        return TypedLiteral(type="boolean", value=value)
    if isinstance(value, int) and dim_type != "decimal":
        return TypedLiteral(type="integer", value=value)
    if isinstance(value, int | float | Decimal):
        return TypedLiteral(type="decimal", value=str(value))
    if dim_type == "date":
        return TypedLiteral(type="date", value=str(value))
    return TypedLiteral(type="string", value=str(value))


def _parse_bound(v: str) -> date | datetime:
    return datetime.fromisoformat(v) if ("T" in v or " " in v) else date.fromisoformat(v)


def build_query(test: GoldenTest, model: ResolvedModel) -> MetricQuery:
    filters = []
    for f in test.filters:
        dim = model.model.dimension(f.dimension)
        dim_type = dim.type if dim else "string"
        filters.append(
            Filter(
                field=FieldRef(kind="dimension", id=f.dimension),
                op=f.op,
                values=tuple(_literal(v, dim_type) for v in f.values),
            )
        )
    time = None
    if test.time is not None:
        time = TimeSpec(
            range=AbsoluteRange(
                start=_parse_bound(test.time.start), end=_parse_bound(test.time.end)
            ),
            grain=test.time.grain,
        )
    return MetricQuery(
        metrics=(test.metric,), dimensions=test.dimensions, filters=tuple(filters), time=time
    )


def _norm(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, int | float | Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def _close(a: Any, b: Any, rel: float) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= max(rel * max(abs(a), abs(b)), 1e-12)
    return bool(a == b)


def _rows_match(
    actual: list[tuple[Any, ...]], expected: list[tuple[Any, ...]], rel: float, ordered: bool
) -> tuple[bool, str]:
    if len(actual) != len(expected):
        return False, f"expected {len(expected)} rows, got {len(actual)}"
    if not ordered:

        def key(row: tuple[Any, ...]) -> str:
            cells = [(x is None, x if not isinstance(x, float) else round(x, 6)) for x in row]
            return json.dumps(cells, default=str)

        actual, expected = sorted(actual, key=key), sorted(expected, key=key)
    for i, (a, e) in enumerate(zip(actual, expected, strict=True)):
        if len(a) != len(e) or not all(_close(x, y, rel) for x, y in zip(a, e, strict=True)):
            return False, f"row {i}: expected {list(e)}, got {list(a)}"
    return True, "ok"


def run_golden_tests(
    model: ResolvedModel,
    connector: Connector,
    *,
    metric_ids: Sequence[str] | None = None,
    limits: Limits | None = None,
) -> list[GoldenOutcome]:
    dialect = connector.capabilities().dialect
    outcomes: list[GoldenOutcome] = []
    for test in model.model.golden_tests:
        if metric_ids is not None and test.metric not in metric_ids:
            continue
        metric = model.model.metric(test.metric)
        version = metric.version if metric else 0
        try:
            query = build_query(test, model)
            compiled = compile_metric_query(
                model,
                query,
                CompileOptions(dialect=dialect, timezone=test.timezone, now=datetime.now(UTC)),
            )
            result = connector.execute(compiled, OperationScope(limits or Limits()))
            counts = {o.name for o in compiled.output if o.role == "cell_count"}  # OH-07
            keep = [
                i
                for i, c in enumerate(result.columns)
                if not c.name.endswith("__key") and c.name not in counts
            ]
            actual = [tuple(_norm(r[i]) for i in keep) for r in result.rows]
            if test.expected.rows is not None:
                expected = [tuple(_norm(v) for v in row) for row in test.expected.rows]
            else:
                expected = [(_norm(test.expected.value),)]
            if result.truncated:
                passed, detail = False, "result truncated by limits"
            else:
                passed, detail = _rows_match(actual, expected, test.rel_tolerance, test.ordered)
            digest = hashlib.sha256(json.dumps(actual, default=str).encode()).hexdigest()
        except InsightFlowError as exc:
            passed, detail, digest = False, f"{exc.code}: {exc.detail}", ""
        outcomes.append(GoldenOutcome(test.id, test.metric, version, passed, detail, digest))
    return outcomes


def record_outcomes(
    store: MetadataStore,
    tenant_id: str,
    model: ResolvedModel,
    outcomes: Sequence[GoldenOutcome],
    definitions: Mapping[str, Mapping[str, Any]] | None = None,
) -> None:
    """``definitions`` (metric id -> versioned definition) overrides the resolved model's own,
    so vocabulary-only fixes (synonyms) are not mistaken for definition changes (ADR-051)."""
    for metric in model.model.metrics:
        definition = (definitions or {}).get(metric.id) or versioned_definition(metric)
        store.record_metric_version(
            tenant_id, metric.id, metric.version, dict(definition), metric.owner
        )
    for o in outcomes:
        store.record_golden_result(
            tenant_id, o.metric_id, o.metric_version, o.test_id, o.passed, o.result_hash, o.detail
        )


def certification_blockers(
    store: MetadataStore, tenant_id: str, model: ResolvedModel, metric: Metric
) -> list[str]:
    blockers = []
    if not metric.owner:
        blockers.append("no owner")
    if metric.type not in ("ratio", "derived") and metric.time is None:
        blockers.append("no time column")
    if metric.additive is None:
        blockers.append("additivity not declared")
    test_ids = {t.id for t in model.model.golden_tests if t.metric == metric.id}
    if len(test_ids) < MIN_GOLDEN_TESTS:
        blockers.append(f"only {len(test_ids)} golden tests (need {MIN_GOLDEN_TESTS})")
    results = {r.test_id: r for r in store.golden_results(tenant_id, metric.id, metric.version)}
    for tid in sorted(test_ids):
        r = results.get(tid)
        if r is None:
            blockers.append(f"golden test {tid} has not run for version {metric.version}")
        elif not r.passed:
            blockers.append(f"golden test {tid} failed: {r.detail}")
    resolved = model.metrics.get(metric.id)
    for comp in resolved.components if resolved else ():
        cm = model.model.metric(comp)
        if cm is not None and store.approval(tenant_id, cm.id, cm.version) is None:
            blockers.append(f"component metric {comp} is not certified")
    return blockers


def certify(
    store: MetadataStore,
    tenant_id: str,
    model: ResolvedModel,
    metric_id: str,
    approved_by: str,
    note: str = "",
) -> ApprovalRecord:
    metric = model.model.metric(metric_id)
    if metric is None:
        raise SemanticModelError(f"unknown metric {metric_id!r}", code="IF-SEM-REFERENCE")
    existing = store.approval(tenant_id, metric_id, metric.version)
    if existing is not None:
        return existing
    blockers = certification_blockers(store, tenant_id, model, metric)
    if blockers:
        raise SemanticModelError(
            f"metric {metric_id!r} v{metric.version} cannot be certified",
            issues=tuple(blockers),
            code="IF-SEM-NOT-CERTIFIABLE",
        )
    return store.approve_metric(tenant_id, metric_id, metric.version, approved_by, note)
