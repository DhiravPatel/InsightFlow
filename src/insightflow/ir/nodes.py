"""Canonical IR v2 node types (ADR-003, spec IX.6).

No field accepts an expression or SQL (IR-V2-04): fields hold semantic/catalog ids matching
:data:`ID_PATTERN`, enums, numbers, typed literals (always bound as parameters by the
compiler) or bounded natural-language text that never reaches a SQL compiler.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ID_PATTERN = r"^[a-z][a-z0-9_]{0,63}(\.[a-z][a-z0-9_]{0,63})?$"
NODE_ID_PATTERN = r"^n[0-9]{1,3}$"

Id = Annotated[str, Field(pattern=ID_PATTERN)]
NodeRef = Annotated[str, Field(pattern=NODE_ID_PATTERN)]
ShortText = Annotated[str, Field(max_length=280)]

Grain = Literal[
    "none", "hour", "day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year"
]
RangeUnit = Literal[
    "hour", "day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year"
]


class _Node(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- shared value types ------------------------------------------------------------------


class TypedLiteral(_Node):
    """A typed scalar. Values are always bound as SQL parameters, never inlined."""

    type: Literal["string", "integer", "decimal", "boolean", "date", "timestamp"]
    value: Any

    @model_validator(mode="after")
    def _coerce(self) -> TypedLiteral:
        v, t = self.value, self.type
        try:
            if t == "string":
                ok = isinstance(v, str) and len(v) <= 512
                coerced: Any = v
            elif t == "integer":
                ok = isinstance(v, int) and not isinstance(v, bool) and abs(v) < 2**63
                coerced = v
            elif t == "decimal":
                ok = isinstance(v, str | int | Decimal) and not isinstance(v, bool)
                coerced = Decimal(str(v)) if ok else v
                ok = ok and coerced.is_finite()
            elif t == "boolean":
                ok, coerced = isinstance(v, bool), v
            elif t == "date":
                coerced = (
                    v
                    if isinstance(v, date) and not isinstance(v, datetime)
                    else date.fromisoformat(v)
                )
                ok = True
            else:
                coerced = v if isinstance(v, datetime) else datetime.fromisoformat(v)
                ok = True
        except (TypeError, ValueError, InvalidOperation):
            ok = False
        if not ok:
            raise ValueError(f"value {v!r} is not a valid {t} literal")
        object.__setattr__(self, "value", coerced)
        return self


class FieldRef(_Node):
    kind: Literal["dimension", "metric", "column"]
    id: Id


FilterOp = Literal[
    "eq",
    "ne",
    "in",
    "not_in",
    "gt",
    "gte",
    "lt",
    "lte",
    "between",
    "is_null",
    "not_null",
    "starts_with",
]
_ARITY: dict[str, tuple[int, int]] = {
    "eq": (1, 1),
    "ne": (1, 1),
    "gt": (1, 1),
    "gte": (1, 1),
    "lt": (1, 1),
    "lte": (1, 1),
    "starts_with": (1, 1),
    "in": (1, 1000),
    "not_in": (1, 1000),
    "between": (2, 2),
    "is_null": (0, 0),
    "not_null": (0, 0),
}


class Filter(_Node):
    field: FieldRef
    op: FilterOp
    values: tuple[TypedLiteral, ...] = ()

    @model_validator(mode="after")
    def _arity(self) -> Filter:
        lo, hi = _ARITY[self.op]
        if not lo <= len(self.values) <= hi:
            raise ValueError(f"operator {self.op} takes {lo}..{hi} values, got {len(self.values)}")
        if self.op == "starts_with" and self.values[0].type != "string":
            raise ValueError("starts_with needs a string value")
        if len({v.type for v in self.values}) > 1:
            raise ValueError("all filter values must have the same type")
        return self


class RelativeRange(_Node):
    """``count`` periods of ``unit`` ending with the period at ``offset`` (0 = current).

    ``to_date`` cuts the last period at the elapsed time of the current period (MTD, WTD...),
    which also aligns previous periods on equal elapsed time (ACC-M12).
    """

    kind: Literal["relative"] = "relative"
    unit: RangeUnit
    offset: int = Field(default=0, ge=-1200, le=0)
    count: int = Field(default=1, ge=1, le=1200)
    to_date: bool = False
    phrase: ShortText | None = None


class AbsoluteRange(_Node):
    """[start, end) in the principal's timezone. Dates mean local midnight."""

    kind: Literal["absolute"] = "absolute"
    start: datetime | date
    end: datetime | date
    phrase: ShortText | None = None

    @model_validator(mode="after")
    def _order(self) -> AbsoluteRange:
        def as_dt(v: date | datetime) -> datetime:
            return v if isinstance(v, datetime) else datetime(v.year, v.month, v.day)

        s, e = as_dt(self.start), as_dt(self.end)
        if s.tzinfo is not None or e.tzinfo is not None:
            raise ValueError("absolute range bounds are local wall-clock times without offset")
        if s >= e:
            raise ValueError("absolute range start must be before end")
        return self


