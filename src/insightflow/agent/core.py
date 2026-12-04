"""Bounded agent runtime (§53, §104): budgets, trace, checkpoints and typed tools.

States follow IX.8.4: ``PLAN → ACT → OBSERVE → (ACT | SYNTHESIZE) → VERIFY → DONE | ABSTAIN``.
Every tool call is re-authorized with the original principal (IF-SYS-104-V03): the tool asks
the policy engine for a fresh decision and the executor authorizes each query against it,
so nothing read from a document or an earlier step can widen scope (SEC2-02).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from insightflow.agent.extensions import AgentExtensions, Principal, call_tool
from insightflow.errors import InsightFlowError
from insightflow.evidence.bundle import EvidenceBundle
from insightflow.execute.coordinator import ExecutionResult, TabularResult
from insightflow.ir.document import IRDocument, check_invariants
from insightflow.ir.nodes import MetricQuery
from insightflow.rag.retrieve import Retrieval

DEFAULT_BUDGET = {
    "tool_calls": 12,
    "wall_s": 20.0,
    "queries": 8,
    "retrievals": 4,
    "decompositions": 2,
}


class BudgetExhaustedError(InsightFlowError):
    code = "IF-AGENT-BUDGET"


@dataclass
class Budget:
    tool_calls: int = 12
    wall_s: float = 20.0
    queries: int = 8
    retrievals: int = 4
    decompositions: int = 2
    used: dict[str, int] = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)

    def spend(self, kind: str, n: int = 1) -> None:
        if time.monotonic() - self.started > self.wall_s:
            raise BudgetExhaustedError(f"wall-clock budget of {self.wall_s:g} s exhausted")
        for k, cap in (("tool_calls", self.tool_calls), (kind, getattr(self, kind, None))):
            if cap is None:
                continue
            if self.used.get(k, 0) + n > cap:
                raise BudgetExhaustedError(f"{k} budget of {cap} exhausted")
        self.used["tool_calls"] = self.used.get("tool_calls", 0) + n
        if kind != "tool_calls":
            self.used[kind] = self.used.get(kind, 0) + n

    def snapshot(self) -> dict[str, Any]:
        return {
            "used": dict(self.used),
            "elapsed_s": round(time.monotonic() - self.started, 3),
            "limits": {
                "tool_calls": self.tool_calls,
                "wall_s": self.wall_s,
                "queries": self.queries,
                "retrievals": self.retrievals,
                "decompositions": self.decompositions,
            },
        }


@dataclass
class Trace:
    """IF-SYS-104-V07 plan trace and IF-SYS-104-V06 checkpoints (kept with the evidence)."""

    template: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    checkpoints: list[dict[str, Any]] = field(default_factory=list)

    def state(self, name: str, **info: Any) -> None:
        self.events.append({"state": name, "t": round(time.monotonic(), 4), **info})

    def checkpoint(self, step: str, **state: Any) -> None:
        self.checkpoints.append({"step": step, **state})


@dataclass
class Tools:
    """Typed tools bound to one request. Callables are provided by the ask service."""

    run_doc: Callable[[IRDocument], ExecutionResult]
    coverage: Callable[[MetricQuery], int | None]
    retrieve: Callable[..., Retrieval]
    budget: Budget
    trace: Trace
    queries: list[str] = field(default_factory=list)
    certified: list[bool] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    #: EX-01: registered plugin tools and templates, and the original principal for them.
    extensions: AgentExtensions | None = None
    principal: Principal | None = None

    def call(self, name: str, args: dict[str, Any], purpose: str) -> dict[str, Any]:
        """Call a registered plugin tool (validated, policy-annotated, budgeted, traced)."""
        return call_tool(self, name, args, purpose)

    def metric_query(self, q: MetricQuery, purpose: str) -> TabularResult:
        self.budget.spend("queries")
        doc = IRDocument(root="n1", nodes={"n1": q})
        check_invariants(doc)
        t0 = time.monotonic()
        res = self.run_doc(doc)
        node = res.nodes["n1"]
        assert isinstance(node, TabularResult)
        self.queries += [r.fingerprint for r in res.queries]
        self.certified.append(res.certified)
        self.warnings += [w for w in res.warnings if w not in self.warnings]
        self.assumptions += [a for a in res.assumptions if a not in self.assumptions]
        self.trace.state(
            "ACT",
            tool="metric_query",
            purpose=purpose,
            args={
                "metrics": list(q.metrics),
                "dimensions": list(q.dimensions),
                "filters": len(q.filters),
                "grain": q.time.grain if q.time else "none",
            },
            result_ref=node.compiled.fingerprint,
            rows=len(node.rows),
            ms=round((time.monotonic() - t0) * 1000, 2),
        )
        return node

    def coverage_rows(self, q: MetricQuery, purpose: str) -> int | None:
        self.budget.spend("queries")
        n = self.coverage(q)
        self.trace.state("ACT", tool="get_freshness", purpose=purpose, result=n)
        return n

    def search(self, question: str, purpose: str, **kw: Any) -> Retrieval:
        self.budget.spend("retrievals")
        r = self.retrieve(question, **kw)
        self.trace.state(
            "ACT",
            tool="retrieve",
            purpose=purpose,
            args={
                "terms": list(r.query_terms),
                **{k: v for k, v in kw.items() if k in ("collections",)},
            },
            hits=[f"{h.hit.doc_id}@v{h.hit.version}#{h.hit.chunk_id}" for h in r.hits],
            abstain=r.abstain_reason,
        )
        return r


@dataclass
class Outcome:
    """What a template produced; the ask service turns it into the response contract."""

    status: str  # answered | partial | unsupported | abstained
    template: str
    short: str = ""
    full: str = ""
    kpis: list[dict[str, Any]] = field(default_factory=list)
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Any, ...], ...] = ()
    drivers: list[dict[str, Any]] = field(default_factory=list)
    forecast: dict[str, Any] | None = None
    citations: list[dict[str, Any]] = field(default_factory=list)
    visualizations: list[dict[str, Any]] = field(default_factory=list)
    #: (builder name in charts.agentic, positional args) rendered by the API layer
    chart_requests: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    evidence: EvidenceBundle = field(default_factory=EvidenceBundle)
    plan: IRDocument | None = None
    metric_ids: list[str] = field(default_factory=list)
    reason: str = ""
    #: ACC-M16 confidence features: (reason shown to the user, factor in (0, 1]) for each
    #: thing that makes this answer less certain (e.g. a breakdown that does not reconcile).
    quality: list[tuple[str, float]] = field(default_factory=list)
    #: True when the template judged small-cell suppression in what it reports itself (a
    #: hidden value in a dimension it explored but did not use does not lower confidence).
    checked_hidden: bool = False


def num(evidence: EvidenceBundle, value: Any, name: str, unit: str | None = None) -> Any:
    """Register a number the narrative will state (the claim checker verifies it later)."""
    if value is not None:
        evidence.add("agent", name, value, unit, "cell")
        v = Decimal(str(value))
        if v < 0:
            evidence.add("agent", f"{name}.abs", -v, unit, "cell")
    return value
