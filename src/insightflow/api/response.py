"""Response contract v2 (ADR-006, v1 §8 + IX.10). Frozen after Phase 2: changes need approval."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CONTRACT_VERSION: Literal["2.0"] = "2.0"

Status = Literal[
    "answered", "needs_clarification", "denied", "unsupported", "partial", "failed", "abstained"
]
Route = Literal[
    "cache",
    "verified_query",
    "semantic",
    "table_sql",
    "rag",
    "agentic",
    "clarify",
    "abstain",
    "deny",
]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Confidence(_M):
    score: float = Field(ge=0, le=1)
    band: Literal["high", "medium", "low"]
    reasons: tuple[str, ...] = ()
    calibrated: bool = False


class Narrative(_M):
    short: str = Field(max_length=280)
    full: str = ""


class KPI(_M):
    label: str
    value: Any
    unit: str | None = None
    currency: str | None = None
    delta: Any = None
    delta_pct: float | None = None
    period: str | None = None
    metric_id: str


class DataBlock(_M):
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Any, ...], ...] = ()
    row_count: int = 0
    truncated: bool = False


class SQLText(_M):
    dialect: str
    text: str
    params_redacted: tuple[str, ...] = ()


class Action(_M):
    type: Literal["drill", "export", "schedule", "promote_to_metric", "feedback"]
    label: str = ""
    dimension: str | None = None


class ClarificationBlock(_M):
    slot: Literal["metric", "entity", "time", "scope"]
    reason: str = ""
    options: tuple[dict[str, str], ...] = Field(min_length=1)


class Routing(_M):
    route: Route
    rule: str
    signals: dict[str, Any]
    alternatives: tuple[dict[str, str], ...] = ()
    fallbacks: tuple[str, ...] = ()
    deciding_signal: str = ""


class ModelInfo(_M):
    tier: int = 0
    provider: str = "none"
    remote: bool = False


class Provenance(_M):
    request_id: str
    query_ids: tuple[str, ...] = ()
    ir_hash: str | None = None
    ir_version: str | None = None
    metric_versions: dict[str, int] = Field(default_factory=dict)
    source_ids: tuple[str, ...] = ()
    policy_version: int | None = None
    policy_fingerprint: str | None = None
    hierarchy_version: str | None = None
    level: str | None = None
    routing: Routing | None = None
    model: ModelInfo = Field(default_factory=ModelInfo)
    timings_ms: dict[str, float] = Field(default_factory=dict)
    cache_key: str | None = None


class Cost(_M):
    queries: int = 0
    rows_scanned_estimate: int | None = None
    model_tier_used: int = 0
    tokens_local: int = 0
    paid_calls: int = 0


class AskResponse(_M):
    contract_version: Literal["2.0"] = CONTRACT_VERSION
    request_id: str
    status: Status
    level: Literal["L0", "L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8"] | None = None
    route: Route
    certified: bool = False
    confidence: Confidence | None = None
    answer: str = ""
    narrative: Narrative | None = None
    kpis: tuple[KPI, ...] = ()
    data: DataBlock | None = None
    visualizations: tuple[dict[str, Any], ...] = ()
    drivers: tuple[dict[str, Any], ...] = ()
    forecast: dict[str, Any] | None = None
    citations: tuple[dict[str, Any], ...] = ()
    provenance: Provenance
    assumptions: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    follow_up_questions: tuple[str, ...] = ()
    sql: tuple[SQLText, ...] = ()
    actions: tuple[Action, ...] = ()
    clarification: ClarificationBlock | None = None
    cost: Cost = Field(default_factory=Cost)

    @model_validator(mode="after")
    def _invariants(self) -> AskResponse:
        if (self.status == "needs_clarification") != (self.clarification is not None):
            raise ValueError("needs_clarification requires a clarification block and vice versa")
        if self.status in (
            "denied",
            "abstained",
            "unsupported",
            "failed",
            "needs_clarification",
        ) and (self.data or self.kpis or self.sql or self.visualizations):
            raise ValueError(f"a {self.status} response must not carry data, kpis, sql or charts")
        if (
            not self.certified
            and self.status == "answered"
            and not any("uncertified" in limitation for limitation in self.limitations)
        ):
            raise ValueError("uncertified answers must say so in limitations (IR-V2-03)")
        return self