class TimeSpec(_Node):
    range: Annotated[RelativeRange | AbsoluteRange, Field(discriminator="kind")] | None = None
    grain: Grain = "none"
    calendar: Id | None = None


class OrderBy(_Node):
    field: FieldRef
    dir: Literal["asc", "desc"] = "desc"


# --- node types (IX.6) -------------------------------------------------------------------


class MetricQuery(_Node):
    node: Literal["MetricQuery"] = "MetricQuery"
    metrics: tuple[Id, ...] = Field(min_length=1, max_length=8)
    dimensions: tuple[Id, ...] = Field(default=(), max_length=4)
    filters: tuple[Filter, ...] = Field(default=(), max_length=32)
    time: TimeSpec | None = None
    order: tuple[OrderBy, ...] = Field(default=(), max_length=8)
    limit: int | None = Field(default=None, ge=1, le=10_000)
    compare: NodeRef | None = None
    #: ``company`` requests an above-scope aggregate (OH-04); policy decides if it is allowed.
    scope: Literal["principal", "company"] = "principal"

    @field_validator("metrics", "dimensions")
    @classmethod
    def _unique(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(v)) != len(v):
            raise ValueError("duplicate ids")
        return v

    def refs(self) -> tuple[str, ...]:
        return (self.compare,) if self.compare else ()


class Aggregation(_Node):
    fn: Literal["count", "count_distinct", "sum", "avg", "min", "max", "median", "percentile"]
    field: FieldRef | None = None
    p: float | None = Field(default=None, gt=0, lt=1)

    @model_validator(mode="after")
    def _shape(self) -> Aggregation:
        if self.fn != "count" and self.field is None:
            raise ValueError(f"{self.fn} needs a field")
        if (self.fn == "percentile") != (self.p is not None):
            raise ValueError("p is required for (and only for) percentile")
        return self


class TableQuery(_Node):
    node: Literal["TableQuery"] = "TableQuery"
    tables: tuple[Id, ...] = Field(min_length=1, max_length=12)
    join_path_id: Id | None = None
    projections: tuple[FieldRef, ...] = Field(default=(), max_length=60)
    aggregations: tuple[Aggregation, ...] = Field(default=(), max_length=16)
    filters: tuple[Filter, ...] = Field(default=(), max_length=32)
    order: tuple[OrderBy, ...] = Field(default=(), max_length=8)
    limit: int | None = Field(default=None, ge=1, le=10_000)
    certified: Literal[False] = False  # IR-V2-03

    def refs(self) -> tuple[str, ...]:
        return ()


class AlignBy(_Node):
    period: bool = True
    dimension: Id | None = None


class Compare(_Node):
    node: Literal["Compare"] = "Compare"
    base: NodeRef
    other: NodeRef
    mode: Literal["abs", "pct", "share_point"] = "abs"
    align_by: AlignBy = Field(default_factory=AlignBy)

    def refs(self) -> tuple[str, ...]:
        return (self.base, self.other)


