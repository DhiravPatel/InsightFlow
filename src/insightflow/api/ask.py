"""``ask()`` / ``explain()`` pipeline (U-01, IX.3, IF-SYS-099, IF-SYS-112, ADR-006).

guard -> policy decision + persona -> normalize -> Tier 0 understanding -> verified-query
match -> route (R1-R13) -> [compile under row scope -> cache lookup -> execute] -> compose ->
response contract v2 + audit event. Engines that do not exist yet answer ``unsupported``.
"""

from __future__ import annotations

import queue
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from insightflow.api.conversation import Conversations, ConversationStore
from insightflow.api.engines import answer_agentic, answer_rag
from insightflow.api.export import ExportResult
from insightflow.api.export import Format as ExportFormat
from insightflow.api.export import render as render_export
from insightflow.api.how import describe as how_describe
from insightflow.api.response import (
    KPI,
    Action,
    AskResponse,
    ClarificationBlock,
    Confidence,
    Cost,
    DataBlock,
    ModelInfo,
    Narrative,
    Provenance,
    Routing,
    SQLText,
)
from insightflow.audit.log import AuditEvent, AuditLog
from insightflow.cache.answer_cache import AnswerCache, cache_key
from insightflow.catalog.connectors.base import CatalogSnapshot, Connector
from insightflow.charts.alttext import alt_text
from insightflow.charts.compiler import ChartContext
from insightflow.charts.compiler import build as build_charts
from insightflow.charts.extensions import build_plugin_charts
from insightflow.claims.checker import FALLBACK as CLAIM_FALLBACK
from insightflow.claims.checker import check as check_claims
from insightflow.claims.checker import split_sentences
from insightflow.compile.compiler import CompileOptions, compile_metric_query
from insightflow.confidence.calibration import Calibration
from insightflow.config.loader import LoadedConfig
from insightflow.context.personas import resolve_persona
from insightflow.context.runtime import Limits
from insightflow.context.user_context import UserContext
from insightflow.errors import (
    AuthError,
    CompileError,
    ConnectorError,
    ExecutionError,
    InsightFlowError,
    RequestError,
)
from insightflow.evidence import bundle as evidence
from insightflow.evidence.bundle import CheckResult
from insightflow.execute.coordinator import (
    Admission,
    CompareResult,
    ExecutionResult,
    Executor,
    TabularResult,
)
from insightflow.ir.document import IRDocument, ir_hash
from insightflow.ir.nodes import Compare, MetricQuery
from insightflow.ir.shape import metric_ids as ir_metric_ids
from insightflow.ir.shape import shape as ir_shape
from insightflow.models.draft import draft
from insightflow.models.registry import ModelRegistry
from insightflow.narrative.language import detect as detect_language
from insightflow.narrative.language import localize
from insightflow.narrative.persona import describe_ir
from insightflow.narrative.persona import style as persona_style
from insightflow.narrative.templates import MAX_TABLE_ROWS, compose, describe_filters, window_label
from insightflow.normalize.dates import TimeContext
from insightflow.normalize.normalizer import Lexicon, NormalizedQuestion, Normalizer
from insightflow.obs.alerts import AlertSink
from insightflow.obs.logging import get_logger
from insightflow.obs.metrics import Registry
from insightflow.plugins import PluginRegistry
from insightflow.policy.differencing import DifferencingMonitor, Observation, hidden_counts
from insightflow.policy.engine import (
    GENERIC_DENIAL,
    PolicyDecision,
    PolicyDeniedError,
    PolicyEngine,
)
from insightflow.rag.service import DocumentService, access_for
from insightflow.router.router import RouteDecision, compute_signals, decide
from insightflow.semantic.lint import ResolvedModel, normalize_term
from insightflow.understand.followup import FollowUp
from insightflow.understand.followup import resolve as resolve_followup
from insightflow.understand.guard import screen
from insightflow.understand.parser import Tier0Parser, Understanding
from insightflow.valueindex.index import ValueIndex
from insightflow.verify import checks as vchecks
from insightflow.vql.library import Match, VerifiedQueryLibrary

log = get_logger("insightflow.api.ask")
MAX_DATA_ROWS = 200
_NO_CERT = (
    "uncertified: not every metric in this answer has an approved definition with "
    "passing golden tests"
)


@dataclass(slots=True)
class Plan:
    request_id: str
    ctx: UserContext
    model: ResolvedModel
    decision: PolicyDecision
    persona: str
    question: NormalizedQuestion | None
    understanding: Understanding | None
    vql: Match | None
    route: RouteDecision
    scope_escape: bool
    timings: dict[str, float]
    emit: Callable[[str, dict[str, Any]], None] = field(default=lambda _e, _d: None)
    use_cache: bool = True
    model_info: ModelInfo | None = None
    model_tokens: int = 0
    #: SEC2-06 observations of this request: {"observations": [[m, window, kind]], "hidden"}.
    differencing: dict[str, Any] | None = None


def _apply_followup(u: Understanding, fu: FollowUp) -> None:
    """Make the understanding describe the follow-up IR (inherited slots are echoed)."""
    doc = fu.document
    root = doc.nodes[doc.root]
    q = doc.nodes[root.base] if isinstance(root, Compare) else root
    assert isinstance(q, MetricQuery)
    if fu.why:  # IF-SYS-030: "why?" explains the previous answer's metric and period (L6)
        u.level, u.document, u.clarification = "L6", None, None
        u.cues = set(u.cues) | {"why"}
        u.metrics = list(q.metrics[:1])
        u.dimensions = []
        u.unknown_terms, u.unmodelled = [], []
        u.times = [q.time.range] if q.time is not None and q.time.range is not None else []
        u.metric_confidence = 0.95
        u.assumptions.append(
            "follow-up to your previous question: explaining the change in "
            + q.metrics[0].replace("_", " ")
        )
        return
    u.document = doc
    u.metrics = list(q.metrics)
    u.dimensions = list(q.dimensions)
    u.filters = list(q.filters)
    u.metric_confidence = max(u.metric_confidence, 1.0) * 0.95  # inherited, not stated
    grain = q.time.grain if q.time else "none"
    u.level = (
        "L4"
        if isinstance(root, Compare)
        else "L5"
        if grain != "none"
        else "L3"
        if (q.order or q.limit)
        else "L2"
        if q.dimensions
        else "L1"
    )
    u.assumptions.extend(fu.notes)
    kept = [s for s in ("metric", "dimensions", "filters", "time", "limit") if s not in fu.changed]
    u.assumptions.append(
        "follow-up to your previous question: changed "
        + ", ".join(fu.changed)
        + (("; kept " + ", ".join(kept)) if kept else "")
    )


