"""Typed configuration schema (spec VIII.7 zero-cost profile; supersedes v1 §9 per Part XXII).

Defaults are the zero-cost profile: every default is local and must never point at a remote
service (VIII.8 "No new config key defaults to a remote service"; tested in
``tests/unit/config/test_schema_defaults.py``).

Unknown keys are rejected (``extra="forbid"``) so that a typo cannot silently disable a guard.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from insightflow.context.personas import Persona

Profile = Literal["zero_cost", "extended"]
Mode = Literal["embedded", "sidecar", "studio", "batch", "browser"]

#: Model providers that run on the adopter's own hardware (VIII.3 Tier 0-2).
LOCAL_MODEL_PROVIDERS: frozenset[str] = frozenset({"none", "llamacpp", "ollama"})
#: Vector engines that run embedded in the host process (VIII.2).
LOCAL_VECTOR_ENGINES: frozenset[str] = frozenset(
    {"none", "sqlite_vec", "duckdb_vss", "hnswlib", "lancedb"}
)
#: Embedding providers that run on local CPU (VIII.2).
LOCAL_EMBEDDING_PROVIDERS: frozenset[str] = frozenset({"none", "onnx", "sentence_transformers"})
LOCAL_CACHE_ENGINES: frozenset[str] = frozenset({"duckdb", "sqlite", "none"})
LOCAL_METADATA_STORES: frozenset[str] = frozenset({"sqlite"})

_PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PrivacyConfig(_Strict):
    offline_only: bool = True
    external_model_calls: bool = False
    persist_conversations: bool = True
    min_group_size: int = Field(default=5, ge=1)  # OH-07 small-cell suppression


class ConfidenceConfig(_Strict):
    """ACC-M16 / XI.3. Without a calibration, bands are capped at medium (ADR-019/028)."""

    #: Use the calibration fitted on the golden corpus that ships with InsightFlow when no
    #: calibration has been installed for this deployment (`insightflow calibration install`).
    #: Off by default: the corpus is not your data (ADR-062).
    builtin_calibration: bool = False


class ConversationsConfig(_Strict):
    """Follow-up state (IF-SYS-031). Persisted in the local metadata store when
    ``privacy.persist_conversations`` is true, otherwise kept in memory."""

    ttl_minutes: int = Field(default=30, ge=1, le=7 * 24 * 60)
    max_per_user: int = Field(default=50, ge=1, le=10_000)
    max_total: int = Field(default=10_000, ge=1, le=10_000_000)


class RuntimeConfig(_Strict):
    max_concurrent_queries: int = Field(default=4, ge=1, le=256)
    max_query_seconds: float = Field(default=30, gt=0, le=3600)
    max_result_rows: int = Field(default=10_000, ge=1, le=10_000_000)
    max_memory_mb: int = Field(default=1024, ge=64)
    #: Admission control (IF-SYS-038, SEC2-08, ZC-OPS-06).
    max_queries_per_request: int = Field(default=8, ge=1, le=64)
    per_principal_queries_per_minute: int = Field(default=120, ge=1)
    admission_wait_s: float = Field(default=2.0, ge=0)
    max_rows_scanned_estimate: int = Field(default=50_000_000, ge=1)


class MetadataConfig(_Strict):
    store: str = "sqlite"
    path: str = "./.insightflow/catalog.db"


class ModelTierConfig(_Strict):
    provider: str = "llamacpp"
    model_path: str | None = None
    #: SEC2-11: model files are verified by SHA-256 before load.
    model_sha256: str | None = None
    base_url: str | None = None  # ollama only; must be loopback under zero_cost
    #: Ollama model tag (e.g. "llama3.2:3b"); llama.cpp uses ``model_path`` instead.
    model: str | None = Field(default=None, max_length=120)
    max_tokens: int = Field(default=512, ge=1, le=32_768)
    enabled: bool = False

    @field_validator("provider")
    @classmethod
    def _provider_shape(cls, v: str) -> str:
        if not _PROVIDER_RE.match(v):
            raise ValueError("provider must be a lower-case identifier")
        return v

    @field_validator("model_sha256")
    @classmethod
    def _sha_shape(cls, v: str | None) -> str | None:
        if v is not None and not _SHA256_RE.match(v):
            raise ValueError("model_sha256 must be 64 lower-case hex characters")
        return v


TierName = Literal["tier1", "tier2"]


def _default_tiers() -> dict[TierName, ModelTierConfig]:
    return {
        "tier1": ModelTierConfig(
            provider="llamacpp", model_path="./models/small-instruct-q4.gguf", max_tokens=512
        ),
        "tier2": ModelTierConfig(
            provider="llamacpp", model_path="./models/7b-instruct-q4.gguf", max_tokens=1024
        ),
    }


class ModelsConfig(_Strict):
    default_provider: str = "none"
    allow_remote_fallback: bool = False
    tiers: dict[TierName, ModelTierConfig] = Field(default_factory=_default_tiers)
    idle_unload_seconds: int = Field(default=600, ge=0)  # ZC-HW-01

    @field_validator("default_provider")
    @classmethod
    def _provider_shape(cls, v: str) -> str:
        if not _PROVIDER_RE.match(v):
            raise ValueError("default_provider must be a lower-case identifier")
        return v


class SecurityConfig(_Strict):
    #: Deny by default is non-negotiable (spec header "Security"); there is no "allow" option.
    default_policy: Literal["deny"] = "deny"
    require_trusted_user_context: Literal[True] = True
    #: Roles allowed to run golden tests and certify metrics they do not own (SM-03).
    #: Empty by default: only a metric's owner may certify it.
    certifier_roles: tuple[str, ...] = ()
    #: SEC2-06: per-principal differencing heuristics. ``alert`` audits and alerts; ``off``
    #: disables the monitor. Detection window in seconds.
    differencing: Literal["alert", "off"] = "alert"
    differencing_window_s: int = Field(default=86_400, ge=60, le=30 * 86_400)
    #: SEC2-10: row cap for an export when the granting policy sets none.
    default_max_export_rows: int = Field(default=10_000, ge=1, le=1_000_000)


class LexicalConfig(_Strict):
    engine: Literal["sqlite_fts5"] = "sqlite_fts5"


class VectorConfig(_Strict):
    engine: str = "none"


class EmbeddingsConfig(_Strict):
    provider: str = "none"
    model_path: str | None = None
    model_sha256: str | None = None


class RefreshConfig(_Strict):
    """ZC-OPS-07: document index refresh runs in idle windows under a CPU cap."""

    #: Share of one core the refresh may use, averaged per file (process CPU / wall time).
    max_cpu_percent: int = Field(default=25, ge=1, le=100)
    #: Wait before each file until no query has been admitted for this long (0 = no wait).
    idle_after_s: float = Field(default=2.0, ge=0, le=3600)
    #: Give up waiting for an idle window after this long and refresh anyway.
    max_idle_wait_s: float = Field(default=300, ge=0, le=86_400)


class RetrievalConfig(_Strict):
    enabled: bool = True
    index_path: str = "./.insightflow/index"
    refresh: RefreshConfig = Field(default_factory=RefreshConfig)
    lexical: LexicalConfig = Field(default_factory=LexicalConfig)
    vector: VectorConfig = Field(default_factory=VectorConfig)
    embeddings: EmbeddingsConfig = Field(default_factory=EmbeddingsConfig)


class McpIdentity(_Strict):
    """SEC2-13: the local principal an MCP client acts as. Set by the operator in config;
    nothing an assistant sends can change it."""

    tenant_id: str = Field(pattern=r"^[A-Za-z0-9_.:@-]{1,128}$")
    user_id: str = Field(pattern=r"^[A-Za-z0-9_.:@-]{1,128}$")
    roles: tuple[str, ...] = ()
    org_unit_ids: tuple[str, ...] = ()
    persona: str | None = None
    locale: str = "en-IN"
    timezone: str = "UTC"


class WarmupConfig(_Strict):
    """IF-SYS-112-V04: principals whose persona dashboards are pre-computed in idle windows
    (``insightflow run-job warm-cache``), under the refresh CPU cap."""

    principals: tuple[McpIdentity, ...] = Field(default=(), max_length=500)
    max_cpu_percent: int = Field(default=25, ge=1, le=100)


class CacheConfig(_Strict):
    engine: str = "duckdb"
    path: str = "./.insightflow/cache.duckdb"
    max_mb: int = Field(default=512, ge=0)
    warmup: WarmupConfig = Field(default_factory=lambda: WarmupConfig())


class ChartsConfig(_Strict):
    spec: Literal["vega_lite"] = "vega_lite"
    renderer_hint: Literal["echarts", "vega_embed", "chartjs", "table"] = "echarts"


class AlertsConfig(_Strict):
    """ZC-OPS-04: alerts are always logged; a host-owned webhook is optional."""

    #: Host-owned endpoint (loopback under the zero-cost profile, ZC-R8). None = log only.
    webhook_url: str | None = Field(default=None, pattern=r"^https?://")
    #: Environment variable holding the HMAC-SHA256 secret for X-InsightFlow-Signature.
    secret_env: str | None = Field(default=None, pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")
    min_severity: Literal["info", "warning", "critical"] = "warning"
    dedupe_seconds: float = Field(default=600, ge=0, le=86_400)
    timeout_s: float = Field(default=5, gt=0, le=60)


class ObservabilityConfig(_Strict):
    logs: Literal["json", "text"] = "json"
    metrics_endpoint: bool = False
    metrics_bind: str = "127.0.0.1"
    traces: Literal["file", "console", "none", "otlp"] = "file"
    otlp_endpoint: str | None = None
    alerts: AlertsConfig = Field(default_factory=AlertsConfig)


class FeaturesConfig(_Strict):
    #: Router rule R11: constrained text-to-SQL is opt-in.
    uncertified_sql: bool = False


class ConnectorConfig(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    kind: Literal["sqlite", "duckdb", "postgres", "mysql", "files"]
    #: A path, a DSN, ``env:VAR`` or ``secretfile:PATH`` (resolved at connect time, never
    #: logged; a secret file is re-read on reload/SIGHUP). Relative paths are resolved
    #: against the directory of the config file.
    dsn: str
    read_only: Literal[True] = True
    #: Data-version watermarks per table, e.g. ``{bills: updated_at}`` (IF-SYS-112-V02).
    watermarks: dict[str, str] = Field(default_factory=dict)


#: IR-V2-02 defaults. Under ``profile: zero_cost`` they may be lowered, never raised.
IR_MAX_DEPTH = 6
IR_MAX_NODES = 24


class IRConfig(_Strict):
    max_depth: int = Field(default=IR_MAX_DEPTH, ge=1, le=32)
    max_nodes: int = Field(default=IR_MAX_NODES, ge=1, le=256)


class PersonasConfig(_Strict):
    #: Host role -> persona (P-01, IF-SYS-108-V01). Unmapped roles grant no persona.
    role_map: dict[str, Persona] = Field(default_factory=dict)
    #: Per-persona jargon list override (P-05): terms the narrative must not use unless the
    #: question did. Personas not listed keep the built-in list in ``narrative/persona.py``.
    jargon: dict[Persona, list[str]] = Field(default_factory=dict)
    #: X.4 persona KPI sets (metric ids) for persona dashboards, briefs and warm-up. Personas
    #: not listed use the metrics whose ``persona_default`` names them.
    kpi_sets: dict[Persona, list[str]] = Field(default_factory=dict)


class CatalogConfig(_Strict):
    max_tables: int = Field(default=2000, ge=1, le=100_000)
    max_columns_per_table: int = Field(default=1000, ge=1, le=10_000)


class PolicyConfig(_Strict):
    #: Policy YAML (ADR-017). None = no grants = nothing visible (deny by default).
    path: str | None = None


class ValueIndexConfig(_Strict):
    max_values_per_column: int = Field(default=50_000, ge=1, le=1_000_000)  # VI-03
    fuzzy_threshold: float = Field(default=0.8, ge=0.5, le=1.0)  # VI-04


class VQLConfig(_Strict):
    paths: tuple[str, ...] = ()
    direct_threshold: float = Field(default=0.92, ge=0.5, le=1.0)
    four_eyes: bool = True


class NormalizerConfig(_Strict):
    #: Extra dictionaries: packs first, then tenant (precedence tenant > pack > built-in).
    pack_dictionaries: tuple[str, ...] = ()
    tenant_dictionaries: tuple[str, ...] = ()


class SemanticConfig(_Strict):
    #: Semantic model YAML files (ADR-004). Relative to the config file directory.
    paths: tuple[str, ...] = ()


class McpConfig(_Strict):
    #: Required for ``insightflow mcp serve``; without it the server refuses to start.
    identity: McpIdentity | None = None


class DigestsConfig(_Strict):
    #: Digest definition YAML files (IF-SYS-117-V01), relative to the config file.
    paths: tuple[str, ...] = ()
    #: Delivery attempts per recipient before the run reports a failure (IF-SYS-117-V04).
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_backoff_s: float = Field(default=1.0, ge=0, le=60)


class ImprovementConfig(_Strict):
    """Feedback-to-fix loop and drift replay (IF-SYS-118, ACC-M18/M19, IF-SYS-111-V04)."""

    #: SEC2-14: the approver of a fix must not be its proposer.
    four_eyes: bool = True
    #: Drift alert when corpus accuracy drops by more than this many points.
    max_drop_pts: float = Field(default=0.5, ge=0, le=100)
    #: Calibration drift alert (and optional re-fit) above this ECE.
    ece_limit: float = Field(default=0.05, gt=0, le=1)
    #: ECE is only judged with at least this many corpus cases.
    min_cases_for_ece: int = Field(default=20, ge=5)


class PluginsConfig(_Strict):
    """IF-SYS-008: importable modules that define ``register(registry)``."""

    modules: tuple[str, ...] = Field(default=(), max_length=32)
    #: Side-effect classes plugin tools may declare besides ``read_only``. Must stay empty under
    #: the zero-cost profile (ZC-R10).
    allow_side_effects: tuple[Literal["writes", "external_network"], ...] = ()

    @field_validator("modules")
    @classmethod
    def _dotted(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        import re

        for m in v:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*", m):
                raise ValueError(f"plugin module {m!r} is not a dotted Python module name")
        return v


class InsightFlowConfig(_Strict):
    profile: Profile = "zero_cost"
    mode: Mode = "embedded"
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    conversations: ConversationsConfig = Field(default_factory=ConversationsConfig)
    confidence: ConfidenceConfig = Field(default_factory=ConfidenceConfig)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    metadata: MetadataConfig = Field(default_factory=MetadataConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    charts: ChartsConfig = Field(default_factory=ChartsConfig)
    observability: ObservabilityConfig = Field(default_factory=ObservabilityConfig)
    features: FeaturesConfig = Field(default_factory=FeaturesConfig)
    ir: IRConfig = Field(default_factory=IRConfig)
    personas: PersonasConfig = Field(default_factory=PersonasConfig)
    catalog: CatalogConfig = Field(default_factory=CatalogConfig)
    semantic: SemanticConfig = Field(default_factory=SemanticConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    valueindex: ValueIndexConfig = Field(default_factory=ValueIndexConfig)
    vql: VQLConfig = Field(default_factory=VQLConfig)
    normalizer: NormalizerConfig = Field(default_factory=NormalizerConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    digests: DigestsConfig = Field(default_factory=DigestsConfig)
    improvement: ImprovementConfig = Field(default_factory=ImprovementConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    connectors: tuple[ConnectorConfig, ...] = ()

    @model_validator(mode="after")
    def _unique_connectors(self) -> InsightFlowConfig:
        ids = [c.id for c in self.connectors]
        if len(ids) != len(set(ids)):
            raise ValueError(
                f"duplicate connector ids: {sorted({i for i in ids if ids.count(i) > 1})}"
            )
        return self