class Decompose(_Node):
    node: Literal["Decompose"] = "Decompose"
    metric: Id
    period_a: TimeSpec
    period_b: TimeSpec
    candidate_dims: tuple[Id, ...] = Field(min_length=1, max_length=6)
    method: Literal["additive", "mix_rate", "ratio_chain"] = "additive"
    top_k: int = Field(default=5, ge=1, le=20)

    def refs(self) -> tuple[str, ...]:
        return ()


class Horizon(_Node):
    unit: RangeUnit
    count: int = Field(ge=1, le=120)


class Forecast(_Node):
    node: Literal["Forecast"] = "Forecast"
    metric: Id
    history_window: TimeSpec
    horizon: Horizon
    method: Literal["run_rate", "linear", "seasonal_naive", "ets"] = "run_rate"
    interval: float = Field(default=0.8, gt=0, lt=1)

    def refs(self) -> tuple[str, ...]:
        return ()


Collection = Literal[
    "policy",
    "sop",
    "contract",
    "targets",
    "board_pack",
    "meeting_notes",
    "product_docs",
    "kb_articles",
]


class Retrieve(_Node):
    node: Literal["Retrieve"] = "Retrieve"
    query_text: str = Field(min_length=1, max_length=512)
    collections: tuple[Collection, ...] = Field(min_length=1, max_length=8)
    filters: tuple[Filter, ...] = Field(default=(), max_length=16)
    top_k: int = Field(default=5, ge=1, le=20)
    require_citation: Literal[True] = True

    def refs(self) -> tuple[str, ...]:
        return ()


class FieldSchema(_Node):
    name: Id
    type: Literal["number", "percent", "currency", "duration", "count"]
    unit: str | None = Field(default=None, max_length=16)


class ExtractThreshold(_Node):
    node: Literal["ExtractThreshold"] = "ExtractThreshold"
    retrieve_ref: NodeRef
    field_schema: FieldSchema

    def refs(self) -> tuple[str, ...]:
        return (self.retrieve_ref,)


class JoinEvidence(_Node):
    node: Literal["JoinEvidence"] = "JoinEvidence"
    data_ref: NodeRef
    doc_ref: NodeRef
    relation: Literal["exceeds", "below", "equals", "mentions"]

    def refs(self) -> tuple[str, ...]:
        return (self.data_ref, self.doc_ref)


class ClarifyOption(_Node):
    label: ShortText
    value: Id


class Clarify(_Node):
    node: Literal["Clarify"] = "Clarify"
    slot: Literal["metric", "entity", "time", "scope"]
    options: tuple[ClarifyOption, ...] = Field(min_length=2, max_length=5)
    reason: ShortText

    def refs(self) -> tuple[str, ...]:
        return ()


class Abstain(_Node):
    node: Literal["Abstain"] = "Abstain"
    reason_code: Literal[
        "unsafe_input",
        "out_of_scope",
        "not_understood",
        "denied",
        "insufficient_evidence",
        "stale_data",
    ]
    user_message: ShortText
    suggestion: ShortText | None = None

    def refs(self) -> tuple[str, ...]:
        return ()


Node = Annotated[
    MetricQuery
    | TableQuery
    | Compare
    | Decompose
    | Forecast
    | Retrieve
    | ExtractThreshold
    | JoinEvidence
    | Clarify
    | Abstain,
    Field(discriminator="node"),
]

#: Allowed target node types for each reference field (enforced by document validation).
REF_TARGETS: dict[tuple[str, str], frozenset[str]] = {
    ("MetricQuery", "compare"): frozenset({"MetricQuery"}),
    ("Compare", "base"): frozenset({"MetricQuery", "TableQuery"}),
    ("Compare", "other"): frozenset({"MetricQuery", "TableQuery"}),
    ("ExtractThreshold", "retrieve_ref"): frozenset({"Retrieve"}),
    ("JoinEvidence", "data_ref"): frozenset({"MetricQuery", "TableQuery", "Compare"}),
    ("JoinEvidence", "doc_ref"): frozenset({"ExtractThreshold"}),
}