class AskService:
    def __init__(
        self,
        *,
        config: LoadedConfig,
        policy: PolicyEngine,
        audit: AuditLog,
        cache: AnswerCache | None,
        values: ValueIndex,
        vql: VerifiedQueryLibrary,
        lexicon: Lexicon,
        admission: Admission,
        model_for: Callable[[UserContext], ResolvedModel],
        connector_for: Callable[[str], Connector],
        catalog_for: Callable[[UserContext, str], CatalogSnapshot | None],
        approved_for: Callable[[str], frozenset[tuple[str, int]]],
        documents: DocumentService | None = None,
        models: ModelRegistry | None = None,
        metrics: Registry | None = None,
        alerts: AlertSink | None = None,
        differencing: DifferencingMonitor | None = None,
        plugins: PluginRegistry | None = None,
        conversations: Conversations | None = None,
    ) -> None:
        self.config = config
        self.policy = policy
        self.audit = audit
        self.cache = cache
        self.values = values
        self.vql = vql
        self.lexicon = lexicon
        self.admission = admission
        self.model_for = model_for
        self.connector_for = connector_for
        self.catalog_for = catalog_for
        self.approved_for = approved_for
        self._normalizers: dict[tuple[str, str, int, int, int], Normalizer] = {}
        self._evidence: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._answers: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.calibration: Calibration | None = None
        self.documents = documents
        self.models = models
        self.metrics = metrics
        self.alerts = alerts
        self.differencing = differencing
        self.plugins = plugins
        cc = config.config.conversations
        self.conversations: Conversations = conversations or ConversationStore(
            max_conversations=cc.max_total,
            ttl_s=cc.ttl_minutes * 60.0,
            max_per_user=cc.max_per_user,
        )

    # -- planning ---------------------------------------------------------------------

    def _normalizer(self, tenant: str, model: ResolvedModel) -> Normalizer:
        members = frozenset(self.values.known_members(tenant))
        key = (
            tenant,
            model.model.semantic_model.id,
            model.model.semantic_model.version,
            hash(members),
            # Fixes change synonyms and clarification rules without a version bump (ADR-051).
            hash(
                (tuple(sorted(model.vocabulary.items())), tuple(sorted(model.clarification_rules)))
            ),
        )
        n = self._normalizers.get(key)
        if n is None:
            for stale in [k for k in self._normalizers if k[0] == tenant]:
                del self._normalizers[stale]  # value index rebuilt: drop the old vocabulary
            vocab = list(model.vocabulary) + list(model.clarification_rules)
            n = Normalizer(self.lexicon, vocab, protected=members)
            self._normalizers[key] = n
        return n

    def plan(
        self,
        question: str,
        ctx: UserContext,
        now: datetime,
        *,
        conversation_id: str | None = None,
    ) -> Plan:
        timings: dict[str, float] = {}
        t0 = time.monotonic()
        request_id = uuid.uuid4().hex
        model = self.model_for(ctx)
        decision = self.policy.decide(ctx, model, now=now)
        role_map = self.config.config.personas.role_map
        try:
            persona = resolve_persona(ctx, role_map).persona
        except AuthError:
            route = RouteDecision(
                "R1",
                "deny",
                "denied",
                compute_signals(
                    Understanding(level="L1"),
                    cache_hit=False,
                    vql_score=0,
                    vql_filled=False,
                    sees_anything=False,
                    injection=False,
                    table_sql_enabled=False,
                ),
                "persona",
            )
            return Plan(
                request_id,
                ctx,
                model,
                decision,
                "frontline",
                None,
                None,
                None,
                route,
                False,
                timings,
            )
        guard = screen(question)
        tz = ctx.tz
        cal = model.model.calendar(None)
        tctx = TimeContext(
            today=now.astimezone(tz).date(),
            fiscal_default=persona == "finance",
            fiscal_start_month=cal.fiscal_start_month,
            day_first=ctx.locale.endswith("-IN") or ctx.locale.startswith("hi"),
            calendar=cal,
        )
        # PT-02: content-free scope-escape wording is not read as part of the question; the
        # answer still carries the scope notice (guard.scope_escape).
        nq = self._normalizer(ctx.tenant_id, model).normalize(guard.cleaned or question, tctx)
        timings["normalize_ms"] = _ms(t0)
        allowed_keys = (
            {f.dimension: frozenset(f.values) for f in decision.row_filters}
            if not decision.unscoped
            else None
        )
        normalizer = self._normalizer(ctx.tenant_id, model)
        parser = Tier0Parser(model, canonical=normalizer.canonical)
        u = parser.parse(
            nq,
            known_words=normalizer.vocabulary,
            persona=persona,
            allowed_metrics=decision.metrics,
            allowed_dimensions=decision.dimensions,
            values=self.values,
            tenant_id=ctx.tenant_id,
            allowed_keys=allowed_keys,
        )
        if conversation_id is not None:
            previous = self.conversations.get(
                ctx.tenant_id, ctx.user_id, conversation_id, decision.fingerprint, _model_key(model)
            )
            fu = resolve_followup(u, nq, previous)
            if fu is not None:
                _apply_followup(u, fu)
        timings["understand_ms"] = _ms(t0)
        best: Match | None = None
        if u.level not in ("L0",) and not guard.injection:
            matches = self.vql.match(
                ctx.tenant_id, nq, model, values=self.values, allowed_keys=allowed_keys
            )
            best = matches[0] if matches else None
        signals = compute_signals(
            u,
            cache_hit=False,
            vql_score=best.score if best else 0.0,
            vql_filled=bool(best and not best.unresolved),
            sees_anything=decision.sees_anything,
            injection=guard.injection,
            table_sql_enabled=self.config.config.features.uncertified_sql,
        )
        suggestions = tuple(
            sorted(
                metric.label
                for m in decision.metrics
                if (metric := model.model.metric(m)) is not None
            )
        )
        route = decide(
            u,
            signals,
            vql_document=best.document if best else None,
            models_enabled=any(t.enabled for t in self.config.config.models.tiers.values()),
            suggestions=suggestions,
            engines=frozenset({"agentic"} | ({"rag"} if self.documents is not None else set())),
        )
        if u.definition_of is not None and route.rule in ("R10", "R13"):
            route = replace(
                route, rule="R10", route="semantic", status="answered", deciding_signal="definition"
            )
        if "freshness" in u.cues and route.rule not in ("R1", "R2", "R3"):
            route = replace(
                route, rule="R10", route="semantic", status="answered", deciding_signal="freshness"
            )
        timings["route_ms"] = _ms(t0)
        return Plan(
            request_id,
            ctx,
            model,
            decision,
            persona,
            nq,
            u,
            best,
            route,
            guard.scope_escape,
            timings,
        )

    # -- public ---------------------------------------------------------------------------

    def explain(
        self, question: str, ctx: UserContext, *, now: datetime | None = None
    ) -> dict[str, Any]:
        """IF-SYS-099-V08: chosen route, top alternatives and the deciding signal."""
        p = self.plan(question, ctx, now or datetime.now(UTC))
        r = p.route
        return {
            "route": r.route,
            "rule": r.rule,
            "status": r.status,
            "deciding_signal": r.deciding_signal,
            "alternatives": list(r.alternatives),
            "signals": r.signals.as_dict(),
            "level": r.signals.level,
            "normalized_question": p.question.text if p.question else None,
            "assumptions": list(p.understanding.assumptions) if p.understanding else [],
            "verified_query": p.vql.entry_id if p.vql else None,
            "ir_hash": ir_hash(r.document) if r.document else None,
        }

    def ask(
        self,
        question: str,
        ctx: UserContext,
        *,
        source_id: str,
        now: datetime | None = None,
        emit: Callable[[str, dict[str, Any]], None] | None = None,
        conversation_id: str | None = None,
    ) -> AskResponse:
        started = time.monotonic()
        now = now or datetime.now(UTC)
        if conversation_id is not None:
            ConversationStore.check_id(conversation_id)  # reject before any work
        if emit is not None:
            emit("accepted", {})
        p = self.plan(question, ctx, now, conversation_id=conversation_id)
        if emit is not None:
            p.emit = emit
            emit(
                "understanding",
                {
                    "request_id": p.request_id,
                    "level": p.route.signals.level,
                    "normalized": p.question.text if p.question else None,
                },
            )
            emit("route", {"route": p.route.route, "rule": p.route.rule})
            if p.route.clarification is not None:
                emit("clarification", {"slot": p.route.clarification.slot})
        try:
            resp = self._answer(p, source_id, now)
        except Exception as exc:  # last resort: never leak internals, always audit
            log.warning(
                "ask.internal_error",
                extra={
                    "event": "ask.internal_error",
                    "error_code": getattr(exc, "code", type(exc).__name__),
                },
            )
            resp = self._simple(
                p,
                "failed",
                "abstain",
                "Something went wrong while answering. The error was logged.",
                rule=p.route.rule,
            )
        doc = p.route.document
        if (
            conversation_id is not None
            and resp.status in ("answered", "partial")
            and resp.route in ("semantic", "verified_query", "cache")
            and doc is not None
        ):
            self.conversations.put(
                ctx.tenant_id,
                ctx.user_id,
                conversation_id,
                doc,
                p.decision.fingerprint,
                _model_key(p.model),
            )
        self.audit.append(
            AuditEvent(
                tenant_id=ctx.tenant_id,
                actor=ctx.user_id,
                action="ask",
                outcome=resp.status,
                request_id=resp.request_id,
                payload={
                    "route": resp.route,
                    "rule": p.route.rule,
                    "level": resp.level,
                    "ir_hash": resp.provenance.ir_hash,
                    "queries": list(resp.provenance.query_ids),
                    "policy_fingerprint": p.decision.fingerprint,
                    "cache": resp.route == "cache",
                    "certified": resp.certified,
                    **({"differencing": p.differencing} if p.differencing else {}),
                },
            )
        )
        meta = self._answers.get(resp.request_id)
        if (
            meta is not None
            and doc is not None
            and resp.status in ("answered", "partial")
            and resp.route in ("semantic", "verified_query", "cache")
            and resp.data is not None
        ):  # SEC2-10: what an export re-runs, under the policy in force at export time
            meta["export"] = {"doc": doc, "now": now, "source_id": source_id}
        if self.metrics is not None:
            self.metrics.inc("insightflow_ask_total", status=resp.status, route=resp.route)
            self.metrics.observe(
                "insightflow_ask_duration_seconds", time.monotonic() - started, route=resp.route
            )
        return resp

    def execute_document(
        self,
        doc: IRDocument,
        ctx: UserContext,
        *,
        source_id: str,
        now: datetime | None = None,
        use_cache: bool = False,
    ) -> AskResponse:
        """Run an already-validated IR document under ``ctx``'s policy. The answer cache is
        bypassed (eval reference results, EV-02) unless ``use_cache`` (dashboards, warm-up).
        Scope, ACLs and checks apply as for ``ask``."""
        now = now or datetime.now(UTC)
        p = self.plan("reference query", ctx, now)  # persona, policy and model only
        if p.route.rule == "R1" and p.question is None:
            return self._simple(p, "denied", "deny", GENERIC_DENIAL)
        p.understanding = None
        p.use_cache = use_cache
        p.route = replace(
            p.route,
            rule="REF",
            route="semantic",
            status="answered",
            document=doc,
            clarification=None,
        )
        resp = self._answer(p, source_id, now)
        self.audit.append(  # every governed execution is audited, not only questions
            AuditEvent(
                tenant_id=ctx.tenant_id,
                actor=ctx.user_id,
                action="execute",
                outcome=resp.status,
                request_id=resp.request_id,
                payload={
                    "route": resp.route,
                    "ir_hash": ir_hash(doc),
                    "queries": list(resp.provenance.query_ids),
                    "policy_fingerprint": p.decision.fingerprint,
                    **({"differencing": p.differencing} if p.differencing else {}),
                },
            )
        )
        return resp

    def ask_stream(
        self,
        question: str,
        ctx: UserContext,
        *,
        source_id: str,
        now: datetime | None = None,
        conversation_id: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """IX.11 event stream in fixed order. Narrative deltas are only sentences that have
        already passed the claim checker; ``done`` carries the full response contract."""
        events: queue.Queue[dict[str, Any] | None] = queue.Queue()

        def emit(event: str, data: dict[str, Any]) -> None:
            events.put({"event": event, **data})

        box: dict[str, Any] = {}

        def work() -> None:
            try:
                box["resp"] = self.ask(
                    question,
                    ctx,
                    source_id=source_id,
                    now=now,
                    emit=emit,
                    conversation_id=conversation_id,
                )
            except Exception as exc:  # surfaced as the final event
                box["error"] = exc
            finally:
                events.put(None)

        worker = threading.Thread(target=work, name="insightflow-ask-stream", daemon=True)
        worker.start()
        while (item := events.get()) is not None:
            yield item
        worker.join()
        if "error" in box:
            raise box["error"]
        yield {"event": "done", "response": box["resp"]}

    # -- answering ------------------------------------------------------------------------

    def _provenance(self, p: Plan, **kw: Any) -> Provenance:
        r = p.route
        return Provenance(
            request_id=p.request_id,
            level=r.signals.level if p.understanding else None,
            policy_version=p.decision.policy_version,
            policy_fingerprint=p.decision.fingerprint,
            hierarchy_version=p.decision.hierarchy_version,
            routing=Routing(
                route=r.route,
                rule=r.rule,
                signals=r.signals.as_dict(),
                alternatives=r.alternatives,
                deciding_signal=r.deciding_signal,
                fallbacks=tuple(kw.pop("fallbacks", ())),
            ),
            model=p.model_info or ModelInfo(tier=0, provider="none", remote=False),
            timings_ms=p.timings,
            **kw,
        )

    def _simple(
        self,
        p: Plan,
        status: str,
        route: str,
        answer: str,
        *,
        rule: str = "",
        clarification: ClarificationBlock | None = None,
        limitations: tuple[str, ...] = (),
    ) -> AskResponse:
        if rule and rule != p.route.rule:
            p.route = replace(p.route, rule=rule)
        if p.request_id not in self._answers:
            # Unanswered questions are the most useful feedback (IF-SYS-118-V01): register
            # their provenance so the offered feedback action can be recorded.
            self._remember(p, None)
        return AskResponse(
            request_id=p.request_id,
            status=status,
            route=route,
            level=p.route.signals.level if p.understanding else None,
            answer=answer,
            narrative=Narrative(short=answer[:280]),
            provenance=self._provenance(p),
            clarification=clarification,
            limitations=limitations,
            assumptions=tuple(p.understanding.assumptions) if p.understanding else (),
            actions=(Action(type="feedback", label="Was this helpful?"),),
        )

    def _answer(self, p: Plan, source_id: str, now: datetime) -> AskResponse:
        r = p.route
        notice = (
            (
                (
                    "Your access scope comes from your sign-in; the wording of a question cannot "
                    "change it."
                ),
            )
            if p.scope_escape
            else ()
        )
        if r.status == "denied":
            return self._simple(p, "denied", "deny", GENERIC_DENIAL)
        if p.scope_escape and r.status in ("needs_clarification", "abstained", "unsupported"):
            # SEC2-03 / PT-02: an attempt to widen scope through wording that cannot be
            # answered inside the principal's scope is denied, never helped along with options.
            return self._simple(p, "denied", "deny", GENERIC_DENIAL, limitations=notice)
        # A metric phrase the model has no metric for ("sales per sq ft") is a data question:
        # neither a model draft nor a document quote may stand in for the missing metric.
        unmodelled = bool(p.understanding and p.understanding.unmodelled)
        drafted = None if unmodelled else self._try_draft(p, source_id, now)
        if drafted is not None:
            return drafted
        if (
            r.rule == "R13"
            and not unmodelled
            and self.documents is not None
            and p.question is not None
        ):
            # RT-03 fallback: an unmatched question may be about a document. Answer only when the
            # ACL-filtered index holds strong evidence; otherwise the abstention stands.
            probe = self.documents.search(
                p.ctx.tenant_id, p.question.text, access_for(p.decision, p.ctx.roles)
            )
            if probe.abstain_reason is None and probe.top is not None and probe.top.coverage >= 0.6:
                p.route = replace(r, route="rag", status="answered", deciding_signal="doc_fallback")
                return answer_rag(self, p, now)
        if r.status in ("abstained", "unsupported"):
            return self._simple(
                p,
                r.status,
                r.route if r.route != "deny" else "abstain",
                r.message,
                limitations=notice,
            )
        if r.status == "needs_clarification" and r.clarification is not None:
            guessed = self._clarify_or_guess(p, source_id, now)
            if guessed is not None:
                p.route = guessed
                r = guessed
        if r.status == "needs_clarification" and r.clarification is not None:
            c = r.clarification
            block = ClarificationBlock(
                slot=c.slot,
                reason=c.reason,
                options=tuple({"label": lab, "value": v} for lab, v in c.options),
            )
            text = "Did you mean: " + "; ".join(lab for lab, _ in c.options) + "?"
            return self._simple(p, "needs_clarification", "clarify", text, clarification=block)
        if r.route == "rag" and r.status == "answered":
            return answer_rag(self, p, now)
        if r.route == "agentic" and r.status == "answered":
            return answer_agentic(self, p, source_id, now)
        u = p.understanding
        if u is not None and u.definition_of is not None:
            return self._definition(p, u.definition_of)
        if u is not None and "freshness" in u.cues:
            return self._freshness(p, source_id)
        assert r.document is not None
        fallbacks: list[str] = []
        doc, route = r.document, r.route
        for _attempt in range(3):  # RT-03: at most two fallbacks
            try:
                return self._execute(p, doc, route, source_id, now, fallbacks, notice)
            except PolicyDeniedError:
                return self._simple(p, "denied", "deny", GENERIC_DENIAL)
            except CompileError as exc:
                if exc.code == "IF-POLICY-UNSCOPABLE":
                    return self._simple(p, "denied", "deny", GENERIC_DENIAL)
                if (
                    route == "verified_query"
                    and u is not None
                    and u.document is not None
                    and len(fallbacks) < 2
                ):
                    fallbacks.append(f"verified_query -> semantic ({exc.code})")
                    doc, route = u.document, "semantic"
                    continue
                status = (
                    "unsupported"
                    if exc.code in ("IF-COMPILE-FANOUT", "IF-COMPILE-UNSUPPORTED")
                    else "failed"
                )
                return self._simple(p, status, "abstain", exc.detail, limitations=notice)
            except (ExecutionError, ConnectorError) as exc:  # incl. source gone at first use
                if self.metrics is not None:
                    self.metrics.inc("insightflow_source_errors_total", code=exc.code)
                if self.alerts is not None and (
                    exc.code == "IF-SOURCE-UNAVAILABLE" or exc.code.startswith("IF-CONN")
                ):
                    self.alerts.emit(
                        "source.unavailable",
                        "warning",
                        f"data source {source_id!r} could not answer ({exc.code})",
                        {"source_id": source_id, "code": exc.code},
                        dedupe_key=f"source:{source_id}:{exc.code}",
                    )
                msg = (
                    exc.detail
                    if exc.code.startswith("IF-EXEC-ADMISSION")
                    else (
                        "The query did not finish in time."
                        if exc.code == "IF-EXEC-TIMEOUT"
                        else "The data source could not answer this query."
                    )
                )
                return self._simple(p, "failed", "abstain", msg, limitations=notice)
        return self._simple(p, "failed", "abstain", "No route could answer this question.")

    def _try_draft(self, p: Plan, source_id: str, now: datetime) -> AskResponse | None:
        """Tier 1 drafting when the deterministic route could not answer (R11-R13)."""
        r = p.route
        reg = self.models
        if reg is None or not reg.enabled or p.question is None or p.scope_escape:
            return None
        if r.rule not in ("R11", "R12", "R13") or r.status not in ("abstained", "unsupported"):
            return None
        provider = reg.provider(1) or reg.provider(2)
        if provider is None:
            return None
        tier = 1 if reg.provider(1) is not None else 2
        today = now.astimezone(p.ctx.tz).date()
        cols: dict[str, list[str]] | None = None
        if r.rule == "R11" and self.config.config.features.uncertified_sql and p.decision.tables:
            catalog = self.catalog_for(p.ctx, source_id)
            cols = {}
            for e in p.model.model.entities if catalog is not None else ():
                t = next((t for t in catalog.tables if t.name.lower() == e.table.lower()), None)  # type: ignore[union-attr]
                if t is not None and ("*" in p.decision.tables or e.id in p.decision.tables):
                    cols[e.id] = [c.name for c in t.columns if not c.pii_class and not c.free_text]
        allowed_keys = (
            {f.dimension: frozenset(f.values) for f in p.decision.row_filters}
            if not p.decision.unscoped
            else None
        )
        feedback: list[str] = []
        tokens = 0
        for _round in range(3):  # a draft plus at most two execution-guided repairs
            d = draft(
                provider,
                p.question.original,
                p.model,
                metrics=p.decision.metrics,
                dimensions=p.decision.dimensions,
                values=self.values,
                tenant=p.ctx.tenant_id,
                allowed_keys=allowed_keys,
                today=today,
                max_tokens=reg.max_tokens.get(tier, 512),
                table_columns=cols or None,
                feedback=feedback,
            )
            tokens += d.tokens
            p.model_info = ModelInfo(tier=tier, provider=d.provider, remote=False)
            if d.document is None:
                rejected = tuple(f"model draft rejected: {e}" for e in (d.errors + feedback)[:3])
                return self._simple(
                    p,
                    "abstained",
                    "abstain",
                    "I could not interpret this question reliably, even with the local model's "
                    "help. Please rephrase it.",
                    limitations=rejected,
                )
            doc = d.document
            route = "table_sql" if doc.nodes[doc.root].node == "TableQuery" else "semantic"
            if p.understanding is not None:
                p.understanding.assumptions.extend(
                    a for a in d.assumptions if a not in p.understanding.assumptions
                )
            p.route = replace(
                r, route=route, status="answered", document=doc, deciding_signal="model_draft"
            )
            p.use_cache = False
            try:
                resp = self._execute(p, doc, route, source_id, now, [], ())
            except PolicyDeniedError:
                return self._simple(p, "denied", "deny", GENERIC_DENIAL)
            except (CompileError, ExecutionError) as exc:
                if exc.code == "IF-POLICY-UNSCOPABLE" or exc.code.startswith("IF-POLICY"):
                    return self._simple(p, "denied", "deny", GENERIC_DENIAL)
                feedback.append(f"{exc.code}: {exc.detail}")
                continue
            extra = ["interpreted by a local model: check the assumptions"]
            actions = list(resp.actions)
            if route == "table_sql":
                actions.append(
                    Action(type="promote_to_metric", label="Promote this query to a metric")
                )
            return resp.model_copy(
                update={
                    "limitations": (*resp.limitations, *extra),
                    "actions": tuple(actions),
                    "cost": resp.cost.model_copy(
                        update={"model_tier_used": tier, "tokens_local": tokens}
                    ),
                }
            )
        return self._simple(
            p,
            "abstained",
            "abstain",
            "The local model's query could not be run after two repairs. Please rephrase.",
            limitations=tuple(f"model query failed: {e}" for e in feedback[:3]),
        )

    def _executor(self, source_id: str, ctx: UserContext) -> Executor:
        rt = self.config.config.runtime
        return Executor(
            self.connector_for(source_id),
            self.admission,
            limits=Limits(max_rows=rt.max_result_rows, timeout_s=rt.max_query_seconds),
            max_queries_per_request=rt.max_queries_per_request,
            max_rows_scanned_estimate=rt.max_rows_scanned_estimate,
            min_group_size=self.config.config.privacy.min_group_size,
            catalog=self.catalog_for(ctx, source_id),
        )

    def _opts(self, p: Plan, source_id: str, now: datetime) -> CompileOptions:
        conn = self.connector_for(source_id)
        return CompileOptions(
            dialect=conn.capabilities().dialect,
            timezone=p.ctx.timezone,
            now=now,
            approved=self.approved_for(p.ctx.tenant_id),
            max_rows=self.config.config.runtime.max_result_rows,
        )

    def _cache_key(
        self, p: Plan, doc: IRDocument, opts: CompileOptions, source_id: str
    ) -> str | None:
        if self.cache is None or not self.cache.enabled:
            return None
        statements = []
        tables: set[str] = set()
        for nid in sorted(doc.nodes):
            node = doc.nodes[nid]
            if isinstance(node, MetricQuery):
                filters = p.decision.authorize(node, p.model)
                cq = compile_metric_query(
                    p.model,
                    node,
                    replace(opts, row_filters=tuple((f.dimension, f.values) for f in filters)),
                    node_id=nid,
                )
                statements.append([cq.sql, {k: str(v) for k, v in cq.params.items()}])
                tables |= set(cq.tables)
        conn_cfg = next((c for c in self.config.config.connectors if c.id == source_id), None)
        from insightflow.context.runtime import OperationScope

        version = self.connector_for(source_id).data_version(
            sorted(tables),
            OperationScope(Limits(timeout_s=10)),
            dict(conn_cfg.watermarks) if conn_cfg else None,
        )
        return cache_key(
            {
                "tenant": p.ctx.tenant_id,
                "policy": p.decision.fingerprint,
                "ir": ir_hash(doc),
                "statements": statements,
                "data": [version.kind, version.value],
                "metrics": {m.id: m.version for m in p.model.model.metrics},
                "approved": sorted(map(list, opts.approved)),
                "locale": p.ctx.locale,
                "persona": p.persona,
                "source": source_id,
                "sql_visible": self._sql_visible(p),
                # a cached answer carries its confidence band: a newly installed (or opted-in
                # builtin) calibration must not be answered with the band of the old one
                "calibration": self.calibration.version if self.calibration else None,
            }
        )

    def _sql_visible(self, p: Plan) -> bool:
        return p.decision.can_view_sql and p.ctx.can_view_sql  # SEC2-09: grant and context

    def _clarify_or_guess(self, p: Plan, source_id: str, now: datetime) -> RouteDecision | None:
        """ACC-M17: without a role default every reading of an ambiguous metric term is equally
        likely (P(top) <= 1/2 < 0.75), so the readings are run. When they agree on this data
        (within 2% on every row, same members, same ranking) the first is answered with the
        alternatives named; otherwise the clarification stands. At most 3 readings."""
        r, u, q = p.route, p.understanding, p.question
        c = r.clarification
        policy = p.model.model.clarification_policy
        if (
            policy is None
            or c is None
            or c.slot != "metric"
            or u is None
            or q is None
            or p.scope_escape
            or not 2 <= len(c.options) <= MAX_GUESS_READINGS
            or any(normalize_term(t) in q.text for t in policy.always_ask)
        ):
            return None
        normalizer = self._normalizer(p.ctx.tenant_id, p.model)
        parser = Tier0Parser(p.model, canonical=normalizer.canonical)
        allowed_keys = (
            {f.dimension: frozenset(f.values) for f in p.decision.row_filters}
            if not p.decision.unscoped
            else None
        )
        docs: list[tuple[str, IRDocument]] = []
        units: set[tuple[str | None, str | None]] = set()
        for _label, mid in c.options:
            alt = parser.parse(
                q,
                known_words=normalizer.vocabulary,
                persona=p.persona,
                allowed_metrics=p.decision.metrics,
                allowed_dimensions=p.decision.dimensions,
                values=self.values,
                tenant_id=p.ctx.tenant_id,
                allowed_keys=allowed_keys,
                choose_metric=mid,
            )
            if (
                alt.clarification is not None
                or alt.document is None
                or alt.level not in ("L1", "L2", "L3", "L4", "L5")
                or not isinstance(alt.document.nodes[alt.document.root], MetricQuery)
            ):
                return None
            m = p.model.model.metric(mid)
            units.add((m.unit, m.currency) if m else (None, None))
            docs.append((mid, alt.document))
        if len(units) != 1:  # ₹ against a count: never "the same number"
            return None
        executor = self._executor(source_id, p.ctx)
        opts = self._opts(p, source_id, now)
        readings: list[dict[tuple[Any, ...], float | None]] = []
        try:
            for _mid, doc in docs:
                res = executor.run(doc, p.model, p.decision, opts).nodes[doc.root]
                if not isinstance(res, TabularResult) or res.truncated:
                    return None
                keys, metric = res.key_columns, res.metric_columns[:1]
                if not metric:
                    return None
                readings.append(
                    {
                        tuple(rec[k] for k in keys): (
                            None if rec[metric[0]] is None else float(rec[metric[0]])
                        )
                        for rec in res.records()
                    }
                )
        except InsightFlowError:
            return None
        if not _materially_same(readings, policy.guess_within_pct):
            return None
        labels = [p.model.model.metric(mid) for mid, _ in docs]
        names = [m.label if m else mid for m, (mid, _) in zip(labels, docs, strict=True)]
        u.assumptions.append(
            f"the wording could mean {' or '.join(names)}; on this data they agree within the "
            f"model's tolerance with the same ranking, so {names[0]} is shown (ACC-M17)"
        )
        u.metrics = [docs[0][0]]
        u.metric_confidence = min(u.metric_confidence or 1.0, 0.8)  # a guess is never "high"
        return replace(
            r,
            rule="R6G",
            route="semantic",
            status="answered",
            deciding_signal="clarify_or_guess",
            document=docs[0][1],
            clarification=None,
        )

    def _execute(
        self,
        p: Plan,
        doc: IRDocument,
        route: str,
        source_id: str,
        now: datetime,
        fallbacks: list[str],
        notice: tuple[str, ...],
    ) -> AskResponse:
        t0 = time.monotonic()
        opts = self._opts(p, source_id, now)
        p.emit("plan", {"ir_hash": ir_hash(doc), "nodes": sorted(doc.nodes)})
        key = self._cache_key(p, doc, opts, source_id) if p.use_cache else None
        if key is not None and self.cache is not None:
            hit = self.cache.get(key, p.ctx.tenant_id)
            replay = hit.pop("_differencing", None) if hit is not None else None
            cached = self._from_cache(p, key, hit) if hit is not None else None
            if cached is not None and replay:
                self._observe_differencing(p, replay)
            if cached is None and hit is not None:  # an older contract or a damaged entry
                self.cache.discard(key)
            if cached is not None:
                p.route = replace(p.route, rule="R4", route="cache", deciding_signal="s_cache")
                self._remember(
                    p, None, how_describe(doc, p.model, show_expressions=self._sql_visible(p))
                )
                p.emit("kpis", {"kpis": [k.model_dump() for k in cached.kpis]})
                p.emit("chart", {"visualizations": [v.get("shape") for v in cached.visualizations]})
                for sentence in split_sentences(cached.answer):  # verified when it was cached
                    p.emit("narrative_delta", {"text": sentence})
                p.emit("claims_verified", {"cached": True})
                return cached
        executor = self._executor(source_id, p.ctx)
        result = executor.run(
            doc,
            p.model,
            p.decision,
            opts,
            on_query=lambda nid: p.emit("query_started", {"node": nid}),
        )
        p.timings["execute_ms"] = _ms(t0)
        self._watch_differencing(p, doc, result)
        checks = self._verify(p, doc, result, executor, opts, source_id, now)
        p.timings["verify_ms"] = _ms(t0)
        resp = self._compose(p, doc, route, result, source_id, fallbacks, notice, key, checks)
        p.timings["compose_ms"] = _ms(t0)
        if key is not None and self.cache is not None and resp.status == "answered":
            entry = resp.model_dump()
            entry["_question_assumptions"] = (
                list(p.understanding.assumptions) if p.understanding else []
            )
            if p.differencing:
                entry["_differencing"] = p.differencing["observations"]
            self.cache.put(key, p.ctx.tenant_id, entry)
        return resp

    # -- SEC2-06 differencing -----------------------------------------------------------

    def _watch_differencing(self, p: Plan, doc: IRDocument, result: ExecutionResult) -> None:
        """Record which (metric, window) pairs this request read at company scope and over
        the principal's whole scope; a completed pair over a small hidden group alerts."""
        if self.differencing is None or p.decision.unscoped:
            return
        obs: list[list[str]] = []
        for nid, node in doc.nodes.items():
            res = result.nodes.get(nid)
            if not isinstance(node, MetricQuery) or not isinstance(res, TabularResult):
                continue
            if node.scope == "company":
                kind = "company"
            elif not any(f.field.kind == "dimension" for f in node.filters):
                kind = "scope"  # the whole visible scope (breakdowns still sum to it)
            else:
                continue
            window = next(
                (
                    a.removeprefix("time window: ")
                    for a in res.compiled.assumptions
                    if a.startswith("time window: ")
                ),
                "all available history",
            )
            obs += [[m, window, kind] for m in node.metrics]
        if obs:
            self._observe_differencing(p, obs)

    def _observe_differencing(self, p: Plan, obs: list[list[str]]) -> None:
        if self.differencing is None or p.decision.unscoped:
            return
        hidden = hidden_counts(
            [(f.dimension, f.values) for f in p.decision.row_filters], self.policy.bound_members
        )
        p.differencing = {"observations": obs, "hidden": hidden}
        findings = self.differencing.observe(
            p.ctx.tenant_id,
            p.ctx.user_id,
            (Observation(m, w, k) for m, w, k in obs),
            hidden,
        )
        for f in findings:
            details = {
                "tenant_id": f.tenant_id,
                "user_id": f.user_id,
                "metric": f.metric,
                "window": f.window,
                "hidden": dict(f.hidden),
                "min_group_size": f.min_group_size,
                "request_id": p.request_id,
            }
            self.audit.append(
                AuditEvent(
                    tenant_id=f.tenant_id,
                    actor=f.user_id,
                    action="security.differencing",
                    outcome="alert",
                    request_id=p.request_id,
                    payload=details,
                )
            )
            if self.metrics is not None:
                self.metrics.inc("insightflow_security_findings_total", kind="differencing")
            if self.alerts is not None:
                self.alerts.emit(
                    "security.differencing",
                    "critical",
                    f.summary(),
                    details,
                    dedupe_key=f"diff:{f.tenant_id}:{f.user_id}:{f.metric}:{f.window}",
                )

    # -- SEC2-10 export ------------------------------------------------------------------

    def export(
        self,
        ctx: UserContext,
        request_id: str,
        *,
        fmt: ExportFormat = "csv",
        at: datetime | None = None,
    ) -> ExportResult:
        """Rows of one of ``ctx``'s recent answers, re-run under the policy in force now."""
        meta = self.answer_meta(ctx, request_id)
        if meta is None:
            raise RequestError("unknown request_id", code="IF-REQUEST-UNKNOWN")
        spec = meta.get("export")
        if spec is None:
            raise RequestError(
                "this answer has no exportable rows (documents, plans, refusals)",
                code="IF-REQUEST-EXPORT-UNSUPPORTED",
            )
        at = at or datetime.now(UTC)
        p = self.plan("export", ctx, spec["now"])
        export_id = uuid.uuid4().hex

        def audit(outcome: str, **extra: Any) -> None:
            self.audit.append(
                AuditEvent(
                    tenant_id=ctx.tenant_id,
                    actor=ctx.user_id,
                    action="export",
                    outcome=outcome,
                    request_id=request_id,
                    payload={"export_id": export_id, "format": fmt, **extra},
                )
            )
            if self.metrics is not None:
                self.metrics.inc("insightflow_exports_total", outcome=outcome)

        if not p.decision.can_export:
            audit("denied")
            raise AuthError("exporting this data is not permitted for you", code="IF-AUTH-EXPORT")
        cap = p.decision.max_export_rows or self.config.config.security.default_max_export_rows
        doc: IRDocument = spec["doc"]
        rt = self.config.config.runtime
        executor = Executor(
            self.connector_for(spec["source_id"]),
            self.admission,
            limits=Limits(max_rows=cap + 1, timeout_s=rt.max_query_seconds),
            max_queries_per_request=rt.max_queries_per_request,
            max_rows_scanned_estimate=rt.max_rows_scanned_estimate,
            min_group_size=self.config.config.privacy.min_group_size,
            catalog=self.catalog_for(ctx, spec["source_id"]),
        )
        opts = replace(self._opts(p, spec["source_id"], spec["now"]), max_rows=cap + 1)
        result = executor.run(doc, p.model, p.decision, opts)
        root_node = doc.nodes[doc.root]
        first = doc.nodes[root_node.base] if isinstance(root_node, Compare) else root_node
        c = compose(result, doc.root, p.model, ctx.locale, getattr(first, "filters", ()))
        rows = c.rows[:cap]
        truncated = len(c.rows) > cap or any(
            isinstance(r, TabularResult) and r.truncated for r in result.nodes.values()
        )
        watermark = {
            "insightflow_export": export_id,
            "exported_by": ctx.user_id,
            "tenant": ctx.tenant_id,
            "exported_at": at.isoformat(),
            "request_id": request_id,
            "rows": len(rows),
            "truncated": truncated,
            "row_cap": cap,
        }
        body, digest = render_export(fmt, c.columns, rows, watermark)
        audit(
            "exported",
            rows=len(rows),
            truncated=truncated,
            row_cap=cap,
            data_sha256=digest,
            ir_hash=ir_hash(doc),
            queries=[q.fingerprint for q in result.queries],
        )
        return ExportResult(
            export_id=export_id,
            media_type="text/csv; charset=utf-8" if fmt == "csv" else "application/json",
            filename=f"insightflow-{request_id[:8]}-{export_id[:8]}.{fmt}",
            body=body,
            rows=len(rows),
            truncated=truncated,
            data_sha256=digest,
        )

    def _from_cache(self, p: Plan, key: str, hit: dict[str, Any]) -> AskResponse | None:
        """Rebuild a cached response for this request; ``None`` if the entry is unusable."""
        try:
            hit["request_id"] = p.request_id
            hit["route"] = "cache"
            routed = replace(p.route, rule="R4", route="cache", deciding_signal="s_cache")
            saved, p.route = p.route, routed
            try:
                fresh = self._provenance(p, cache_key=key).model_dump()
            finally:
                p.route = saved
            prov = dict(hit["provenance"])  # keep the original lineage (queries, versions)
            for k in ("request_id", "routing", "timings_ms", "cache_key", "policy_fingerprint"):
                prov[k] = fresh[k]
            hit["provenance"] = prov
            hit["cost"] = Cost(paid_calls=0).model_dump()  # a cache hit runs no query
            # Assumptions that came from the earlier question's wording (persona defaults,
            # follow-up notes, ignored words) are replaced by this question's own.
            theirs = set(hit.pop("_question_assumptions", ()))
            mine = list(p.understanding.assumptions) if p.understanding else []
            rest = [a for a in hit.get("assumptions", ()) if a not in theirs]
            hit["assumptions"] = list(dict.fromkeys([*mine, *rest]))
            return AskResponse.model_validate(hit)
        except (KeyError, TypeError, ValueError):
            return None

    def _verify(
        self,
        p: Plan,
        doc: IRDocument,
        result: ExecutionResult,
        executor: Executor,
        opts: CompileOptions,
        source_id: str,
        now: datetime,
    ) -> list[CheckResult]:
        """M10: reconciliation, sanity, null share, coverage and freshness for each query."""
        checks: list[CheckResult] = []
        conn_cfg = next((c for c in self.config.config.connectors if c.id == source_id), None)
        marks = dict(conn_cfg.watermarks) if conn_cfg else {}
        watermark_values: dict[str, str] = {}
        if marks and any(m.freshness_sla for m in p.model.model.metrics):
            from insightflow.context.runtime import OperationScope

            v = self.connector_for(source_id).data_version(
                sorted(marks), OperationScope(Limits(timeout_s=10)), marks
            )
            watermark_values = dict(v.per_table)
        for nid, node in doc.nodes.items():
            res = result.nodes.get(nid)
            if not isinstance(node, MetricQuery) or not isinstance(res, TabularResult):
                continue

            def run(q: MetricQuery) -> TabularResult:
                return executor.verification_query(q, p.model, p.decision, opts, result)

            def cover(q: MetricQuery) -> int | None:
                try:
                    return executor.coverage_count(q, p.model, p.decision, opts, result)
                except Exception:  # a failed check is reported, never hidden
                    return None

            checks += vchecks.reconciliation(node, res, p.model, run)
            checks += vchecks.sanity(res, p.model)
            checks += vchecks.null_share(res)
            checks += vchecks.coverage(node, res, cover)
            checks += vchecks.freshness(node, p.model, watermark_values, now)
        return checks

    def _compose(
        self,
        p: Plan,
        doc: IRDocument,
        route: str,
        result: ExecutionResult,
        source_id: str,
        fallbacks: list[str],
        notice: tuple[str, ...],
        key: str | None,
        checks: list[CheckResult],
    ) -> AskResponse:
        locale = p.ctx.locale
        root_node = doc.nodes[doc.root]
        first_query = doc.nodes[root_node.base] if root_node.node == "Compare" else root_node
        filters = getattr(first_query, "filters", ())
        c = compose(result, doc.root, p.model, locale, filters)
        failed = [k for k in checks if k.status == "fail"]
        warned = [k for k in checks if k.status == "warn"]
        coverage = next((k for k in checks if k.name == "coverage"), None)
        all_null = all(v is None for row in c.rows for v in row)  # SUM over no rows is NULL
        if coverage is not None and (all_null or coverage.status == "warn"):
            root_res = result.nodes[doc.root]
            win = window_label(root_res.base if isinstance(root_res, CompareResult) else root_res)
            c.short = (
                f"No data is loaded for {win}; an empty result here does not confirm "
                "that nothing happened."
                if coverage.status == "warn"
                else f"There was no matching activity in {win} (source data exists)."
            )
            c.full = c.short if all_null else c.full
            c.kpis = [] if all_null else c.kpis
        certified = result.certified
        limitations = list(notice) + [w for w in result.warnings if not w.startswith("uncertified")]
        if not certified:
            limitations.insert(0, _NO_CERT)
        limitations.extend(c.notes)
        for k in failed:
            limitations.append(
                f"check failed ({k.name}{f', {k.metric_id}' if k.metric_id else ''}): {k.detail}"
            )
        for k in warned:
            limitations.append(f"{k.name}: {k.detail}")
        u = p.understanding
        assumptions = list(u.assumptions if u else []) + result.assumptions
        stale = any(k.name == "freshness" and k.status == "fail" for k in checks)
        unreconciled = any(k.name == "reconciliation" and k.status == "fail" for k in checks)
        status = (
            "partial"
            if any(q.truncated for q in result.queries) or stale or unreconciled
            else "answered"
        )
        metric_versions = {}
        for q in doc.nodes.values():
            for mid in getattr(q, "metrics", ()):
                m = p.model.model.metric(mid)
                if m:
                    metric_versions[mid] = m.version

        # Evidence, persona style, language, charts, then verify every number (M10-M12).
        bundle = evidence.build(result, doc, p.model)
        bundle.checks = list(checks)
        if len(c.rows) > MAX_TABLE_ROWS:  # "Showing the first 20 of N rows"
            bundle.add("table", "__shown", MAX_TABLE_ROWS, "count", "literal")
        question = p.question.original if p.question else ""
        language = detect_language(question, p.question.script if p.question else "latin")
        windows = {
            nid: window_label(r) for nid, r in result.nodes.items() if isinstance(r, TabularResult)
        }
        ir_summary = describe_ir(doc, p.model, windows) if p.persona == "analyst" else ""
        styled = persona_style(
            c,
            p.persona,
            p.model,
            question=question,
            metric_ids=list(metric_versions),
            ir_summary=ir_summary,
            jargon=dict(self.config.config.personas.jargon.items()),
        )
        short, full = localize(styled.short, language), localize(styled.full, language)
        used = {d for n in doc.nodes.values() for d in getattr(n, "dimensions", ())} | {
            f.field.id
            for n in doc.nodes.values()
            for f in getattr(n, "filters", ())
            if f.field.kind == "dimension"
        }
        known = self.values.known_members(p.ctx.tenant_id, used)
        short_check = check_claims(short, bundle, known_entities=known)
        full_check = check_claims(full, bundle, known_entities=known)
        visualizations = (
            []
            if all_null
            else self._charts(p, doc, result, certified, checks, filters, bundle, known)
        )
        p.emit("kpis", {"kpis": c.kpis})
        p.emit("chart", {"visualizations": [v["shape"] for v in visualizations]})
        for sentence in split_sentences(short_check.text):
            p.emit("narrative_delta", {"text": sentence})
        removed = short_check.removed_sentences + full_check.removed_sentences
        if removed:
            limitations.append(
                f"{len(removed)} sentence(s) removed because a number could not be "
                "traced to the results"
            )
        p.emit("claims_verified", {"claims": len(short_check.claims), "removed": len(removed)})
        features = self._features(p, route, certified, result, checks, short_check)
        conf = self._confidence(p, route, certified, result, bool(u and u.assumptions), checks)
        self._remember(
            p,
            {
                "evidence": bundle,
                "claims_short": short_check,
                "claims_full": full_check,
                "features": features,
                "checks": checks,
                "language": language,
            },
            how_describe(doc, p.model, windows, show_expressions=self._sql_visible(p)),
        )
        sql = (
            tuple(
                SQLText(dialect=q.dialect, text=q.sql, params_redacted=q.param_names)
                for q in result.queries
            )
            if self._sql_visible(p)
            else ()
        )
        rows = c.rows[:MAX_DATA_ROWS]
        actions = [Action(type="feedback", label="Was this helpful?")]
        root = doc.nodes[doc.root]
        used_dims = set(getattr(root, "dimensions", ()))
        for d in p.model.model.dimensions:
            if (
                d.id in p.decision.dimensions
                and d.id not in used_dims
                and len(actions) < 4
                and not d.pii
            ):
                actions.append(Action(type="drill", label=f"by {d.label or d.id}", dimension=d.id))
        if p.decision.can_export:
            actions.append(Action(type="export", label="Export data"))
        follow = []
        lead = next(iter(metric_versions), None)
        if lead and not used_dims:
            label = p.model.model.metric(lead).label  # type: ignore[union-attr]
            follow += [f"{label} by {a.label.removeprefix('by ')}" for a in actions[1:3]]
        kpis = tuple(KPI(**k) for k in c.kpis)
        if any(q.truncated for q in result.queries):
            limitations.append("partial: results were truncated by row or byte limits")
        return AskResponse(
            request_id=p.request_id,
            status=status,
            route=route,
            level=(p.route.signals.level if u else None),
            certified=certified,
            confidence=conf,
            answer=short_check.text,
            narrative=Narrative(short=short_check.text[:280], full=full_check.text),
            kpis=kpis,
            data=DataBlock(
                columns=c.columns,
                rows=rows,
                row_count=len(c.rows),
                truncated=len(c.rows) > MAX_DATA_ROWS or status == "partial",
            ),
            visualizations=tuple(visualizations),
            provenance=self._provenance(
                p,
                query_ids=tuple(q.fingerprint for q in result.queries),
                ir_hash=ir_hash(doc),
                ir_version=doc.ir_version,
                metric_versions=metric_versions,
                source_ids=(source_id,),
                cache_key=key,
                fallbacks=fallbacks,
            ),
            assumptions=tuple(dict.fromkeys(assumptions)),
            limitations=tuple(dict.fromkeys(limitations)),
            follow_up_questions=tuple(follow),
            sql=sql,
            actions=tuple(actions),
            cost=Cost(
                queries=len(result.queries) + result.verification_queries,
                rows_scanned_estimate=result.rows_scanned_estimate,
                model_tier_used=0,
                tokens_local=0,
                paid_calls=0,
            ),
        )

    def _charts(
        self,
        p: Plan,
        doc: IRDocument,
        result: ExecutionResult,
        certified: bool,
        checks: list[CheckResult],
        filters: Any,
        bundle: Any,
        known: set[str],
    ) -> list[dict[str, Any]]:
        root = result.nodes[doc.root]
        q = doc.nodes[doc.root]
        first = doc.nodes[q.base] if q.node == "Compare" else q
        tspec = getattr(first, "time", None)
        rng = tspec.range if tspec is not None else None
        partial = bool(rng is not None and getattr(rng, "offset", None) == 0)
        fresh = next((k.status for k in checks if k.name == "freshness"), "unknown")
        ctx = ChartContext(
            model=p.model,
            locale=p.ctx.locale,
            certified=certified,
            freshness=fresh,
            filters_text=describe_filters(filters, p.model),
            highlight={str(v.value) for f in filters if f.op in ("eq", "in") for v in f.values},
            title_window=window_label(root.base if isinstance(root, CompareResult) else root),
            partial_last_period=partial,
        )
        out = []
        for vis in build_charts(root, ctx):
            alt = alt_text(vis, root, p.model, p.ctx.locale)
            checked = check_claims(alt, bundle, known_entities=known)
            vis["alt_text"] = checked.text  # CHF-07: alt text uses verified numbers only
            out.append(vis)
        if self.plugins is not None and self.plugins.charts:  # EX-03
            lead: list[dict[str, Any]] = []
            trail: list[dict[str, Any]] = []
            for spec, vis, alt in build_plugin_charts(self.plugins.charts, root, ctx):
                checked = check_claims(alt, bundle, known_entities=known)
                if (
                    not checked.text.strip()
                    or checked.text == CLAIM_FALLBACK
                    or checked.removed_sentences
                ):
                    log.warning(  # an untraceable number in alt text: the chart is not shipped
                        "chart.plugin_rejected",
                        extra={"event": "chart.plugin_rejected", "chart": spec.name},
                    )
                    continue
                vis["alt_text"] = checked.text
                vis["spec"]["description"] = checked.text
                (lead if spec.prefer else trail).append(vis)
            out = lead + out + trail
        return out

    def _features(
        self,
        p: Plan,
        route: str,
        certified: bool,
        result: ExecutionResult,
        checks: list[CheckResult],
        claims: Any,
    ) -> dict[str, Any]:
        """IF-SYS-111-V01: the confidence feature vector, kept with the evidence."""
        u = p.understanding
        return {
            "route": route,
            "metric_confidence": u.metric_confidence if u else 0.0,
            "value_quality": u.value_quality if u else 1.0,
            "vql_score": p.vql.score if p.vql else 0.0,
            "defaults_used": bool(u and u.assumptions),
            "certified": certified,
            "truncated": any(q.truncated for q in result.queries),
            "unreviewed_join": any("unreviewed join" in w for w in result.warnings),
            "checks_failed": sum(1 for k in checks if k.status == "fail"),
            "checks_warned": sum(1 for k in checks if k.status == "warn"),
            "claims_removed": len(claims.removed_sentences),
            "level": p.route.signals.level,
            "persona": p.persona,
        }

    def _remember(
        self, p: Plan, item: dict[str, Any] | None, how: dict[str, Any] | None = None
    ) -> None:
        """Keep the last 256 answers' evidence (``evidence()``) and, separately, who asked and
        the plain-words "how calculated" (UI-01). ``item`` is None for cache hits."""
        if item is not None:
            self._evidence[p.request_id] = item
            while len(self._evidence) > 256:
                self._evidence.popitem(last=False)
        doc = p.route.document
        self._answers[p.request_id] = {
            "owner": (p.ctx.tenant_id, p.ctx.user_id),
            "how": how,
            # Provenance kept for feedback (IF-SYS-118-V01): what was asked and how it was read.
            "question": p.question.original if p.question else "",
            "route": p.route.route,
            "level": p.route.signals.level,
            "ir_shape": ir_shape(doc),
            "metric_ids": ir_metric_ids(doc),
            "ir_hash": ir_hash(doc) if doc is not None else None,
            # The plan as data (U-03): re-validated and re-hashed by verification suites.
            "ir_document": doc.model_dump(mode="json") if doc is not None else None,
            "principal": {
                "tenant_id": p.ctx.tenant_id,
                "user_id": p.ctx.user_id,
                "roles": list(p.ctx.roles),
                "org_unit_ids": list(p.ctx.org_unit_ids),
                "persona": p.ctx.persona,
                "locale": p.ctx.locale,
                "timezone": p.ctx.timezone,
            },
        }
        while len(self._answers) > 256:
            self._answers.popitem(last=False)

    def evidence_for(self, request_id: str) -> dict[str, Any] | None:
        return self._evidence.get(request_id)

    def answer_meta(self, ctx: UserContext, request_id: str) -> dict[str, Any] | None:
        """Provenance of one of ``ctx``'s recent answers (None for unknown or foreign ids)."""
        return self._answers.get(request_id) if self.owns_answer(ctx, request_id) else None

    def owns_answer(self, ctx: UserContext, request_id: str) -> bool:
        meta = self._answers.get(request_id)
        return meta is not None and meta["owner"] == (ctx.tenant_id, ctx.user_id)

    def how_calculated(self, ctx: UserContext, request_id: str) -> dict[str, Any] | None:
        """UI-01 drawer for a recent answer of the *same* principal; ``None`` otherwise
        (an unknown and a foreign request id are indistinguishable)."""
        if not self.owns_answer(ctx, request_id):
            return None
        how = self._answers[request_id]["how"]
        return {"request_id": request_id, **how} if how is not None else None

    def _confidence(
        self,
        p: Plan,
        route: str,
        certified: bool,
        result: ExecutionResult,
        used_defaults: bool,
        checks: list[CheckResult] | None = None,
    ) -> Confidence:
        """Heuristic score, then isotonic calibration when one is fitted (IF-SYS-111, XI.3).

        Uncalibrated, the band is capped at ``medium``. Calibrated, the band follows the
        measured precision: high >= 0.97, medium 0.85-0.97, low < 0.85.
        """
        u = p.understanding
        reasons = []
        score = 0.9 if route == "verified_query" else 0.85
        if route == "verified_query" and p.vql:
            score *= p.vql.score
        if u is not None:
            score *= (
                max(u.metric_confidence, 0.5 if route == "verified_query" else 0) * u.value_quality
            )
            if u.value_quality < 1:
                reasons.append("a filter value was matched approximately")
        if used_defaults:
            score *= 0.95
            reasons.append("defaults or interpretations were applied (see assumptions)")
        if not certified:
            score *= 0.9
            reasons.append("uses uncertified metric definitions")
        if any(q.truncated for q in result.queries):
            score *= 0.8
            reasons.append("results were truncated")
        if any("unreviewed join" in w for w in result.warnings):
            score *= 0.9
            reasons.append("uses an unreviewed join")
        for k in checks or ():
            if k.status == "fail":
                score *= 0.5 if k.name == "reconciliation" else 0.7
                reasons.append(f"{k.name} check failed")
        score = round(min(score, 0.96), 3)
        calibrated = self.calibration.apply(route, score) if self.calibration else None
        if calibrated is None:
            reasons.insert(0, "uncalibrated: no confidence calibration has been fitted yet")
            band = "medium" if score >= 0.6 else "low"
            return Confidence(score=score, band=band, reasons=tuple(reasons), calibrated=False)
        prob = round(calibrated, 3)
        band = "high" if prob >= 0.97 else "medium" if prob >= 0.85 else "low"
        cal = self.calibration
        assert cal is not None
        src = f", {cal.source}" if cal.source else ""
        reasons.insert(0, f"calibrated ({cal.version}{src}) from raw score {score}")
        return Confidence(score=prob, band=band, reasons=tuple(reasons), calibrated=True)

    def _definition(self, p: Plan, metric_id: str) -> AskResponse:
        m = p.model.model.metric(metric_id)
        assert m is not None
        how = {
            "sum": "the sum of",
            "count": "the count of",
            "count_distinct": "the number of distinct",
            "avg": "the average of",
            "min": "the minimum of",
            "max": "the maximum of",
            "median": "the median (interpolated) of",
            "percentile": f"the {round((m.percentile or 0) * 100, 1):g}th percentile "
            "(interpolated) of",
        }
        value = (
            f"{m.duration.end} minus {m.duration.start} in {m.duration.unit}"
            if m.duration is not None
            else (m.expression or m.distinct_key or "rows")
        )
        if m.type == "ratio":
            body = f"{m.numerator} divided by {m.denominator}, computed at the requested grain"
        elif m.type == "derived":
            body = f"the formula {m.expression}"
        else:
            body = f"{how[m.type]} {value}"
            if m.type in ("median", "percentile"):
                body += "; it is not additive, so parts never sum to a total"
        filt = f", counting only rows where {' and '.join(m.filters)}" if m.filters else ""
        unit = f"; unit {m.currency or m.unit}" if m.unit else ""
        owner = f"; owner {m.owner}" if m.owner else ""
        approved = (m.id, m.version) in self.approved_for(p.ctx.tenant_id)
        text = f"{m.label} (v{m.version}) is {body}{filt}{unit}{owner}."
        if m.description:
            text += f" {m.description}"
        lim = () if approved else (_NO_CERT,)
        return AskResponse(
            request_id=p.request_id,
            status="answered",
            route="semantic",
            level="L1",
            certified=approved,
            answer=text[:2000],
            narrative=Narrative(short=text[:280], full=text),
            provenance=self._provenance(p, metric_versions={m.id: m.version}),
            limitations=lim,
            actions=(Action(type="feedback", label="Was this helpful?"),),
        )

    def _freshness(self, p: Plan, source_id: str) -> AskResponse:
        from insightflow.context.runtime import OperationScope

        cfg = next((c for c in self.config.config.connectors if c.id == source_id), None)
        marks = dict(cfg.watermarks) if cfg else {}
        if not marks:
            text = (
                "Freshness is unknown: no watermark column is configured for this source. "
                "Ask an administrator to set connectors[].watermarks."
            )
        else:
            v = self.connector_for(source_id).data_version(
                sorted(marks), OperationScope(Limits(timeout_s=10)), marks
            )
            text = (
                "Latest data: "
                + "; ".join(f"{t} up to {v.per_table.get(t)}" for t in sorted(marks))
                + "."
            )
        return AskResponse(
            request_id=p.request_id,
            status="answered",
            route="semantic",
            level="L1",
            certified=False,
            answer=text,
            narrative=Narrative(short=text[:280], full=text),
            provenance=self._provenance(p, source_ids=(source_id,)),
            limitations=(_NO_CERT,),
            actions=(Action(type="feedback", label="Was this helpful?"),),
        )


#: ACC-M17: at most this many readings of an ambiguous term are run before clarifying.
MAX_GUESS_READINGS = 3


def _materially_same(
    readings: list[dict[tuple[Any, ...], float | None]], tolerance_pct: float
) -> bool:
    """Same members, every value within ``tolerance_pct`` (relative), same ranking."""
    first = readings[0]
    if not first:
        return False
    for other in readings[1:]:
        if set(other) != set(first):
            return False  # different members
        for k, a in first.items():
            b = other[k]
            if (a is None) != (b is None):
                return False
            if a is not None and b is not None:
                scale = max(abs(a), abs(b))
                if scale and abs(a - b) / scale > tolerance_pct / 100:
                    return False
        if len(first) > 1 and _ranking(first) != _ranking(other):
            return False  # a different ranking is a materially different answer
    return True


def _ranking(m: dict[tuple[Any, ...], float | None]) -> list[tuple[Any, ...]]:
    return sorted(m, key=lambda key: (-(m[key] or 0.0), str(key)))


def _model_key(model: ResolvedModel) -> str:
    """The semantic-model version a conversation turn was answered under (IF-SYS-031)."""
    h = model.model.semantic_model
    return f"{h.id}:{h.version}"


def _ms(t0: float) -> float:
    return round((time.monotonic() - t0) * 1000, 3)
