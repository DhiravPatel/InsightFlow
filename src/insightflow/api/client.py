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
from typing import Any

from insightflow.api.ask import AskService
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
from insightflow.config.loader import LoadedConfig, load_config, load_mapping
from insightflow.config.schema import ConnectorConfig
from insightflow.context.personas import PersonaResolution, resolve_persona
from insightflow.context.runtime import Limits, OperationScope
from insightflow.context.user_context import UserContext, require_context
from insightflow.errors import AuthError, ConnectorError, RuntimeStateError, SemanticModelError
from insightflow.execute.coordinator import Admission
from insightflow.ir.document import IRDocument, parse_document
from insightflow.normalize.normalizer import load_lexicon
from insightflow.obs.logging import get_logger, operation
from insightflow.policy.engine import PolicyEngine
from insightflow.rag.service import DocumentService, SyncReport
from insightflow.rag.store import DocumentStore
from insightflow.semantic.lint import ResolvedModel
from insightflow.semantic.loader import load_model_file, load_model_text
from insightflow.semantic.model import Metric
from insightflow.valueindex.index import ValueIndex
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
        self._values: ValueIndex | None = None
        self._vql: VerifiedQueryLibrary | None = None
        self._policy: PolicyEngine | None = None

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

    def _build_services(self) -> None:
        cfg = self._loaded.config
        assert self._store is not None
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
        self._cache = None
        if cfg.cache.engine == "duckdb" and cfg.cache.max_mb > 0:
            self._cache = AnswerCache(
                self._loaded.resolve_path(cfg.cache.path), max_mb=cfg.cache.max_mb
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
        store = self._store
        self._docs = None
        if cfg.retrieval.enabled:
            index = self._loaded.resolve_path(cfg.retrieval.index_path) / "documents.db"
            self._docs = DocumentService(DocumentStore(index))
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
        )
        latest = store.latest_calibration("*")
        if latest is not None:  # IF-SYS-111-V02: the newest installed calibration is active
            self._service.calibration = Calibration.from_json(latest[1])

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
        return DiscoveryResult(source_id, version, created, snap)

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
            if text is not None:
                resolved, raw = load_model_text(text, catalog), text
            else:
                if path is None:
                    paths = self._loaded.config.semantic.paths
                    if not paths:
                        raise SemanticModelError("no semantic model path given or configured")
                    path = self._loaded.resolve_path(paths[0])
                resolved, raw = load_model_file(path, catalog)
            header = resolved.model.semantic_model
            store.save_semantic_model(ctx.tenant_id, header.id, header.version, raw)
            for m in resolved.model.metrics:
                store.record_metric_version(
                    ctx.tenant_id, m.id, m.version, m.model_dump(mode="json"), m.owner
                )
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
        record_outcomes(store, ctx.tenant_id, model, outcomes)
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
            n = self._values.replace_dimension(
                ctx.tenant_id, d.id, [(r[0], r[1], r[2]) for r in rows[:limit]], truncated=truncated
            )
            for raw, display in d.values_alias.items():  # model-declared aliases (VI-06)
                if any(r[0] == raw for r in rows):
                    self._values.set_alias(
                        ctx.tenant_id, d.id, display, raw, actor=f"model:{ctx.user_id}"
                    )
            built[d.id] = (n, truncated)
        self._audit_event(ctx, "value_index.build", "ok", {"dimensions": sorted(built)})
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
        return self._audit.verify()
