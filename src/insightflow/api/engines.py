"""Response assembly for the document (``rag``) and agentic routes (M14, M15).

Both routes end in the same contract and the same verification as the semantic route:
numbers in narratives must trace to evidence (claim checker), quotes must be exact spans of
the cited chunks (IF-SYS-110-V04), uncertified answers say so, and confidence stays capped at
``medium`` until a calibration with enough support exists for the route.
"""

from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from insightflow.agent import runner as agent_runner
from insightflow.agent.core import Budget, Outcome, Tools, Trace
from insightflow.agent.extensions import Principal
from insightflow.agent.templates import Request
from insightflow.api.response import KPI, Action, AskResponse, Confidence, DataBlock, Narrative
from insightflow.charts import agentic as chart_builders
from insightflow.claims.checker import FALLBACK, check, split_sentences
from insightflow.confidence.calibration import Calibration
from insightflow.execute.coordinator import ExecutionResult
from insightflow.ir.document import IRDocument, ir_hash
from insightflow.ir.nodes import MetricQuery
from insightflow.narrative.lint import causal_violations
from insightflow.rag.answer import verify
from insightflow.rag.retrieve import Retrieval
from insightflow.rag.service import access_for

if TYPE_CHECKING:
    from insightflow.api.ask import AskService, Plan

UNCERT_DOC = "uncertified: quoted from documents; no certified metric was computed"
UNCERT_AGENT = (
    "uncertified: not every metric in this analysis has an approved definition with passing "
    "golden tests"
)


