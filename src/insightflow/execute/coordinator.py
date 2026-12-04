"""Execution coordinator (IF-SYS-037, IF-SYS-038, IF-SYS-039, IF-SYS-078, SEC2-08, ZC-OPS-06).

For one IR document and one principal the coordinator:

1. walks nodes in dependency order;
2. for each ``MetricQuery``: asks the policy decision to authorize it (U-04), compiles it with
   the returned row filters, checks the per-request query budget and the estimated scan size,
   takes an admission slot (global concurrency + per-principal rate) and executes it on the
   read-only connector under deadline/row/byte limits;
3. applies small-cell suppression (OH-07) and strips the people counts it used;
4. evaluates ``Compare`` nodes from their inputs (abs / pct / share_point, aligned on
   dimension keys and, when asked, on period position).

Nodes that need engines not built yet (Decompose, Forecast, Retrieve, ...) raise
``IF-EXEC-UNSUPPORTED-NODE``; the router reports that as ``unsupported``, never as an answer.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from insightflow.catalog.connectors.base import (
    CatalogSnapshot,
    CompiledQuery,
    Connector,
    OutputColumn,
)
from insightflow.compile.compiler import CompileOptions, compile_metric_query
from insightflow.context.runtime import CancelToken, Limits, OperationScope
from insightflow.errors import ExecutionError
from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import Compare, MetricQuery, TableQuery
from insightflow.obs.logging import get_logger, operation
from insightflow.policy.engine import PolicyDecision
from insightflow.semantic.lint import ResolvedModel

log = get_logger("insightflow.execute")


# --- admission control -------------------------------------------------------------------


class Admission:
    """Global concurrency cap and per-principal sliding-window rate limit (ZC-OPS-06)."""

    def __init__(self, max_concurrent: int, per_principal_per_minute: int, wait_s: float) -> None:
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._per_minute = per_principal_per_minute
        self._wait_s = wait_s
        self._lock = threading.Lock()
        self._history: dict[str, deque[float]] = {}
        #: ZC-OPS-07 idle detection: queries running now, and when one was last admitted.
        self.in_flight = 0
        self.last_admitted = float("-inf")

    def idle_for(self, now: float | None = None) -> float:
        """Seconds since the last admitted query, or 0 while one is running."""
        with self._lock:
            if self.in_flight:
                return 0.0
            return (now if now is not None else time.monotonic()) - self.last_admitted

    @contextmanager
    def slot(self, principal: str) -> Iterator[None]:
        now = time.monotonic()
        with self._lock:
            hist = self._history.setdefault(principal, deque())
            while hist and now - hist[0] > 60:
                hist.popleft()
            if len(hist) >= self._per_minute:
                raise ExecutionError(
                    "query rate limit reached; try again shortly", code="IF-EXEC-ADMISSION-RATE"
                )
            hist.append(now)
        if not self._slots.acquire(timeout=self._wait_s):
            raise ExecutionError(
                "the system is busy; try again shortly", code="IF-EXEC-ADMISSION-BUSY"
            )
        with self._lock:
            self.in_flight += 1
            self.last_admitted = time.monotonic()
        try:
            yield
        finally:
            with self._lock:
                self.in_flight -= 1
                self.last_admitted = time.monotonic()
            self._slots.release()


# --- results -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TabularResult:
    node_id: str
    output: tuple[OutputColumn, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool
    truncation_reason: str | None
    compiled: CompiledQuery
    suppressed_cells: int
    elapsed_ms: float
    #: (row index, metric column) of every value small-cell suppression withheld (OH-07),
    #: so consumers can tell a hidden value from a real NULL
    hidden: tuple[tuple[int, str], ...] = ()

    @property
    def names(self) -> list[str]:
        return [c.name for c in self.output]

    def records(self) -> list[dict[str, Any]]:
        names = self.names
        return [dict(zip(names, r, strict=True)) for r in self.rows]

    @property
    def key_columns(self) -> list[str]:
        return [c.name for c in self.output if c.role in ("period", "dimension", "dimension_key")]

    @property
    def metric_columns(self) -> list[str]:
        return [c.name for c in self.output if c.role == "metric"]


@dataclass(frozen=True, slots=True)
class CompareRow:
    keys: dict[str, Any]
    values: dict[str, dict[str, Any]]  # metric -> {base, other, delta, delta_pct, share_point}


@dataclass(frozen=True, slots=True)
class CompareResult:
    node_id: str
    base: TabularResult
    other: TabularResult
    mode: str
    key_columns: tuple[str, ...]
    metrics: tuple[str, ...]
    rows: tuple[CompareRow, ...]
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class QueryRecord:
    node_id: str
    fingerprint: str
    dialect: str
    sql: str
    param_names: tuple[str, ...]
    rows: int
    truncated: bool
    elapsed_ms: float
    certified: bool


@dataclass(slots=True)
class ExecutionResult:
    nodes: dict[str, TabularResult | CompareResult] = field(default_factory=dict)
    queries: list[QueryRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    rows_scanned_estimate: int | None = 0
    verification_queries: int = 0

    @property
    def certified(self) -> bool:
        return bool(self.queries) and all(q.certified for q in self.queries)


# --- coordinator ---------------------------------------------------------------------


def _num(v: Any) -> Decimal | float | int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int | float | Decimal):
        return v
    return None


def _sub(a: Any, b: Any) -> Any:
    x, y = _num(a), _num(b)
    if x is None or y is None:
        return None
    if isinstance(x, Decimal) or isinstance(y, Decimal):
        return Decimal(str(x)) - Decimal(str(y))
    return x - y


def _pct(a: Any, b: Any) -> float | None:
    x, y = _num(a), _num(b)
    if x is None or y is None or y == 0:
        return None
    return (float(x) - float(y)) / abs(float(y)) * 100


class Executor:
    def __init__(
        self,
        connector: Connector,
        admission: Admission,
        *,
        limits: Limits,
        max_queries_per_request: int = 8,
        max_rows_scanned_estimate: int = 50_000_000,
        min_group_size: int = 5,
        catalog: CatalogSnapshot | None = None,
    ) -> None:
        self.connector = connector
        self.admission = admission
        self.limits = limits
        self.max_queries = max_queries_per_request
        self.max_scan = max_rows_scanned_estimate
        self.min_group = min_group_size
        self.catalog = catalog

    def _estimate(self, compiled: CompiledQuery) -> int | None:
        if self.catalog is None:
            return None
        total = 0
        for t in compiled.tables:
            info = self.catalog.table(t)
            if info is None or info.row_count_estimate is None:
                return None
            total += info.row_count_estimate
        return total

    def run(
        self,
        doc: IRDocument,
        model: ResolvedModel,
        decision: PolicyDecision,
        opts: CompileOptions,
        *,
        cancel: CancelToken | None = None,
        on_query: Any = None,
    ) -> ExecutionResult:
        result = ExecutionResult()
        order: list[str] = []

        def visit(nid: str) -> None:
            if nid in order:
                return
            node = doc.nodes[nid]
            for ref in node.refs():
                visit(ref)
            order.append(nid)

        visit(doc.root)
        cancel = cancel or CancelToken()
        with operation(log, "execute.document", tenant_id=decision.tenant_id) as outcome:
            for nid in order:
                node = doc.nodes[nid]
                if isinstance(node, MetricQuery):
                    if on_query is not None:
                        on_query(nid)
                    result.nodes[nid] = self._metric(
                        nid, node, model, decision, opts, result, cancel
                    )
                elif isinstance(node, TableQuery):
                    if on_query is not None:
                        on_query(nid)
                    result.nodes[nid] = self._table(
                        nid, node, model, decision, opts, result, cancel
                    )
                elif isinstance(node, Compare):
                    base, other = result.nodes[node.base], result.nodes[node.other]
                    if not isinstance(base, TabularResult) or not isinstance(other, TabularResult):
                        raise ExecutionError(
                            "Compare inputs must be query results", code="IF-EXEC-UNSUPPORTED-NODE"
                        )
                    result.nodes[nid] = compare(nid, node, base, other)
                else:
                    raise ExecutionError(
                        f"{node.node} is not executable yet", code="IF-EXEC-UNSUPPORTED-NODE"
                    )
            outcome.update(queries=len(result.queries))
        return result

    def _metric(
        self,
        nid: str,
        q: MetricQuery,
        model: ResolvedModel,
        decision: PolicyDecision,
        opts: CompileOptions,
        result: ExecutionResult,
        cancel: CancelToken,
    ) -> TabularResult:
        row_filters = decision.authorize(q, model)
        compiled = compile_metric_query(
            model,
            q,
            replace(opts, row_filters=tuple((f.dimension, f.values) for f in row_filters)),
            node_id=nid,
        )
        return self._run_compiled(nid, compiled, decision, result, cancel)

    def _table(
        self,
        nid: str,
        q: TableQuery,
        model: ResolvedModel,
        decision: PolicyDecision,
        opts: CompileOptions,
        result: ExecutionResult,
        cancel: CancelToken,
    ) -> TabularResult:
        """Constrained text-to-SQL (IX.8.2): readable tables, column ACL and row scope from the
        same policy decision; always uncertified."""
        from insightflow.compile.table import compile_table_query

        if not decision.tables:
            raise decision.deny("no table is readable through table queries")
        scope = (
            ()
            if decision.unscoped
            else tuple((f.dimension, f.values) for f in decision.row_filters)
        )
        if not decision.unscoped and not all(f.values for f in decision.row_filters):
            raise decision.deny("principal has an empty row scope")
        compiled = compile_table_query(
            model, q, replace(opts, row_filters=scope), catalog=self.catalog,
            readable_tables=decision.tables, visible_dimensions=decision.dimensions, node_id=nid,
        )  # fmt: skip
        return self._run_compiled(nid, compiled, decision, result, cancel)

    def _run_compiled(
        self,
        nid: str,
        compiled: CompiledQuery,
        decision: PolicyDecision,
        result: ExecutionResult,
        cancel: CancelToken,
    ) -> TabularResult:
        if len(result.queries) >= self.max_queries:
            raise ExecutionError(
                f"request exceeds its budget of {self.max_queries} queries",
                code="IF-EXEC-ADMISSION-BUDGET",
            )
        est = self._estimate(compiled)
        if est is not None and est > self.max_scan:
            raise ExecutionError(
                "query is estimated to scan too much data", code="IF-EXEC-ADMISSION-COST"
            )
        if result.rows_scanned_estimate is not None:
            result.rows_scanned_estimate = (
                None if est is None else result.rows_scanned_estimate + est
            )
        with self.admission.slot(f"{decision.tenant_id}/{decision.user_id}"):
            res = self.connector.execute(compiled, OperationScope(self.limits, cancel))
        rows, output, hidden = self._suppress(res.rows, compiled.output)
        suppressed = len(hidden)
        for w in compiled.warnings:
            if w not in result.warnings:
                result.warnings.append(w)
        for a in compiled.assumptions:
            if a not in result.assumptions:
                result.assumptions.append(a)
        if suppressed:
            result.warnings.append(
                f"{suppressed} value(s) hidden because they describe fewer than "
                f"{self.min_group} people"
            )
        if res.truncated:
            result.warnings.append(
                f"result truncated ({res.truncation_reason}); totals may be incomplete"
            )
        result.queries.append(
            QueryRecord(
                nid,
                compiled.fingerprint,
                compiled.dialect,
                compiled.sql,
                tuple(compiled.params),
                len(rows),
                res.truncated,
                res.elapsed_ms,
                compiled.certified,
            )
        )
        return TabularResult(
            nid,
            output,
            rows,
            res.truncated,
            res.truncation_reason,
            compiled,
            suppressed,
            res.elapsed_ms,
            hidden,
        )

    # -- verification queries (M10) -------------------------------------------------------

    MAX_VERIFICATION_QUERIES = 4

    def verification_query(
        self,
        q: MetricQuery,
        model: ResolvedModel,
        decision: PolicyDecision,
        opts: CompileOptions,
        result: ExecutionResult,
    ) -> TabularResult:
        """A policy-scoped query used only to verify an answer (own small budget)."""
        if result.verification_queries >= self.MAX_VERIFICATION_QUERIES:
            raise ExecutionError("verification budget exhausted", code="IF-EXEC-ADMISSION-BUDGET")
        result.verification_queries += 1
        row_filters = decision.authorize(q, model)
        compiled = compile_metric_query(
            model,
            q,
            replace(opts, row_filters=tuple((f.dimension, f.values) for f in row_filters)),
            node_id="verify",
        )
        with self.admission.slot(f"{decision.tenant_id}/{decision.user_id}"):
            res = self.connector.execute(compiled, OperationScope(self.limits, CancelToken()))
        rows, output, hidden = self._suppress(res.rows, compiled.output)
        suppressed = len(hidden)
        return TabularResult(
            "verify",
            output,
            rows,
            res.truncated,
            res.truncation_reason,
            compiled,
            suppressed,
            res.elapsed_ms,
            hidden,
        )

    def coverage_count(
        self,
        q: MetricQuery,
        model: ResolvedModel,
        decision: PolicyDecision,
        opts: CompileOptions,
        result: ExecutionResult,
    ) -> int | None:
        from insightflow.compile.compiler import compile_coverage

        if result.verification_queries >= self.MAX_VERIFICATION_QUERIES:
            return None
        result.verification_queries += 1
        row_filters = decision.authorize(q, model)
        compiled = compile_coverage(
            model, q, replace(opts, row_filters=tuple((f.dimension, f.values) for f in row_filters))
        )
        with self.admission.slot(f"{decision.tenant_id}/{decision.user_id}"):
            res = self.connector.execute(compiled, OperationScope(self.limits, CancelToken()))
        return int(res.rows[0][0]) if res.rows else None

    def _suppress(
        self, rows: tuple[tuple[Any, ...], ...], output: tuple[OutputColumn, ...]
    ) -> tuple[tuple[tuple[Any, ...], ...], tuple[OutputColumn, ...], tuple[tuple[int, str], ...]]:
        idx = {c.name: i for i, c in enumerate(output)}
        counts: dict[str, list[int]] = {}
        for c in output:
            if c.role == "cell_count" and c.ref:
                counts.setdefault(c.ref, []).append(idx[c.name])
        if not counts:
            return rows, output, ()
        keep = [i for i, c in enumerate(output) if c.role != "cell_count"]
        hidden: list[tuple[int, str]] = []
        out_rows = []
        for n_row, r in enumerate(rows):
            row = list(r)
            for metric, cols in counts.items():
                ns = [row[i] for i in cols if row[i] is not None]
                n = min(ns) if ns else 0
                if n < self.min_group and row[idx[metric]] is not None:
                    row[idx[metric]] = None
                    hidden.append((n_row, metric))
            out_rows.append(tuple(row[i] for i in keep))
        return tuple(out_rows), tuple(output[i] for i in keep), tuple(hidden)


def compare(nid: str, node: Compare, base: TabularResult, other: TabularResult) -> CompareResult:
    """Compare two results aligned on dimension keys (and period position when asked)."""
    metrics = tuple(m for m in base.metric_columns if m in other.metric_columns)
    if not metrics:
        raise ExecutionError("compared queries share no metric", code="IF-EXEC-COMPARE")
    dims = [c for c in base.key_columns if c != "period"]
    if dims != [c for c in other.key_columns if c != "period"]:
        raise ExecutionError(
            "compared queries must have the same dimensions", code="IF-EXEC-COMPARE"
        )
    by_period = node.align_by.period and "period" in base.names and "period" in other.names
    notes: list[str] = []

    def keyed(res: TabularResult) -> dict[tuple[Any, ...], dict[str, Any]]:
        out: dict[tuple[Any, ...], dict[str, Any]] = {}
        position: dict[tuple[Any, ...], int] = {}
        for rec in res.records():
            k = tuple(rec[d] for d in dims)
            if by_period:
                position[k] = position.get(k, 0) + 1
                k = (*k, position[k])
            out[k] = rec
        return out

    b, o = keyed(base), keyed(other)
    totals = {
        m: (
            sum(float(r[m]) for r in b.values() if _num(r[m]) is not None),
            sum(float(r[m]) for r in o.values() if _num(r[m]) is not None),
        )
        for m in metrics
    }
    rows = []
    for k in sorted(set(b) | set(o), key=lambda t: tuple((x is None, str(x)) for x in t)):
        br, orr = b.get(k), o.get(k)
        keys = {d: (br or orr or {}).get(d) for d in dims}
        if by_period:
            keys["period"] = (br or {}).get("period")
            keys["other_period"] = (orr or {}).get("period")
        values = {}
        for m in metrics:
            bv, ov = (br or {}).get(m), (orr or {}).get(m)
            entry: dict[str, Any] = {"base": bv, "other": ov, "delta": _sub(bv, ov)}
            if node.mode in ("pct", "abs"):
                entry["delta_pct"] = _pct(bv, ov)
            if node.mode == "share_point":
                tb, to = totals[m]
                nb, no = _num(bv), _num(ov)
                sb = float(nb) / tb * 100 if nb is not None and tb else None
                so = float(no) / to * 100 if no is not None and to else None
                entry["share_point"] = None if sb is None or so is None else sb - so
            values[m] = entry
        rows.append(CompareRow(keys, values))
    if by_period:
        notes.append("periods are aligned by position (first with first, second with second)")
    return CompareResult(
        nid, base, other, node.mode, tuple(dims), metrics, tuple(rows), tuple(notes)
    )
