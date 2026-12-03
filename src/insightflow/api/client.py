"""``InsightFlow`` client: runtime lifecycle and the Phase 1 developer surface (IF-SYS-003,
IF-SYS-007).

Lifecycle: ``CREATED -> OPEN -> CLOSED`` (``open`` and ``close`` are idempotent; a closed
client cannot be reopened). The metadata store opens (and migrates) on ``open``; connectors
open lazily and are closed on ``close`` or ``reload``.

Phase 1 surface: source privilege checks, discovery, semantic model loading and lint,
IR compilation, golden metric tests and certification. There is intentionally **no** API
that executes a query for an end user yet: execution arrives with the execution coordinator
(M6) and the policy engine (M7), so nothing here can return customer data to a principal
without row/column policy (deny by default).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Literal

import yaml

from insightflow.api import dashboards as dash
from insightflow.api.ask import AskService
from insightflow.api.conversation import Conversations, PersistentConversationStore
from insightflow.api.export import ExportResult
from insightflow.api.peers import PeerBenchmark
from insightflow.api.peers import benchmark as _peer_benchmark
from insightflow.api.refresh import IdleThrottle, RefreshResult
from insightflow.api.response import AskResponse
from insightflow.audit.log import AuditEvent, AuditLog
from insightflow.cache.answer_cache import AnswerCache
from insightflow.catalog.connectors import create_connector, dsn_reference
from insightflow.catalog.connectors.base import (
    CatalogSnapshot,
    CompiledQuery,
    Connector,
    DataVersion,
    IntrospectScope,
    PrivilegeReport,
)
from insightflow.catalog.discovery import discover
from insightflow.catalog.store import ApprovalRecord, MetadataStore
from insightflow.compile.compiler import CompileOptions, compile_dimension_values, compile_document
from insightflow.confidence.calibration import Calibration
from insightflow.confidence.calibration import builtin as builtin_calibration
from insightflow.config.loader import LoadedConfig, load_config, load_mapping
from insightflow.config.schema import ConnectorConfig
from insightflow.context.personas import PersonaResolution, resolve_persona
from insightflow.context.runtime import Limits, OperationScope
from insightflow.context.user_context import UserContext, require_context
from insightflow.errors import (
    AuthError,
    ConnectorError,
    RequestError,
    RuntimeStateError,
    SemanticModelError,
)
from insightflow.execute.coordinator import Admission
from insightflow.ir.document import IRDocument, parse_document
from insightflow.normalize.normalizer import load_lexicon
from insightflow.obs.alerts import AlertSink
from insightflow.obs.logging import get_logger, operation
from insightflow.obs.metrics import Registry
from insightflow.plugins import PluginRegistry
from insightflow.policy.differencing import DifferencingMonitor
from insightflow.policy.engine import PolicyDecision, PolicyEngine
from insightflow.rag.service import DocumentService, SyncReport
from insightflow.rag.store import DocumentStore
from insightflow.semantic.lint import ResolvedModel
from insightflow.semantic.loader import load_model_text, parse_model
from insightflow.semantic.model import Metric, versioned_definition
from insightflow.valueindex.index import ValueIndex, ValueIndexError
from insightflow.verify.metric_tests import (
    GoldenOutcome,
    certify,
    record_outcomes,
    run_golden_tests,
)
from insightflow.vql.library import VerifiedQueryLibrary

log = get_logger("insightflow.api")


class State(Enum):
    CREATED = "created"
    OPEN = "open"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    source_id: str
    version: int
    created: bool
    snapshot: CatalogSnapshot
    #: Schema-change impact when this discovery replaced an earlier snapshot (ACC-M20).
    impact: dict[str, Any] | None = None


class InsightFlow:
    def __init__(self, loaded: LoadedConfig) -> None:
        self._loaded = loaded
        self._lock = threading.RLock()
        self._state = State.CREATED
        self._store: MetadataStore | None = None
        self._connectors: dict[str, Connector] = {}
        self._models: dict[str, ResolvedModel] = {}
        self._service: AskService | None = None
        self._docs: DocumentService | None = None
        self._cache: AnswerCache | None = None
        self._audit: AuditLog | None = None
        #: tenant -> metric id -> the versioned definition recorded for it (ADR-051).
        self._definitions: dict[str, dict[str, dict[str, Any]]] = {}
        self._values: ValueIndex | None = None
        self._vql: VerifiedQueryLibrary | None = None
        self._policy: PolicyEngine | None = None
        self._admission: Admission | None = None
        #: ZC-OPS-03: process-local metrics; survive reload(). Rendered by the sidecar.
        self.metrics = Registry()
        from insightflow import __version__

        self.metrics.gauge("insightflow_build_info", lambda: [((("version", __version__),), 1.0)])
        self.metrics.gauge(
            "insightflow_answer_cache_bytes",
            lambda: [((), float(self._cache.size_bytes()))] if self._cache is not None else [],
        )
        #: ZC-OPS-04 alert sink and SEC2-06 monitor; rebuilt from config on open/reload.
        self.alerts: AlertSink | None = None
        #: IF-SYS-008 plugin registry (EX-01..03). Programmatic registrations survive reload();
        #: ``plugins.modules`` are imported once, at the first open().
        cfg0 = loaded.config
        self.plugins = PluginRegistry(
            profile=cfg0.profile, allow_side_effects=frozenset(cfg0.plugins.allow_side_effects)
        )
        self.plugins.on_change = self._plugins_changed
        self.differencing: DifferencingMonitor | None = None
        self.metrics.gauge(
            "insightflow_answer_cache_errors_total",
            lambda: [((), float(self._cache.errors))] if self._cache is not None else [],
        )

    # -- construction / lifecycle -----------------------------------------------------

    @classmethod
    def from_config(cls, path: str | Path) -> InsightFlow:
        return cls(load_config(path))

    @classmethod
    def from_mapping(cls, document: dict[str, Any], *, base_dir: Path | None = None) -> InsightFlow:
        loaded = load_mapping(document, (base_dir / "insightflow.yaml") if base_dir else None)
        return cls(loaded)

    @property
    def state(self) -> State:
        return self._state

    @property
    def config(self) -> LoadedConfig:
        return self._loaded

    def open(self) -> InsightFlow:
        with self._lock:
            if self._state is State.OPEN:
                return self
            if self._state is State.CLOSED:
                raise RuntimeStateError(
                    "a closed client cannot be reopened; create a new one", code="IF-RUNTIME-CLOSED"
                )
            path = self._loaded.resolve_path(self._loaded.config.metadata.path)
            self._store = MetadataStore(path).open()
            try:
                self._build_services()
            except Exception:
                self._store.close()
                self._store = None
                raise
            self._state = State.OPEN
            if self._loaded.banner:
                log.warning(self._loaded.banner)
            log.info(
                "client.open",
                extra={"event": "client.open", "profile": self._loaded.config.profile},
            )
            return self

    def _plugins_changed(self) -> None:
        """Keep the open document service in step with loaders registered after open()."""
        if self._docs is not None:
            self._docs.loaders.clear()
            for ld in self.plugins.loaders:
                self._docs.add_loader(ld)

    def _build_services(self) -> None:
        cfg = self._loaded.config
        assert self._store is not None
        todo = [m for m in cfg.plugins.modules if m not in self.plugins.modules]
        if todo:
            self.plugins.load_modules(todo)
        self._policy = (
            PolicyEngine.from_file(self._loaded.resolve_path(cfg.policy.path))
            if cfg.policy.path
            else PolicyEngine.deny_all()
        )
        self._audit = AuditLog(self._store)
        self._values = ValueIndex(
            self._store,
            fuzzy_threshold=cfg.valueindex.fuzzy_threshold,
            on_alias_change=self._audit_alias,
        )
        self._vql = VerifiedQueryLibrary(
            self._store, direct_threshold=cfg.vql.direct_threshold, four_eyes=cfg.vql.four_eyes
        )
        a = cfg.observability.alerts
        if self.alerts is not None:
            self.alerts.close()
        self.alerts = AlertSink(
            webhook_url=a.webhook_url,
            secret_env=a.secret_env,
            min_severity=a.min_severity,
            dedupe_seconds=a.dedupe_seconds,
            timeout_s=a.timeout_s,
            metrics=self.metrics,
        )
        self.differencing = (
            DifferencingMonitor(
                min_group_size=cfg.privacy.min_group_size,
                window_s=cfg.security.differencing_window_s,
            )
            if cfg.security.differencing == "alert"
            else None
        )
        self._cache = None
        if cfg.cache.engine == "duckdb" and cfg.cache.max_mb > 0:
            self._cache = AnswerCache(
                self._loaded.resolve_path(cfg.cache.path), max_mb=cfg.cache.max_mb
            )
            if self._cache.recovered_from is not None:
                self.alerts.emit(
                    "cache.recovered",
                    "warning",
                    "the answer cache was unreadable; it was set aside and recreated",
                    {"set_aside": self._cache.recovered_from.name},
                )
        lexicon = load_lexicon(
            [self._loaded.resolve_path(p) for p in cfg.normalizer.pack_dictionaries],
            [self._loaded.resolve_path(p) for p in cfg.normalizer.tenant_dictionaries],
        )
        admission = Admission(
            cfg.runtime.max_concurrent_queries,
            cfg.runtime.per_principal_queries_per_minute,
            cfg.runtime.admission_wait_s,
        )
        self._admission = admission
        store = self._store
        self._docs = None
        if cfg.retrieval.enabled:
            index = self._loaded.resolve_path(cfg.retrieval.index_path) / "documents.db"
            self._docs = DocumentService(DocumentStore(index), self.plugins.loaders)
        registry = None
        if any(t.enabled for t in cfg.models.tiers.values()):
            from insightflow.config import sizing
            from insightflow.models.registry import build_registry

            allowed = sizing.measure(bench_rows=100_000, bench_seconds=0.1).allowed_tiers
            registry = build_registry(cfg.models, self._loaded.resolve_path, allowed)
            for tier, why in registry.refused.items():
                log.warning("models.tier_refused", extra={"event": "models.tier_refused",
                                                          "tier": tier, "reason": why})  # fmt: skip
        self._service = AskService(
            config=self._loaded,
            policy=self._policy,
            audit=self._audit,
            cache=self._cache,
            values=self._values,
            vql=self._vql,
            lexicon=lexicon,
            admission=admission,
            model_for=self._model,
            connector_for=self.connector,
            catalog_for=lambda ctx, sid: self.catalog(ctx, sid),
            approved_for=store.approved_metric_versions,
            documents=self._docs,
            models=registry,
            metrics=self.metrics,
            alerts=self.alerts,
            differencing=self.differencing,
            plugins=self.plugins,
            conversations=self._conversation_store(store),
        )
        latest = store.latest_calibration("*")
        if latest is not None:  # IF-SYS-111-V02: the newest installed calibration is active
            self._service.calibration = Calibration.from_json(latest[1])
        elif cfg.confidence.builtin_calibration:  # ACC-M16: the shipped golden-corpus fit
            self._service.calibration = builtin_calibration()

    def _conversation_store(self, store: MetadataStore) -> Conversations | None:
        """IF-SYS-031: local SQLite when ``privacy.persist_conversations`` (the default), so
        follow-ups survive restarts and work across sidecar workers; memory otherwise."""
        cfg = self._loaded.config
        if not cfg.privacy.persist_conversations:
            return None  # AskService builds the in-memory store
        cc = cfg.conversations
        return PersistentConversationStore(
            store,
            ttl_s=cc.ttl_minutes * 60.0,
            max_per_user=cc.max_per_user,
            max_total=cc.max_total,
        )

    def forget_conversations(self, ctx: UserContext, conversation_id: str | None = None) -> int:
        """Delete the caller's own conversation state (one conversation, or all of them)."""
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        n = self._service.conversations.forget(ctx.tenant_id, ctx.user_id, conversation_id)
        self._audit_event(ctx, "conversation.forget", "ok", {"conversations": n})
        return n

    def purge_conversations(self) -> int:
        """Remove expired conversation state (operator maintenance: ``run-job
        purge-conversations``). Only expired turns go; nothing of any principal is read."""
        self._require_open()
        assert self._service is not None
        n = self._service.conversations.purge()
        log.info("conversations.purged", extra={"event": "conversations.purged", "count": n})
        return n

    def _audit_alias(self, change: dict[str, Any]) -> None:
        if self._audit is not None:
            self._audit.append(
                AuditEvent(
                    tenant_id=change["tenant_id"],
                    actor=change["actor"],
                    action="value_alias.set",
                    outcome="ok",
                    payload=change,
                )
            )

    def close(self) -> None:
        with self._lock:
            if self._state is State.CLOSED:
                return
            if self._cache is not None:
                self._cache.close()
                self._cache = None
            if self._docs is not None:
                self._docs.store.close()
                self._docs = None
            if self.alerts is not None:
                self.alerts.close()
            self._close_connectors()
            if self._store is not None:
                self._store.close()
                self._store = None
            self._state = State.CLOSED

    def __enter__(self) -> InsightFlow:
        return self.open()

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _require_open(self) -> MetadataStore:
        if self._state is not State.OPEN or self._store is None:
            raise RuntimeStateError(
                f"client is {self._state.value}; call open() first", code="IF-RUNTIME-NOT-OPEN"
            )
        return self._store

    def _close_connectors(self) -> None:
        for conn in self._connectors.values():
            try:
                conn.close()
            except Exception:  # noqa: S112 - closing is best effort
                continue
        self._connectors.clear()

    def reload_secrets(self) -> None:
        """ZC-OPS-05: re-read connector credentials (the config and the environment variables
        it names) without a restart. Connectors reconnect lazily on next use. Same as
        :meth:`reload`; the sidecar calls it on SIGHUP."""
        self.reload()

    def reload(self) -> None:
        """Re-read the config file (ZC-OPS-05). On any error the old config stays active."""
        with self._lock:
            store = self._require_open()
            if self._loaded.source_path is None:
                raise RuntimeStateError(
                    "in-memory config cannot be reloaded", code="IF-RUNTIME-STATE"
                )
            new = load_config(self._loaded.source_path)
            old_store_path = self._loaded.resolve_path(self._loaded.config.metadata.path)
            new_store_path = new.resolve_path(new.config.metadata.path)
            if new_store_path != old_store_path:
                replacement = MetadataStore(new_store_path).open()
                store.close()
                self._store = replacement
            self._close_connectors()  # reconnect lazily with re-read credentials
            self._models.clear()
            if self._cache is not None:
                self._cache.close()
            self._loaded = new
            self._build_services()
            log.info("client.reload", extra={"event": "client.reload"})

    def backup(self, dest: str | Path) -> Path:
        """ZC-OPS-01: consistent snapshot of the metadata store."""
        return self._require_open().backup(dest)

    # -- helpers ----------------------------------------------------------------------

    def _limits(self) -> Limits:
        rt = self._loaded.config.runtime
        return Limits(max_rows=rt.max_result_rows, timeout_s=rt.max_query_seconds)

    def _connector_config(self, source_id: str) -> ConnectorConfig:
        for c in self._loaded.config.connectors:
            if c.id == source_id:
                return c
        raise ConnectorError(f"no connector {source_id!r} in config", code="IF-CONN-UNKNOWN")

    def _ctx(self, ctx: UserContext | None) -> UserContext:
        c = require_context(ctx)
        c.require_active()
        return c

    def persona(self, ctx: UserContext) -> PersonaResolution:
        return resolve_persona(self._ctx(ctx), self._loaded.config.personas.role_map)

    def connector(self, source_id: str) -> Connector:
        with self._lock:
            self._require_open()
            conn = self._connectors.get(source_id)
            if conn is None:
                cfg = self._connector_config(source_id)
                conn = create_connector(
                    cfg,
                    base_dir=self._loaded.base_dir,
                    max_memory_mb=self._loaded.config.runtime.max_memory_mb,
                )
                self._connectors[source_id] = conn
            return conn

    # -- sources and catalog ----------------------------------------------------------

    def check_source(self, source_id: str) -> PrivilegeReport:
        """IF-SYS-114-V02 read-only check."""
        return self.connector(source_id).check_privileges()

    def discover(self, ctx: UserContext, source_id: str) -> DiscoveryResult:
        store = self._require_open()
        ctx = self._ctx(ctx)
        cfg = self._connector_config(source_id)
        conn = self.connector(source_id)
        cat = self._loaded.config.catalog
        scope = IntrospectScope(
            max_tables=cat.max_tables, max_columns_per_table=cat.max_columns_per_table
        )
        snap = discover(conn, scope, OperationScope(self._limits()))
        caps = conn.capabilities()
        store.upsert_source(
            ctx.tenant_id,
            source_id,
            cfg.kind,
            dsn_reference(cfg.dsn),
            {"dialect": caps.dialect, "driver": caps.driver, "driver_version": caps.driver_version},
        )
        version, created = store.save_snapshot(ctx.tenant_id, snap)
        impact: dict[str, Any] | None = None
        if created and version > 1 and self._loaded.config.semantic.paths:
            from insightflow.improve.impact import schema_impact

            impact = schema_impact(self, ctx, source_id)  # ACC-M20 quarantine
        return DiscoveryResult(source_id, version, created, snap, impact)

    def catalog(self, ctx: UserContext, source_id: str) -> CatalogSnapshot | None:
        found = self._require_open().latest_snapshot(self._ctx(ctx).tenant_id, source_id)
        return found[1] if found else None

    def data_version(self, source_id: str, tables: Sequence[str]) -> DataVersion:
        cfg = self._connector_config(source_id)
        return self.connector(source_id).data_version(
            tables, OperationScope(self._limits()), dict(cfg.watermarks)
        )

    # -- semantic model ---------------------------------------------------------------

    def load_semantic_model(
        self,
        ctx: UserContext,
        *,
        path: str | Path | None = None,
        text: str | None = None,
        source_id: str | None = None,
    ) -> ResolvedModel:
        """Load, lint (against the source's latest catalog when given) and persist a model."""
        store = self._require_open()
        ctx = self._ctx(ctx)
        catalog = self.catalog(ctx, source_id) if source_id else None
        if source_id and catalog is None:
            raise SemanticModelError(
                f"source {source_id!r} has not been discovered yet", code="IF-SEM-NO-CATALOG"
            )
        with operation(log, "semantic.load", tenant_id=ctx.tenant_id):
            if text is None:
                if path is None:
                    paths = self._loaded.config.semantic.paths
                    if not paths:
                        raise SemanticModelError("no semantic model path given or configured")
                    path = self._loaded.resolve_path(paths[0])
                try:
                    text = Path(path).read_text(encoding="utf-8")
                except OSError as exc:
                    raise SemanticModelError(
                        f"cannot read semantic model {path}: {exc.strerror}"
                    ) from None
            from insightflow.improve.overlays import apply_text

            raw = apply_text(text, store.fixes(ctx.tenant_id, "active"))  # ADR-051 overlays
            resolved = load_model_text(raw, catalog)
            header = resolved.model.semantic_model
            # The owner's YAML is what is versioned; active fixes are recorded separately and
            # re-applied on every load (ADR-051).
            store.save_semantic_model(ctx.tenant_id, header.id, header.version, text)
            # Versioned definitions: the owner's, unless a metric_version fix bumped the
            # version (synonym fixes are vocabulary, not a definition change).
            base = (
                {m.id: m for m in parse_model(yaml.safe_load(text)).metrics} if raw != text else {}
            )
            recorded: dict[str, dict[str, Any]] = {}
            for m in resolved.model.metrics:
                b = base.get(m.id)
                definition = versioned_definition(
                    b if b is not None and b.version == m.version else m
                )
                recorded[m.id] = definition
                store.record_metric_version(ctx.tenant_id, m.id, m.version, definition, m.owner)
            self._definitions[ctx.tenant_id] = recorded
        with self._lock:
            self._models[ctx.tenant_id] = resolved
        return resolved

    def _model(self, ctx: UserContext) -> ResolvedModel:
        m = self._models.get(ctx.tenant_id)
        if m is None and self._loaded.config.semantic.paths:
            m = self.load_semantic_model(ctx)  # configured model, loaded on first use
        if m is None:
            raise SemanticModelError(
                "no semantic model loaded for this tenant", code="IF-SEM-NOT-LOADED"
            )
        return m

    # -- compile ----------------------------------------------------------------------

    def compile(
        self,
        ctx: UserContext,
        document: IRDocument | dict[str, Any] | str,
        *,
        source_id: str,
        now: datetime | None = None,
    ) -> dict[str, CompiledQuery]:
        """Compile IR into sealed SQL for ``source_id``'s dialect. Does not execute."""
        store = self._require_open()
        ctx = self._ctx(ctx)
        ir = self._loaded.config.ir
        doc = (
            document
            if isinstance(document, IRDocument)
            else parse_document(document, max_depth=ir.max_depth, max_nodes=ir.max_nodes)
        )
        conn = self.connector(source_id)
        opts = CompileOptions(
            dialect=conn.capabilities().dialect,
            timezone=ctx.timezone,
            now=now or datetime.now(UTC),
            approved=store.approved_metric_versions(ctx.tenant_id),
            max_rows=self._loaded.config.runtime.max_result_rows,
        )
        with operation(log, "compile.document", tenant_id=ctx.tenant_id) as outcome:
            result = compile_document(self._model(ctx), doc, opts)
            outcome["queries"] = len(result)
        return result

    def compile_scoped(
        self,
        ctx: UserContext,
        document: IRDocument,
        *,
        source_id: str,
        now: datetime | None = None,
    ) -> dict[str, CompiledQuery]:
        """Compile every MetricQuery of ``document`` exactly as execution does: authorized for
        ``ctx`` (metric and dimension grants) and carrying ``ctx``'s row-scope predicates.
        Raises the policy's denial for anything not granted. Used for browser extracts (T5),
        where the compiled SQL runs outside this process."""
        from dataclasses import replace as _replace

        from insightflow.compile.compiler import compile_metric_query
        from insightflow.ir.nodes import MetricQuery

        store = self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        model = self._model(ctx)
        when = now or datetime.now(UTC)
        decision = self._service.policy.decide(ctx, model, now=when)
        opts = CompileOptions(
            dialect=self.connector(source_id).capabilities().dialect,
            timezone=ctx.timezone,
            now=when,
            approved=store.approved_metric_versions(ctx.tenant_id),
            max_rows=self._loaded.config.runtime.max_result_rows,
        )
        out: dict[str, CompiledQuery] = {}
        for nid, node in document.nodes.items():
            if isinstance(node, MetricQuery):
                filters = decision.authorize(node, model)
                scoped = _replace(opts, row_filters=tuple((f.dimension, f.values) for f in filters))
                out[nid] = compile_metric_query(model, node, scoped, node_id=nid)
        return out

    def policy_decision(self, ctx: UserContext, *, now: datetime | None = None) -> PolicyDecision:
        """The policy decision for ``ctx`` (grants, row scope, fingerprint)."""
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        return self._service.policy.decide(ctx, self._model(ctx), now=now or datetime.now(UTC))

    def plan_document(
        self, question: str, ctx: UserContext, *, now: datetime | None = None
    ) -> tuple[str, IRDocument | None]:
        """(route, IR document) the engine would use for ``question``; executes nothing."""
        self._require_open()
        assert self._service is not None
        p = self._service.plan(question, self._ctx(ctx), now or datetime.now(UTC))
        return p.route.route, p.route.document

    # -- governance: golden tests and certification -----------------------------------

    def _can_govern(self, ctx: UserContext, metric: Metric) -> bool:
        roles = set(self._loaded.config.security.certifier_roles)
        return (metric.owner is not None and metric.owner == ctx.user_id) or bool(
            roles & set(ctx.roles)
        )

    def run_golden_tests(
        self, ctx: UserContext, source_id: str, metric_ids: Sequence[str] | None = None
    ) -> list[GoldenOutcome]:
        store = self._require_open()
        ctx = self._ctx(ctx)
        model = self._model(ctx)
        wanted = list(metric_ids) if metric_ids is not None else [m.id for m in model.model.metrics]
        allowed = [
            mid
            for mid in wanted
            if (m := model.model.metric(mid)) is not None and self._can_govern(ctx, m)
        ]
        denied = sorted(set(wanted) - set(allowed))
        if metric_ids is not None and denied:
            raise AuthError(f"not allowed to test metrics {denied}", code="IF-AUTH-GOVERNANCE")
        outcomes = run_golden_tests(
            model, self.connector(source_id), metric_ids=allowed, limits=self._limits()
        )
        record_outcomes(store, ctx.tenant_id, model, outcomes, self._definitions.get(ctx.tenant_id))
        return outcomes

    def certify(self, ctx: UserContext, metric_id: str, note: str = "") -> ApprovalRecord:
        store = self._require_open()
        ctx = self._ctx(ctx)
        model = self._model(ctx)
        metric = model.model.metric(metric_id)
        if metric is None:
            raise SemanticModelError(f"unknown metric {metric_id!r}", code="IF-SEM-REFERENCE")
        if not self._can_govern(ctx, metric):
            raise AuthError(
                f"only the owner of {metric_id!r} or a certifier role may certify it",
                code="IF-AUTH-GOVERNANCE",
            )
        record = certify(store, ctx.tenant_id, model, metric_id, ctx.user_id, note)
        log.info(
            "metric.certified",
            extra={
                "event": "metric.certified",
                "metric_id": metric_id,
                "version": metric.version,
                "tenant_id": ctx.tenant_id,
            },
        )
        # ACC-M20: golden tests passed and an owner certified again, so re-validated.
        store.release(ctx.tenant_id, "metric", metric_id)
        return record

    # -- ask / explain (M9) ---------------------------------------------------------------

    def _default_source(self, source_id: str | None) -> str:
        if source_id is not None:
            return source_id
        if not self._loaded.config.connectors:
            raise ConnectorError("no connector configured", code="IF-CONN-UNKNOWN")
        return self._loaded.config.connectors[0].id

    def ask(
        self,
        question: str,
        ctx: UserContext,
        *,
        source_id: str | None = None,
        now: datetime | None = None,
        conversation_id: str | None = None,
    ) -> AskResponse:
        """Answer a business question (U-01). Deny by default; every number from evidence.

        ``conversation_id`` (host-chosen) lets a later question refer to this one ("and last
        month?", P34); state is per tenant, user and policy, in memory, and expires."""
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        resp = self._service.ask(
            question,
            ctx,
            source_id=self._default_source(source_id),
            now=now,
            conversation_id=conversation_id,
        )
        if self._loaded.config.profile == "zero_cost" and resp.cost.paid_calls != 0:
            raise RuntimeStateError("paid call recorded under zero_cost", code="IF-ZC-PAID-CALL")
        return resp

    def ask_stream(
        self,
        question: str,
        ctx: UserContext,
        *,
        source_id: str | None = None,
        now: datetime | None = None,
        conversation_id: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream events: accepted, understanding, route, (clarification | plan),
        query_started*, kpis, chart, narrative_delta*, claims_verified, done (IX.11)."""
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        yield from self._service.ask_stream(
            question,
            ctx,
            source_id=self._default_source(source_id),
            now=now,
            conversation_id=conversation_id,
        )

    async def aask(
        self,
        question: str,
        ctx: UserContext,
        *,
        source_id: str | None = None,
        now: datetime | None = None,
        conversation_id: str | None = None,
    ) -> AskResponse:
        """``await client.aask(...)`` for async hosts (§7); runs the pipeline in a worker thread."""
        import asyncio

        return await asyncio.to_thread(
            self.ask,
            question,
            ctx,
            source_id=source_id,
            now=now,
            conversation_id=conversation_id,
        )

    def execute_document(
        self,
        doc: IRDocument,
        ctx: UserContext,
        *,
        source_id: str | None = None,
        now: datetime | None = None,
    ) -> AskResponse:
        """Execute a validated IR document under ``ctx``'s policy, without the answer cache.

        Used by the eval harness for reference results (EV-02): the same policy, compiler,
        checks and claim verification as ``ask``, but no question understanding.
        """
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        return self._service.execute_document(
            doc, ctx, source_id=self._default_source(source_id), now=now
        )

    def evidence(self, request_id: str) -> dict[str, Any] | None:
        """Evidence bundle, claim reports, checks and confidence features of a recent answer."""
        assert self._service is not None
        return self._service.evidence_for(request_id)

    def explain(
        self, question: str, ctx: UserContext, *, now: datetime | None = None
    ) -> dict[str, Any]:
        """Routing explanation for analysts (IF-SYS-099-V08). Executes nothing."""
        self._require_open()
        assert self._service is not None
        return self._service.explain(question, self._ctx(ctx), now=now)

    # -- UI kit support (M17, UI-01) ---------------------------------------------------------

    def suggestions(
        self,
        ctx: UserContext,
        *,
        prefix: str = "",
        limit: int = 8,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Input suggestions for ``<InsightAsk>``: active verified queries and the persona's
        certified KPI set, restricted to what ``ctx`` may ask about."""
        from insightflow.api.suggest import suggestions

        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        return suggestions(
            self._service, ctx, prefix=prefix, limit=limit, now=now or datetime.now(UTC)
        )

    def how_calculated(self, ctx: UserContext, request_id: str) -> dict[str, Any] | None:
        """Plain-words "how calculated" for one of ``ctx``'s recent answers (no SQL).

        Returns ``None`` for unknown, expired (evicted) or another principal's request ids."""
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        return self._service.how_calculated(ctx, request_id)

    def export(
        self,
        ctx: UserContext,
        request_id: str,
        *,
        fmt: Literal["csv", "json"] = "csv",
        at: datetime | None = None,
    ) -> ExportResult:
        """SEC2-10: the rows of one of ``ctx``'s recent answers as a watermarked file.

        Needs a ``can_export`` grant (separate from view), re-runs the answer's IR under the
        policy in force now, caps rows per export (grant ``max_export_rows`` or
        ``security.default_max_export_rows``) and audits the export with the data's SHA-256.
        Unknown and foreign request ids raise ``IF-REQUEST-UNKNOWN`` alike."""
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        return self._service.export(ctx, request_id, fmt=fmt, at=at)

    # -- dashboards, peers, warm-up (DB-01/02, IF-SYS-044, OH-05, IF-SYS-112-V04) -----------

    def pin(
        self,
        ctx: UserContext,
        request_id: str,
        *,
        dashboard_id: str | None = None,
        title: str | None = None,
    ) -> dash.PinResult:
        """DB-01: pin one of ``ctx``'s answers. The tile stores the IR plan, not the result."""
        store = self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        out = dash.pin(
            self._service, store, ctx, request_id, dashboard_id=dashboard_id, title=title
        )
        self._audit_event(
            ctx, "dashboard.pin", "ok", {"dashboard_id": out.dashboard_id, "tile_id": out.tile_id}
        )
        return out

    def create_dashboard(
        self, ctx: UserContext, title: str, *, shared_roles: Sequence[str] = ()
    ) -> str:
        store = self._require_open()
        ctx = self._ctx(ctx)
        did = dash.create(store, ctx, title, tuple(shared_roles))
        self._audit_event(
            ctx,
            "dashboard.create",
            "ok",
            {"dashboard_id": did, "shared_roles": sorted(shared_roles)},
        )
        return did

    def persona_dashboard(self, ctx: UserContext, *, source_id: str | None = None) -> str:
        """DB-02: "make me a dashboard for my area": tiles from the persona KPI set."""
        store = self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        persona = self.persona(ctx).persona
        did = dash.persona_dashboard(
            self._service, store, ctx, persona, self._default_source(source_id)
        )
        self._audit_event(ctx, "dashboard.persona", "ok", {"dashboard_id": did, "persona": persona})
        return did

    def dashboards(self, ctx: UserContext) -> list[dash.DashboardSummary]:
        return dash.summaries(self._require_open(), self._ctx(ctx))

    def dashboard(
        self, ctx: UserContext, dashboard_id: str, *, now: datetime | None = None
    ) -> dash.DashboardView:
        """Every tile re-executed under the *viewer's* policy (DB-01)."""
        store = self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        return dash.view(self._service, store, ctx, dashboard_id, now=now)

    def remove_tile(self, ctx: UserContext, dashboard_id: str, tile_id: str) -> None:
        ctx = self._ctx(ctx)
        dash.remove_tile(self._require_open(), ctx, dashboard_id, tile_id)
        self._audit_event(
            ctx, "dashboard.remove_tile", "ok", {"dashboard_id": dashboard_id, "tile_id": tile_id}
        )

    def delete_dashboard(self, ctx: UserContext, dashboard_id: str) -> None:
        ctx = self._ctx(ctx)
        dash.delete(self._require_open(), ctx, dashboard_id)
        self._audit_event(ctx, "dashboard.delete", "ok", {"dashboard_id": dashboard_id})

    def peer_benchmark(
        self,
        ctx: UserContext,
        metric_id: str,
        *,
        period: str = "last_month",
        source_id: str | None = None,
        now: datetime | None = None,
    ) -> PeerBenchmark:
        """OH-05: the principal's own members ranked into buckets among all peers."""
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        return _peer_benchmark(
            self._service,
            ctx,
            metric_id,
            period=period,
            source_id=self._default_source(source_id),
            now=now,
        )

    def warm_cache(
        self,
        *,
        now: datetime | None = None,
        max_cpu_percent: int | None = None,
        idle_after_s: float | None = None,
    ) -> dict[str, Any]:
        """IF-SYS-112-V04: pre-compute the persona KPI tiles of ``cache.warmup.principals`` into
        the answer cache, in idle windows under a CPU cap. Returns measured statistics."""
        self._require_open()
        assert self._service is not None
        assert self._admission is not None
        cfg = self._loaded.config
        if self._cache is None or not self._cache.enabled:
            return {"enabled": False, "reason": "the answer cache is disabled", "tiles": 0}
        rc = cfg.retrieval.refresh
        throttle = IdleThrottle(
            self._admission,
            max_cpu_percent=max_cpu_percent or cfg.cache.warmup.max_cpu_percent,
            idle_after_s=rc.idle_after_s if idle_after_s is None else idle_after_s,
            max_idle_wait_s=rc.max_idle_wait_s,
        )
        before = self._cache.size_bytes()
        tiles = errors = 0
        principals = []
        for ident in cfg.cache.warmup.principals:
            ctx = self._ctx(UserContext(**ident.model_dump()))
            persona = self.persona(ctx).persona
            principals.append({"user_id": ctx.user_id, "persona": persona})
            for _title, doc in dash.persona_documents(self._service, ctx, persona):
                throttle()
                r = self._service.execute_document(
                    doc, ctx, source_id=self._default_source(None), now=now, use_cache=True
                )
                tiles += 1
                errors += r.status in ("failed",)
        throttle.finish()
        out = {
            "enabled": True,
            "principals": principals,
            "tiles": tiles,
            "errors": errors,
            "cache_bytes_added": self._cache.size_bytes() - before,
            "waited_s": round(throttle.waited_s, 3),
            "slept_s": round(throttle.slept_s, 3),
            "cpu_percent": round(100 * throttle.cpu_s / throttle.wall_s, 1)
            if throttle.wall_s
            else 0.0,
            "max_cpu_percent": throttle.max_cpu_percent,
        }
        if self._audit is not None:
            self._audit.append(
                AuditEvent(
                    "*",
                    "warmup",
                    "cache.warmup",
                    "ok",
                    None,
                    {k: v for k, v in out.items() if k != "principals"},
                )
            )
        return out

    FEEDBACK_REASONS = frozenset(
        {"wrong_number", "wrong_metric", "wrong_scope", "wrong_period", "unclear", "slow", "other"}
    )

    def record_feedback(
        self,
        ctx: UserContext,
        request_id: str,
        rating: str,
        *,
        reason: str | None = None,
        comment: str = "",
        corrected: str = "",
    ) -> None:
        """Record a thumbs up/down on an answer (UI-01 feedback buttons, IF-SYS-118-V01).

        ``corrected`` is the user's corrected interpretation ("I meant gross sales"). The row
        is linked to the answer's provenance (question, route, IR shape and hash, metrics).

        Only the answer's own principal can rate it. Feedback never changes a metric or a
        verified query by itself (IF-SYS-118 review loop)."""
        import re as _re

        from insightflow.errors import RequestError

        self._require_open()
        ctx = self._ctx(ctx)
        if not _re.fullmatch(r"[0-9a-f]{32}", request_id or ""):
            raise RequestError("request_id must be 32 lower-case hex characters")
        if rating not in ("up", "down"):
            raise RequestError("rating must be 'up' or 'down'")
        if reason is not None and reason not in self.FEEDBACK_REASONS:
            raise RequestError(f"reason must be one of {sorted(self.FEEDBACK_REASONS)}")
        if len(comment) > 1000:
            raise RequestError("comment is longer than 1000 characters")
        if len(corrected) > 500:
            raise RequestError("corrected is longer than 500 characters")
        assert self._service is not None
        assert self._audit is not None
        if not self._service.owns_answer(ctx, request_id):
            raise RequestError("unknown request_id", code="IF-REQUEST-UNKNOWN")
        store = self._require_open()
        store.put_feedback(
            ctx.tenant_id,
            request_id,
            ctx.user_id,
            rating,
            reason,
            comment.strip(),
            provenance=self._service.answer_meta(ctx, request_id),
            corrected=corrected.strip(),
        )
        # The chain records that feedback happened, never the free-text comment (ADR-048).
        self._audit.append(
            AuditEvent(
                ctx.tenant_id,
                ctx.user_id,
                "feedback",
                rating,
                request_id,
                {"reason": reason, "has_comment": bool(comment.strip())},
            )
        )

    def require_governance(self, ctx: UserContext) -> None:
        """Raise unless ``ctx`` holds a governance role (security.certifier_roles)."""
        self._require_open()
        self._require_governance(self._ctx(ctx))

    def audit_log(self) -> AuditLog:
        self._require_open()
        assert self._audit is not None
        return self._audit

    def answer_meta(self, ctx: UserContext, request_id: str) -> dict[str, Any] | None:
        """Provenance of one of ``ctx``'s recent answers (question, route, IR shape and hash,
        metrics); None for unknown or another principal's request ids."""
        self._require_open()
        assert self._service is not None
        return self._service.answer_meta(self._ctx(ctx), request_id)

    def add_verified_queries(self, ctx: UserContext, entries: list[dict[str, Any]]) -> list[str]:
        """Load owner-approved entries (each with ``approved_at``). Governance only."""
        self._require_open()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        assert self._vql is not None
        ids = self._vql.load_approved(
            ctx.tenant_id, entries, self._model(ctx), loaded_by=ctx.user_id
        )
        self._audit_event(ctx, "vql.load", "ok", {"entries": ids})
        return ids

    def reload_semantic_model(self, ctx: UserContext) -> ResolvedModel:
        """Rebuild the tenant's model from its configured file plus active fixes."""
        self._require_open()
        ctx = self._ctx(ctx)
        source = self._loaded.config.connectors[0].id if self._loaded.config.connectors else None
        has_catalog = source is not None and self.catalog(ctx, source) is not None
        return self.load_semantic_model(ctx, source_id=source if has_catalog else None)

    def semantic_model(self, ctx: UserContext) -> ResolvedModel:
        """The tenant's resolved semantic model (for lint of digests and other definitions)."""
        self._require_open()
        return self._model(self._ctx(ctx))

    def store(self) -> MetadataStore:
        """The open metadata store (operator tooling: digests, feedback erasure)."""
        return self._require_open()

    def feedback_triage(self, ctx: UserContext, *, limit: int = 1000) -> list[dict[str, Any]]:
        """IF-SYS-118-V02: negative feedback clustered by IR shape, metric set and reason, for
        owner review. Each cluster lists counts and up to five examples. Governance only."""
        rows = self.feedback(ctx, limit)
        clusters: dict[tuple[str, tuple[str, ...], str], dict[str, Any]] = {}
        for f in rows:
            if f["rating"] != "down" or f.get("triaged_fix"):
                continue
            key = (f["ir_shape"] or "none", tuple(f["metric_ids"]), f["reason"] or "unspecified")
            c = clusters.setdefault(
                key,
                {
                    "key": f"{key[0]}|{','.join(key[1]) or '-'}|{key[2]}",
                    "ir_shape": key[0],
                    "metric_ids": list(key[1]),
                    "reason": key[2],
                    "count": 0,
                    "users": set(),
                    "examples": [],
                },
            )
            c["count"] += 1
            c["users"].add(f["user_id"])
            if len(c["examples"]) < 5:
                c["examples"].append(
                    {
                        k: f[k]
                        for k in (
                            "request_id",
                            "question",
                            "comment",
                            "corrected",
                            "route",
                            "principal",
                        )
                    }
                )
        out = []
        for c in clusters.values():
            c["users"] = len(c["users"])
            out.append(c)
        return sorted(out, key=lambda c: (-c["count"], c["key"]))

    def visible_metrics(
        self, ctx: UserContext, *, now: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Metrics ``ctx`` may ask about (MCP ``list_metrics``; R1: nothing else is listed)."""
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        model = self._model(ctx)
        decision = self._service.policy.decide(ctx, model, now=now or datetime.now(UTC))
        approved = self._require_open().approved_metric_versions(ctx.tenant_id)
        return [
            {
                "id": m.id,
                "label": m.label,
                "description": m.description,
                "unit": m.unit,
                "currency": m.currency,
                "version": m.version,
                "certified": (m.id, m.version) in approved,
                "synonyms": list(m.synonyms),
            }
            for m in model.model.metrics
            if m.id in decision.metrics
        ]

    def metric_definition(
        self, ctx: UserContext, metric_id: str, *, now: datetime | None = None
    ) -> dict[str, Any] | None:
        """A visible metric's definition (MCP ``get_definition``). ``None`` when the metric does
        not exist *or* is not granted: the two are indistinguishable (R1). The physical
        expression and filters are shown only when both the grant and the context allow SQL
        (SEC2-09)."""
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._service is not None
        model = self._model(ctx)
        decision = self._service.policy.decide(ctx, model, now=now or datetime.now(UTC))
        m = model.model.metric(metric_id)
        if m is None or m.id not in decision.metrics:
            return None
        approved = self._require_open().approved_metric_versions(ctx.tenant_id)
        out: dict[str, Any] = {
            "id": m.id,
            "label": m.label,
            "description": m.description,
            "type": m.type,
            "unit": m.unit,
            "currency": m.currency,
            "direction": m.direction,
            "owner": m.owner,
            "version": m.version,
            "certified": (m.id, m.version) in approved,
            "synonyms": list(m.synonyms),
        }
        if decision.can_view_sql and ctx.can_view_sql:
            out["expression"] = m.expression or (
                f"{m.numerator} / {m.denominator}" if m.type == "ratio" else None
            )
            out["filters"] = list(m.filters)
        return out

    def feedback(self, ctx: UserContext, limit: int = 100) -> list[dict[str, Any]]:
        """Recent answer feedback of the tenant, for the review loop. Governance only."""
        self._require_open()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        return self._require_open().feedback(ctx.tenant_id, min(max(limit, 1), 1000))

    # -- value index, aliases, verified queries, audit (M7/M8) -------------------------------

    def _require_governance(self, ctx: UserContext) -> None:
        if not set(self._loaded.config.security.certifier_roles) & set(ctx.roles):
            raise AuthError(
                "this operation needs a governance role (security.certifier_roles)",
                code="IF-AUTH-GOVERNANCE",
            )

    def build_value_index(
        self, ctx: UserContext, source_id: str, dimensions: Sequence[str] | None = None
    ) -> dict[str, tuple[int, bool]]:
        """Index indexable dimensions from ``source_id`` (VI-01, VI-03). Governance only."""
        self._require_open()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        model = self._model(ctx)
        conn = self.connector(source_id)
        limit = self._loaded.config.valueindex.max_values_per_column
        opts = CompileOptions(
            dialect=conn.capabilities().dialect, timezone="UTC", now=datetime.now(UTC)
        )
        built: dict[str, tuple[int, bool]] = {}
        skipped_aliases: list[str] = []
        assert self._values is not None
        for d in model.model.dimensions:
            if (
                not d.indexable
                or d.pii
                or d.free_text
                or (dimensions is not None and d.id not in dimensions)
            ):
                continue
            q = compile_dimension_values(model, d.id, opts, limit=limit)
            res = conn.execute(
                q, OperationScope(Limits(max_rows=limit + 1, timeout_s=self._limits().timeout_s))
            )
            rows = list(res.rows)
            truncated = len(rows) > limit or res.truncated
            kept = [(r[0], r[1], r[2]) for r in rows[:limit]]
            # What is actually indexed: str() of the kept rows (replace_dimension's form).
            present = {str(r[0]) for r in kept if r[0] is not None}
            # TX-03: a declared value with no rows (no wallet payments yet) is still a value of
            # the dimension, so "paid by wallet" filters to nothing instead of being dropped.
            for raw in d.value_synonyms:
                if raw not in present:
                    kept.append((raw, raw, 0))
                    present.add(raw)
            n = self._values.replace_dimension(ctx.tenant_id, d.id, kept, truncated=truncated)
            declared = [(display, str(raw)) for raw, display in d.values_alias.items()] + [
                (w, raw) for raw, words in d.value_synonyms.items() for w in words
            ]  # model-declared aliases (VI-06, TX-03)
            for alias, raw in declared:
                if raw not in present:
                    continue
                try:  # an owner's alias fix for the same word wins over the model's default
                    self._values.set_alias(
                        ctx.tenant_id, d.id, alias, raw, actor=f"model:{ctx.user_id}",
                        keep_owner=True,
                    )  # fmt: skip
                except ValueIndexError as exc:
                    skipped_aliases.append(f"{d.id}:{alias}: {exc}")
            built[d.id] = (n, truncated)
        if skipped_aliases:
            log.warning("value index: aliases not applied: %s", "; ".join(skipped_aliases))
        self._audit_event(
            ctx,
            "value_index.build",
            "ok",
            {"dimensions": sorted(built), "aliases_skipped": len(skipped_aliases)},
        )
        return built

    def set_value_alias(self, ctx: UserContext, dimension: str, alias: str, value: str) -> int:
        self._require_open()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        assert self._values is not None
        return self._values.set_alias(ctx.tenant_id, dimension, alias, value, actor=ctx.user_id)

    def load_verified_queries(self, ctx: UserContext, path: str | Path | None = None) -> list[str]:
        """Load owner-approved entries from YAML (``verified_queries:`` list). Governance only."""
        import yaml as _yaml

        self._require_open()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        paths = (
            [Path(path)]
            if path
            else [self._loaded.resolve_path(p) for p in self._loaded.config.vql.paths]
        )
        assert self._vql is not None
        ids: list[str] = []
        for p in paths:
            doc = _yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            ids += self._vql.load_approved(
                ctx.tenant_id,
                doc.get("verified_queries", []),
                self._model(ctx),
                loaded_by=ctx.user_id,
            )
        self._audit_event(ctx, "vql.load", "ok", {"entries": ids})
        return ids

    def propose_verified_query(self, ctx: UserContext, entry: dict[str, Any]) -> str:
        self._require_open()
        ctx = self._ctx(ctx)
        assert self._vql is not None
        e = self._vql.propose(ctx.tenant_id, entry, self._model(ctx), proposed_by=ctx.user_id)
        self._audit_event(ctx, "vql.propose", "ok", {"entry_id": e.id})
        return e.id

    def approve_verified_query(self, ctx: UserContext, entry_id: str) -> None:
        self._require_open()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        assert self._vql is not None
        self._vql.approve(ctx.tenant_id, entry_id, ctx.user_id, self._model(ctx))
        self._audit_event(ctx, "vql.approve", "ok", {"entry_id": entry_id})
        self._require_open().release(ctx.tenant_id, "verified_query", entry_id)

    def active_verified_queries(self, ctx: UserContext) -> list[Any]:
        """Active (approved, not quarantined) verified-query entries of the tenant."""
        self._require_open()
        assert self._vql is not None
        return self._vql.active_entries(self._ctx(ctx).tenant_id)

    def quarantine_verified_queries(self, ctx: UserContext, entry_ids: Sequence[str]) -> None:
        """Stop serving these entries until they are re-approved (ACC-M20)."""
        store = self._require_open()
        ctx = self._ctx(ctx)
        with store.transaction() as con:
            con.executemany(
                "UPDATE verified_queries SET status='quarantined' WHERE tenant_id=? AND "
                "entry_id=? AND status='active'",
                [(ctx.tenant_id, e) for e in entry_ids],
            )

    # -- documents (M14) --------------------------------------------------------------------

    def _require_docs(self) -> DocumentService:
        self._require_open()
        if self._docs is None:
            raise RuntimeStateError("document retrieval is disabled (retrieval.enabled: false)",
                                    code="IF-DOC-DISABLED")  # fmt: skip
        return self._docs

    def ingest_documents(
        self,
        ctx: UserContext,
        path: str | Path,
        *,
        remove_missing: bool = False,
        today: date | None = None,
        **metadata: Any,
    ) -> SyncReport:
        """Ingest a file or sync a directory into the document index (governance role).

        Unchanged files are skipped by content hash; ``remove_missing`` drops documents whose
        files are gone. Metadata comes from front matter or ``<file>.yaml`` sidecars.
        """
        docs = self._require_docs()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        p = Path(path)
        if p.is_dir():
            rep = docs.sync_directory(ctx.tenant_id, p, actor=ctx.user_id,
                                      remove_missing=remove_missing, today=today)  # fmt: skip
        else:
            rep = SyncReport(
                [docs.ingest_file(ctx.tenant_id, p, actor=ctx.user_id, today=today, **metadata)]
            )
        self._audit_event(ctx, "documents.ingest", "ok" if not rep.errors else "partial",
                          {"added": rep.count("added"), "updated": rep.count("updated"),
                           "unchanged": rep.count("unchanged"), "removed": rep.removed,
                           "errors": len(rep.errors)})  # fmt: skip
        return rep

    def refresh_documents(
        self,
        ctx: UserContext,
        directory: str | Path,
        *,
        remove_missing: bool = False,
        today: date | None = None,
        max_cpu_percent: int | None = None,
        idle_after_s: float | None = None,
        max_idle_wait_s: float | None = None,
    ) -> RefreshResult:
        """ZC-OPS-07: incremental directory sync in idle windows under a CPU cap.

        Defaults come from ``retrieval.refresh``. Unchanged files are skipped by content
        hash, as with :meth:`ingest_documents`; the pacing statistics are audited."""
        docs = self._require_docs()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        d = Path(directory)
        if not d.is_dir():
            raise RequestError(f"{d.name!r} is not a directory")
        rc = self._loaded.config.retrieval.refresh
        assert self._admission is not None
        throttle = IdleThrottle(
            self._admission,
            max_cpu_percent=max_cpu_percent or rc.max_cpu_percent,
            idle_after_s=rc.idle_after_s if idle_after_s is None else idle_after_s,
            max_idle_wait_s=rc.max_idle_wait_s if max_idle_wait_s is None else max_idle_wait_s,
        )
        rep = docs.sync_directory(
            ctx.tenant_id, d, actor=ctx.user_id, remove_missing=remove_missing, today=today,
            pace=throttle,
        )  # fmt: skip
        throttle.finish()
        out = RefreshResult(rep, throttle.files, throttle.waited_s, throttle.slept_s,
                            throttle.cpu_s, throttle.wall_s)  # fmt: skip
        self._audit_event(ctx, "documents.refresh", "ok" if not rep.errors else "partial",
                          {"added": rep.count("added"), "updated": rep.count("updated"),
                           "unchanged": rep.count("unchanged"), "removed": rep.removed,
                           "errors": len(rep.errors), "files": out.files,
                           "waited_s": round(out.waited_s, 3), "slept_s": round(out.slept_s, 3),
                           "cpu_percent": round(out.cpu_percent, 1),
                           "max_cpu_percent": throttle.max_cpu_percent})  # fmt: skip
        return out

    def documents(self, ctx: UserContext) -> list[dict[str, Any]]:
        """Document versions in the index (governance role)."""
        docs = self._require_docs()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        return docs.store.documents(ctx.tenant_id)

    def install_calibration(
        self, ctx: UserContext, calibration: Calibration, *, source: str
    ) -> str:
        """Store a fitted confidence calibration and make it active (governance, ADR-028).

        Bands become calibrated (high/medium/low) only for routes with enough support;
        other routes stay uncalibrated and capped at medium.
        """
        self._require_open()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        assert self._store is not None
        assert self._service is not None
        version = calibration.version
        self._store.save_calibration("*", version, ctx.user_id, source, calibration.to_json())
        self._service.calibration = calibration
        self._audit_event(
            ctx,
            "calibration.install",
            "ok",
            {
                "version": version,
                "source": source,
                "support": calibration.support,
                "ece": calibration.ece_by_route,
            },
        )
        return version

    def _audit_event(
        self, ctx: UserContext, action: str, outcome: str, payload: dict[str, Any]
    ) -> None:
        if self._audit is not None:
            self._audit.append(
                AuditEvent(ctx.tenant_id, ctx.user_id, action, outcome, None, payload)
            )

    def audit_events(self, ctx: UserContext, limit: int = 100) -> list[dict[str, Any]]:
        self._require_open()
        ctx = self._ctx(ctx)
        self._require_governance(ctx)
        assert self._audit is not None
        return self._audit.events(ctx.tenant_id, limit)

    def verify_audit_chain(self) -> tuple[bool, int | None]:
        self._require_open()
        assert self._audit is not None
        ok, bad = self._audit.verify()
        if not ok and self.alerts is not None:  # ZC-OPS-04: tampering is critical
            self.alerts.emit(
                "audit.chain_broken",
                "critical",
                f"the audit hash chain is broken at event {bad}",
                {"first_bad_seq": bad},
            )
        return ok, bad