def _json(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if isinstance(v, dict):
        return {k: _json(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_json(x) for x in v]
    return v


def _confidence(svc: AskService, route: str, score: float, reasons: list[str]) -> Confidence:
    score = round(min(score, 0.96), 3)
    calibrated = calibrated_confidence(svc.calibration, route, score, reasons)
    if calibrated is not None:
        return calibrated
    reasons.insert(0, "uncalibrated: no confidence calibration has been fitted for this route")
    return Confidence(
        score=score,
        band="medium" if score >= 0.6 else "low",
        reasons=tuple(reasons),
        calibrated=False,
    )


def calibrated_confidence(
    cal: Calibration | None, route: str, score: float, reasons: list[str]
) -> Confidence | None:
    """The calibrated confidence every route reports (IF-SYS-111-V03, XI.3, ADR-065), or None
    when the route is uncalibrated. The probability is never shown as 1.0, and "high" needs a
    calibration block whose 95% lower bound shows >= 97% precision; otherwise the answer is
    capped at medium and says why."""
    a = cal.assess(route, score) if cal is not None else None
    if cal is None or a is None:
        return None
    src = f", {cal.source}" if cal.source else ""
    reasons.insert(0, f"calibrated ({cal.version}{src}) from raw score {score}")
    if a.capped:
        reasons.append(a.capped)
    return Confidence(score=a.probability, band=a.band, reasons=tuple(reasons), calibrated=True)


def answer_rag(svc: AskService, p: Plan, now: datetime) -> AskResponse:
    docs = svc.documents
    if docs is None:
        return svc._simple(p, "unsupported", "rag", "No document index is configured.")
    question = p.question.text if p.question else ""
    # U-03: the retrieval is an IR Retrieve node like any other plan (closed schema), built
    # first and then executed: its query text and collections are what the search uses.
    from dataclasses import replace as _replace
    from typing import get_args

    from insightflow.ir.nodes import Collection, Retrieve

    readable = [
        c
        for c in get_args(Collection)
        if "*" in p.decision.collections or c in p.decision.collections
    ]
    rdoc = (
        IRDocument(
            root="n1",
            nodes={
                "n1": Retrieve(
                    query_text=(p.question.text if p.question else "document question")[:512],
                    collections=tuple(readable[:8]),
                )
            },
        )
        if readable
        else None
    )
    if rdoc is not None:
        p.route = _replace(p.route, document=rdoc)
    access = access_for(p.decision, p.ctx.roles)
    if rdoc is not None:
        node = rdoc.nodes["n1"]
        assert isinstance(node, Retrieve)
        question = node.query_text
        access = _replace(access, collections=frozenset(node.collections))
    retrieval, ans = docs.answer(p.ctx.tenant_id, question, access)
    if ans.abstain_reason:
        return svc._simple(
            p,
            "abstained",
            "rag",
            f"I could not find this in the documents you can read ({ans.abstain_reason}).",
        )
    report = verify(ans.text, ans.citations, docs.store, p.ctx.tenant_id)
    if not report.ok:  # never ship an unverifiable quote
        return svc._simple(
            p,
            "abstained",
            "rag",
            "The retrieved passages could not be verified.",
            limitations=tuple(report.failures),
        )
    lines = ans.text.split("\n")
    short = lines[0] if len(lines[0]) <= 280 else lines[0][:279].rstrip() + "…"
    full = "\n\n".join([*lines, *ans.notes])
    p.emit("narrative_delta", {"text": short})
    p.emit("claims_verified", {"citations": report.verified})
    conf = _confidence(
        svc,
        "rag",
        0.75 * max(0.5, retrieval.top.coverage if retrieval.top else 0.5),
        ["answer quotes documents; nothing was computed"],
    )
    resp = AskResponse(
        request_id=p.request_id,
        status="answered",
        route="rag",
        level=p.route.signals.level if p.understanding else "L1",
        certified=False,
        confidence=conf,
        answer=short,
        narrative=Narrative(short=short, full=full),
        citations=tuple(_json(c) for c in ans.citations),
        provenance=svc._provenance(
            p,
            source_ids=tuple(sorted({c["doc_id"] for c in ans.citations})),
            ir_hash=ir_hash(rdoc) if rdoc is not None else None,
            ir_version=rdoc.ir_version if rdoc is not None else None,
        ),
        assumptions=tuple(p.understanding.assumptions) if p.understanding else (),
        limitations=(UNCERT_DOC, *ans.notes),
        actions=(Action(type="feedback", label="Was this helpful?"),),
    )
    svc._remember(
        p,
        {
            "retrieval": retrieval,
            "citations": ans.citations,
            "citation_report": report,
            "features": {
                "route": "rag",
                "persona": p.persona,
                "coverage": retrieval.top.coverage if retrieval.top else 0,
            },
        },
        {
            "steps": ["A. Search the documents you may read and quote only the passages cited."],
            "metrics": [],
        },
    )
    return resp


def answer_agentic(svc: AskService, p: Plan, source_id: str, now: datetime) -> AskResponse:
    u = p.understanding
    assert u is not None
    req = Request(
        question=p.question.text if p.question else "",
        persona=p.persona,
        model=p.model,
        metrics=list(u.metrics),
        dimensions=list(u.dimensions),
        times=list(u.times),
        cues=set(u.cues),
        tz=p.ctx.timezone,
        now=now,
        locale=p.ctx.locale,
        level=u.level,
        visible_dimensions=frozenset(p.decision.dimensions),
    )
    executor = svc._executor(source_id, p.ctx)
    opts = svc._opts(p, source_id, now)

    def fresh() -> Any:  # IF-SYS-104-V03: every tool call re-authorized for this principal
        return svc.policy.decide(p.ctx, p.model, now=now)

    def run_doc(doc: IRDocument) -> ExecutionResult:
        return executor.run(
            doc, p.model, fresh(), opts, on_query=lambda nid: p.emit("query_started", {"node": nid})
        )

    def coverage(q: MetricQuery) -> int | None:
        return executor.coverage_count(q, p.model, fresh(), opts, ExecutionResult())

    def retrieve(question: str, **kw: Any) -> Retrieval:
        if svc.documents is None:
            return Retrieval((), (), "no document index is configured")
        return svc.documents.search(
            p.ctx.tenant_id, question, access_for(fresh(), p.ctx.roles), **kw
        )

    if (
        agent_runner.select_template(req, svc.plugins.agent if svc.plugins is not None else None)
        is None
        and "doc" in req.cues
        and svc.documents is not None
    ):
        # A document question that names a metric but asks for no data join: cited quotes.
        from dataclasses import replace

        p.route = replace(p.route, route="rag")
        return answer_rag(svc, p, now)
    rt = svc.config.config.runtime
    budget = Budget(queries=max(8, min(rt.max_queries_per_request, 16)))
    ext = svc.plugins.agent if svc.plugins is not None else None
    principal = Principal(
        p.ctx.tenant_id,
        p.ctx.user_id,
        tuple(p.ctx.roles),
        lambda: frozenset(fresh().metrics),  # EX-01: annotations checked against current grants
    )
    tools = Tools(run_doc, coverage, retrieve, budget, Trace(), extensions=ext, principal=principal)
    p.emit("plan", {"template": agent_runner.select_template(req, ext)})
    out = agent_runner.run(req, tools)
    if out.status == "denied":
        from insightflow.policy.engine import GENERIC_DENIAL

        return svc._simple(p, "denied", "deny", GENERIC_DENIAL)
    if out.status in ("unsupported", "abstained", "failed") or not out.short:
        msg = out.reason or "This analysis could not be completed."
        return svc._simple(
            p,
            out.status if out.status in ("unsupported", "abstained", "failed") else "unsupported",
            "agentic",
            msg[0].upper() + msg[1:] + ("" if msg.endswith(".") else "."),
            limitations=tuple(out.limitations),
        )
    return _agent_response(svc, p, out, tools)


#: Raw score of a complete, certified agentic answer before any feature lowers it.
AGENT_BASE = 0.8


def agent_score(
    p: Plan, out: Outcome, tools: Tools, certified: bool, removed: int
) -> tuple[float, list[str]]:
    """Raw agentic score (ACC-M16): the template's own quality signals (reconciliation,
    hidden values, forecast error, ...) and the request's (value-match quality, defaults,
    certification, truncation, small cells, untraceable sentences). Calibration maps it to
    a probability; each factor that applied is stated as a reason."""
    reasons = [f"template {out.template}"]
    score = AGENT_BASE
    factors: list[tuple[str, float]] = []
    u = p.understanding
    if u is not None:
        if u.value_quality < 1:
            factors.append(("a filter value was matched approximately", u.value_quality))
        if u.metric_confidence < 1:
            factors.append(("the metric was matched approximately", max(u.metric_confidence, 0.5)))
        if u.assumptions:
            factors.append(("defaults or interpretations were applied (see assumptions)", 0.95))
    if not certified:
        factors.append(("uses uncertified metric definitions", 0.9))
    if out.status == "partial":
        factors.append(("partial answer (see limitations)", 0.8))
    factors += out.quality
    warned = " ".join(tools.warnings)
    if "truncated" in warned:
        factors.append(("results were truncated", 0.8))
    if "hidden because" in warned and not out.checked_hidden:
        factors.append(("some values are hidden for privacy (small cells)", 0.9))
    if removed:
        factors.append(("sentences with untraceable numbers were removed", 0.8))
    for why, f in factors:
        score *= f
        reasons.append(why)
    return score, reasons


def _agent_response(svc: AskService, p: Plan, out: Outcome, tools: Tools) -> AskResponse:
    ev = out.evidence
    used = {d.get("dimension") for d in out.drivers} | set(out.columns[:1])
    known = svc.values.known_members(p.ctx.tenant_id, {x for x in used if x}) if used else set()
    short_check = check(out.short, ev, known_entities=known)
    full_check = check(out.full, ev, known_entities=known)
    certified = bool(tools.certified) and all(tools.certified)
    limitations = ([] if certified else [UNCERT_AGENT]) + out.limitations
    removed = len(short_check.removed_sentences) + len(full_check.removed_sentences)
    if removed:
        limitations.append(f"{removed} sentence(s) removed because a number could not be traced")
    causal = causal_violations(full_check.text)
    if causal:  # IF-SYS-104-V05: never ship causal wording outside labelled hypotheses
        limitations.append("causal wording removed: " + ", ".join(sorted(set(causal))))
    for w in tools.warnings:
        if not w.startswith("uncertified") and w not in limitations:
            limitations.append(w)
    alt = short_check.text if short_check.text != FALLBACK else ""
    rendered: list[dict[str, Any]] = list(out.visualizations)
    for name, args in out.chart_requests:
        built = getattr(chart_builders, name)(*args)
        rendered += built if isinstance(built, list) else [built]
    vis = []
    for v in rendered:
        v = dict(v)
        v["alt_text"] = alt or f"{v.get('kind', 'chart')} of the analysis"
        vis.append(_json(v))
    short = short_check.text[:280]
    p.emit("kpis", {"kpis": _json(out.kpis)})
    p.emit("chart", {"visualizations": [v.get("shape") for v in vis]})
    for s in split_sentences(short):
        p.emit("narrative_delta", {"text": s})
    p.emit("claims_verified", {"claims": len(short_check.claims), "removed": removed})
    score, reasons = agent_score(p, out, tools, certified, removed)
    conf = _confidence(svc, "agentic", score, reasons)
    status = out.status if out.status in ("answered", "partial") else "partial"
    if status == "answered" and not certified and not any("uncertified" in x for x in limitations):
        limitations.insert(0, UNCERT_AGENT)
    resp = AskResponse(
        request_id=p.request_id,
        status=status,
        route="agentic",
        level=p.route.signals.level if p.understanding else None,
        certified=certified,
        confidence=conf,
        answer=short,
        narrative=Narrative(short=short, full=full_check.text),
        kpis=tuple(KPI(**{k: _json(v) for k, v in kpi.items()}) for kpi in out.kpis),
        data=DataBlock(
            columns=out.columns,
            rows=tuple(tuple(_json(x) for x in r) for r in out.rows),
            row_count=len(out.rows),
        )
        if out.columns
        else None,
        visualizations=tuple(vis),
        drivers=tuple(_json(d) for d in out.drivers),
        forecast=_json(out.forecast) if out.forecast else None,
        citations=tuple(_json(c) for c in out.citations),
        provenance=svc._provenance(
            p,
            query_ids=tuple(tools.queries),
            ir_hash=ir_hash(out.plan) if out.plan else None,
            ir_version=out.plan.ir_version if out.plan else None,
            metric_versions={
                m: mm.version for m in out.metric_ids if (mm := p.model.model.metric(m))
            },
        ),
        assumptions=tuple(
            dict.fromkeys(
                [
                    *(p.understanding.assumptions if p.understanding else ()),
                    *out.assumptions,
                    *tools.assumptions,
                ]
            )
        ),
        limitations=tuple(dict.fromkeys(limitations)),
        actions=(Action(type="feedback", label="Was this helpful?"),),
    )
    resp = resp.model_copy(
        update={"cost": resp.cost.model_copy(update={"queries": len(tools.queries)})}
    )
    if out.plan is not None:  # U-03: the executed plan is this answer's IR (feedback, audit)
        from dataclasses import replace as _replace

        p.route = _replace(p.route, document=out.plan)
    svc._remember(
        p,
        {
            "evidence": ev,
            "claims_short": short_check,
            "claims_full": full_check,
            "trace": {
                "template": tools.trace.template,
                "events": tools.trace.events,
                "checkpoints": tools.trace.checkpoints,
                "budget": tools.budget.snapshot(),
            },
            "features": {
                "route": "agentic",
                "template": out.template,
                "persona": p.persona,
                "certified": certified,
                "status": status,
                "claims_removed": removed,
            },
            "checks": [],
            "language": "en",
        },
        {
            "steps": [
                f"A. Run the {out.template.replace('_', ' ')} analysis: every step is a "
                "governed metric query under your access, and every number in the answer "
                "comes from one of them."
            ],
            "metrics": [],
        },
    )
    return resp
