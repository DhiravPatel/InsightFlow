"""``ask()`` / ``explain()`` pipeline (U-01, IX.3, IF-SYS-099, IF-SYS-112, ADR-006).

guard -> policy decision + persona -> normalize -> Tier 0 understanding -> verified-query
match -> route (R1-R13) -> [compile under row scope -> cache lookup -> execute] -> compose ->
response contract v2 + audit event. Engines that do not exist yet answer ``unsupported``.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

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
from insightflow.compile.compiler import CompileOptions, compile_metric_query
from insightflow.config.loader import LoadedConfig
from insightflow.context.personas import resolve_persona
from insightflow.context.runtime import Limits
from insightflow.context.user_context import UserContext
from insightflow.errors import AuthError, CompileError, ExecutionError
from insightflow.execute.coordinator import Admission, ExecutionResult, Executor
from insightflow.ir.document import IRDocument, ir_hash
from insightflow.ir.nodes import MetricQuery
from insightflow.narrative.templates import compose
from insightflow.normalize.dates import TimeContext
from insightflow.normalize.normalizer import Lexicon, NormalizedQuestion, Normalizer
from insightflow.obs.logging import get_logger
from insightflow.policy.engine import (
    GENERIC_DENIAL,
    PolicyDecision,
    PolicyDeniedError,
    PolicyEngine,
)
from insightflow.router.router import RouteDecision, compute_signals, decide
from insightflow.semantic.lint import ResolvedModel
from insightflow.understand.guard import screen
from insightflow.understand.parser import Tier0Parser, Understanding
from insightflow.valueindex.index import ValueIndex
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
        self._normalizers: dict[tuple[str, str, int], Normalizer] = {}

    # -- planning ---------------------------------------------------------------------

    def _normalizer(self, tenant: str, model: ResolvedModel) -> Normalizer:
        key = (tenant, model.model.semantic_model.id, model.model.semantic_model.version)
        n = self._normalizers.get(key)
        if n is None:
            vocab = list(model.vocabulary) + list(model.clarification_rules)
            n = Normalizer(self.lexicon, vocab)
            self._normalizers[key] = n
        return n

    def plan(self, question: str, ctx: UserContext, now: datetime) -> Plan:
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
        )
        nq = self._normalizer(ctx.tenant_id, model).normalize(question, tctx)
        timings["normalize_ms"] = _ms(t0)
        allowed_keys = (
            {f.dimension: frozenset(f.values) for f in decision.row_filters}
            if not decision.unscoped
            else None
        )
        parser = Tier0Parser(model)
        normalizer = self._normalizer(ctx.tenant_id, model)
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
        self, question: str, ctx: UserContext, *, source_id: str, now: datetime | None = None
    ) -> AskResponse:
        now = now or datetime.now(UTC)
        p = self.plan(question, ctx, now)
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
                },
            )
        )
        return resp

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
            model=ModelInfo(tier=0, provider="none", remote=False),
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
        if r.status in ("abstained", "unsupported"):
            return self._simple(
                p,
                r.status,
                r.route if r.route != "deny" else "abstain",
                r.message,
                limitations=notice,
            )
        if r.status == "needs_clarification" and r.clarification is not None:
            c = r.clarification
            block = ClarificationBlock(
                slot=c.slot,
                reason=c.reason,
                options=tuple({"label": lab, "value": v} for lab, v in c.options),
            )
            text = "Did you mean: " + "; ".join(lab for lab, _ in c.options) + "?"
            return self._simple(p, "needs_clarification", "clarify", text, clarification=block)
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
            except ExecutionError as exc:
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
            }
        )

    def _sql_visible(self, p: Plan) -> bool:
        return p.decision.can_view_sql and p.ctx.can_view_sql  # SEC2-09: grant and context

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
        key = self._cache_key(p, doc, opts, source_id)
        if key is not None and self.cache is not None:
            hit = self.cache.get(key, p.ctx.tenant_id)
            if hit is not None:
                p.route = replace(p.route, rule="R4", route="cache", deciding_signal="s_cache")
                hit["request_id"] = p.request_id
                hit["route"] = "cache"
                fresh = self._provenance(p, cache_key=key).model_dump()
                prov = dict(hit["provenance"])  # keep the original lineage (queries, versions)
                for k in ("request_id", "routing", "timings_ms", "cache_key", "policy_fingerprint"):
                    prov[k] = fresh[k]
                hit["provenance"] = prov
                hit["cost"] = Cost(paid_calls=0).model_dump()  # a cache hit runs no query
                return AskResponse.model_validate(hit)
        catalog = self.catalog_for(p.ctx, source_id)
        rt = self.config.config.runtime
        executor = Executor(
            self.connector_for(source_id),
            self.admission,
            limits=Limits(max_rows=rt.max_result_rows, timeout_s=rt.max_query_seconds),
            max_queries_per_request=rt.max_queries_per_request,
            max_rows_scanned_estimate=rt.max_rows_scanned_estimate,
            min_group_size=self.config.config.privacy.min_group_size,
            catalog=catalog,
        )
        result = executor.run(doc, p.model, p.decision, opts)
        p.timings["execute_ms"] = _ms(t0)
        resp = self._compose(p, doc, route, result, source_id, fallbacks, notice, key)
        p.timings["compose_ms"] = _ms(t0)
        if key is not None and self.cache is not None and resp.status == "answered":
            self.cache.put(key, p.ctx.tenant_id, resp.model_dump())
        return resp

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
    ) -> AskResponse:
        locale = p.ctx.locale
        root_node = doc.nodes[doc.root]
        first_query = doc.nodes[root_node.base] if root_node.node == "Compare" else root_node
        c = compose(result, doc.root, p.model, locale, getattr(first_query, "filters", ()))
        certified = result.certified
        limitations = list(notice) + [w for w in result.warnings if not w.startswith("uncertified")]
        if not certified:
            limitations.insert(0, _NO_CERT)
        limitations.extend(c.notes)
        u = p.understanding
        assumptions = list(u.assumptions if u else []) + result.assumptions
        status = "partial" if any(q.truncated for q in result.queries) else "answered"
        conf = self._confidence(p, route, certified, result, bool(u and u.assumptions))
        metric_versions = {}
        for q in doc.nodes.values():
            for mid in getattr(q, "metrics", ()):
                m = p.model.model.metric(mid)
                if m:
                    metric_versions[mid] = m.version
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
        follow = []
        lead = next(iter(metric_versions), None)
        if lead and not used_dims:
            label = p.model.model.metric(lead).label  # type: ignore[union-attr]
            follow += [f"{label} by {a.label.removeprefix('by ')}" for a in actions[1:3]]
        kpis = tuple(KPI(**k) for k in c.kpis)
        if status == "partial":
            limitations.append("partial: results were truncated by row or byte limits")
        return AskResponse(
            request_id=p.request_id,
            status=status,
            route=route,
            level=(p.route.signals.level if u else None),
            certified=certified,
            confidence=conf,
            answer=c.short,
            narrative=Narrative(short=c.short, full=c.full),
            kpis=kpis,
            data=DataBlock(
                columns=c.columns,
                rows=rows,
                row_count=len(c.rows),
                truncated=len(c.rows) > MAX_DATA_ROWS or status == "partial",
            ),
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
                queries=len(result.queries),
                rows_scanned_estimate=result.rows_scanned_estimate,
                model_tier_used=0,
                tokens_local=0,
                paid_calls=0,
            ),
        )

    def _confidence(
        self, p: Plan, route: str, certified: bool, result: ExecutionResult, used_defaults: bool
    ) -> Confidence:
        """Uncalibrated heuristic until isotonic calibration exists (IF-SYS-111, M13).

        Without calibration the band is capped at ``medium`` (XI.3: show the answer with
        "how this was calculated" expanded), never ``high``.
        """
        u = p.understanding
        reasons = ["uncalibrated: confidence calibration arrives with the evaluation harness"]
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
        score = round(min(score, 0.96), 3)
        band = "medium" if score >= 0.6 else "low"
        return Confidence(score=score, band=band, reasons=tuple(reasons), calibrated=False)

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
        }
        if m.type == "ratio":
            body = f"{m.numerator} divided by {m.denominator}, computed at the requested grain"
        elif m.type == "derived":
            body = f"the formula {m.expression}"
        else:
            body = f"{how[m.type]} {m.expression or m.distinct_key or 'rows'}"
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


def _ms(t0: float) -> float:
    return round((time.monotonic() - t0) * 1000, 3)
