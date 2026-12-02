"""Semantic model schema (ADR-004, spec XIII.5).

Structural validation lives here (pydantic, ``extra="forbid"``); cross-reference and policy
checks live in :mod:`insightflow.semantic.lint` so every problem is reported at once.
"""

from __future__ import annotations

import re
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from insightflow.context.personas import Persona

ID = r"^[a-z][a-z0-9_]{0,63}$"
COLREF = r"^[a-z][a-z0-9_]{0,63}\.[A-Za-z_][A-Za-z0-9_]{0,127}$"
TABLE = r"^([A-Za-z_][A-Za-z0-9_]{0,127}\.)?[A-Za-z_][A-Za-z0-9_]{0,127}$"

MetricType = Literal[
    "sum",
    "count",
    "count_distinct",
    "avg",
    "min",
    "max",
    "median",
    "percentile",
    "ratio",
    "derived",
]
Unit = Literal["currency", "count", "percent", "ratio", "duration", "quantity"]
_DURATION_RE = re.compile(r"P(?=\d|T\d)(\d+D)?(T(?=\d)(\d+H)?(\d+M)?(\d+S)?)?")
ATOMIC_TYPES = frozenset(
    {"sum", "count", "count_distinct", "avg", "min", "max", "median", "percentile"}
)
#: Order-statistic metrics (continuous interpolation, like PERCENTILE_CONT): never additive.
QUANTILE_TYPES = frozenset({"median", "percentile"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _check_tz(v: str) -> str:
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown IANA timezone {v!r}") from None
    return v


class ModelHeader(_Strict):
    id: str = Field(pattern=ID)
    version: int = Field(ge=1)


class Entity(_Strict):
    id: str = Field(pattern=ID)
    table: str = Field(pattern=TABLE)
    key: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
    grain: str = ""


class Join(_Strict):
    id: str = Field(pattern=ID)
    left: str = Field(pattern=COLREF)
    right: str = Field(pattern=COLREF)
    #: left:right cardinality. ``many_to_one`` = many left rows per right row.
    cardinality: Literal["many_to_one", "one_to_one", "one_to_many", "many_to_many"]
    status: Literal["approved", "unreviewed", "rejected"] = "unreviewed"


class Calendar(_Strict):
    id: str = Field(pattern=ID)
    #: "MM-DD"; fiscal years must start on the first day of a month.
    fiscal_year_start: str = "01-01"
    week_start: Literal["monday", "sunday"] = "monday"
    timezone: str = "UTC"
    #: NF-04 retail calendar: weeks per period in each 13-week quarter. With a pattern,
    #: ``month`` means the retail period, ``fiscal_quarter`` 13 weeks and ``fiscal_year`` 52 or
    #: 53 weeks (the 53rd week extends the last period). The fiscal year ends on the
    #: ``retail_year_end`` ("last" or "nearest") week-end day of the month before
    #: ``fiscal_year_start`` (e.g. NRF: 02-01, sunday weeks, nearest: the Saturday nearest
    #: 31 January). The year is named after the calendar year it starts in.
    retail_pattern: Literal["4-4-5", "4-5-4", "5-4-4"] | None = None
    retail_year_end: Literal["last", "nearest"] = "last"

    @field_validator("fiscal_year_start")
    @classmethod
    def _fy(cls, v: str) -> str:
        m = re.fullmatch(r"(\d{2})-(\d{2})", v)
        if not m or not 1 <= int(m.group(1)) <= 12 or m.group(2) != "01":
            raise ValueError("fiscal_year_start must be 'MM-01'")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        return _check_tz(v)

    @property
    def fiscal_start_month(self) -> int:
        return int(self.fiscal_year_start[:2])


class TimeBinding(_Strict):
    column: str = Field(pattern=COLREF)
    #: IANA zone the column's (naive) values are recorded in. Per-row zones are not supported.
    timezone: str = "UTC"
    type: Literal["timestamp", "date"] = "timestamp"

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        return _check_tz(v)


class PlausibleRange(_Strict):
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _order(self) -> PlausibleRange:
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("plausible_range.min must be <= max")
        return self


class PerEntity(_Strict):
    """Two-stage aggregation: one value per entity (per group), then SUM / COUNT over entities.

    * ``type: count`` counts the entities in each group, optionally only those with at least
      ``having_min`` distinct ``having_distinct`` values (repeat customers: >= 2 bills).
    * ``type: sum`` sums one value per entity; ``expression`` is an attribute of the entity
      (taken with MAX, so joins that repeat it do not double count), e.g. tables per outlet.
    * ``per_day`` also makes every calendar day of the metric's time column a separate entity
      ("outlet open days").
    """

    keys: tuple[str, ...] = Field(min_length=1, max_length=4)
    per_day: bool = False
    having_distinct: str | None = Field(default=None, pattern=COLREF)
    having_min: int = Field(default=2, ge=1, le=1000)

    @field_validator("keys")
    @classmethod
    def _keys(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for k in v:
            if not re.fullmatch(COLREF, k):
                raise ValueError(f"per_entity key {k!r} must be <entity>.<column>")
        return v


class Cohort(_Strict):
    """Keep base rows whose entity existed long enough before the window starts
    (like-for-like stores: opened at least ``months_before_window`` months earlier)."""

    column: str = Field(pattern=COLREF)
    months_before_window: int = Field(ge=0, le=120)  # 0: existed before the period


class Allocation(_Strict):
    """ACC-M08 rewrite: a ``sum`` over the base entity broken down by a dimension that lives
    on ``to`` (reached by one one-to-many join) is split across the ``to`` rows pro rata to
    ``weight``. The shares of one base row add up to 1, so breakdowns reconcile to the total.
    ``filters`` choose the rows that carry a share (e.g. non-void lines)."""

    to: str = Field(pattern=ID)
    weight: str = Field(pattern=COLREF)
    filters: tuple[str, ...] = ()
    #: Plain-language description shown with every allocated answer, e.g.
    #: "bill lines, in proportion to line value".
    label: str = Field(default="", max_length=120)


class Duration(_Strict):
    """The value of each row is ``end - start`` in ``unit`` (delivery TAT, sales cycle)."""

    start: str = Field(pattern=COLREF)
    end: str = Field(pattern=COLREF)
    unit: Literal["days", "hours", "minutes"] = "days"


class Snapshot(_Strict):
    """Point-in-time state as of the end of the requested period (MRR, AR balance, stock).

    * interval style: a row is in the state while ``valid_from <= as_of`` and
      (``valid_to`` is null or later than ``as_of``);
    * snapshot-table style: the rows of the latest ``snapshot_date`` before ``as_of``.
    """

    valid_from: str | None = Field(default=None, pattern=COLREF)
    valid_to: str | None = Field(default=None, pattern=COLREF)
    snapshot_date: str | None = Field(default=None, pattern=COLREF)
    #: Read the state at the end (default) or at the start of the period (retention bases).
    at: Literal["end", "start"] = "end"

    @model_validator(mode="after")
    def _style(self) -> Snapshot:
        if (self.valid_from is None) == (self.snapshot_date is None):
            raise ValueError("snapshot needs exactly one of valid_from / snapshot_date")
        if self.snapshot_date is not None and self.valid_to is not None:
            raise ValueError("valid_to only applies to the interval style")
        return self


class Metric(_Strict):
    id: str = Field(pattern=ID)
    label: str = Field(min_length=1, max_length=120)
    description: str = ""
    synonyms: tuple[str, ...] = ()
    owner: str | None = None
    type: MetricType
    #: Base entity. Optional when it follows from the time column or the expression.
    entity: str | None = Field(default=None, pattern=ID)
    expression: str | None = None
    numerator: str | None = Field(default=None, pattern=ID)
    denominator: str | None = Field(default=None, pattern=ID)
    distinct_key: str | None = Field(default=None, pattern=COLREF)
    #: For ``type: percentile``: the fraction, e.g. 0.9 for p90 (continuous interpolation).
    percentile: float | None = Field(default=None, gt=0, lt=1)
    filters: tuple[str, ...] = ()
    time: TimeBinding | None = None
    calendar: str | None = Field(default=None, pattern=ID)
    unit: Unit
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    direction: Literal["up_good", "down_good", "neutral"] = "neutral"
    additive: bool | None = None
    plausible_range: PlausibleRange | None = None
    persona_default: tuple[Persona, ...] = ()
    #: Personas for whom this metric is the default reading of an ambiguous term it shares
    #: with other metrics ("aggregator revenue": GOV for a manager, the payout for finance).
    #: Unlike ``persona_default`` it does not make the metric a headline KPI of the persona.
    preferred_by: tuple[Persona, ...] = ()
    certified: bool = False
    version: int = Field(default=1, ge=1)
    visibility: Literal["scoped", "company_aggregate_allowed"] = "scoped"
    peer_benchmark: Literal["none", "anonymized"] = "none"
    #: TX-01: whether the amount includes indirect tax (GST). Sales and revenue metrics in
    #: currency must declare it (lint warning otherwise).
    tax_treatment: Literal["excluded", "included", "not_applicable"] | None = None
    #: ISO-8601 duration, e.g. PT2H or P1D (ACC-M13).
    freshness_sla: str | None = None
    golden_tests: tuple[str, ...] = ()
    #: People key for small-cell suppression (OH-07), e.g. employees.employee_id.
    privacy_key: str | None = Field(default=None, pattern=COLREF)
    per_entity: PerEntity | None = None
    #: Measure the same rows this many days earlier (364 = same weekday last year); periods
    #: are labelled with the current window's buckets so they line up for growth formulas.
    time_shift_days: int | None = Field(default=None, ge=1, le=3660)
    cohort: Cohort | None = None
    allocate: tuple[Allocation, ...] = ()
    duration: Duration | None = None
    snapshot: Snapshot | None = None

    @field_validator("freshness_sla")
    @classmethod
    def _duration(cls, v: str | None) -> str | None:
        if v is not None and not _DURATION_RE.fullmatch(v):
            raise ValueError("freshness_sla must be an ISO-8601 duration such as PT2H or P1D")
        return v

    @model_validator(mode="after")
    def _shape(self) -> Metric:
        t = self.type
        if t in ("ratio",):
            if not (self.numerator and self.denominator) or self.expression:
                raise ValueError(f"metric {self.id}: ratio needs numerator and denominator only")
        elif t == "derived":
            if not self.expression or self.numerator or self.denominator:
                raise ValueError(f"metric {self.id}: derived needs an expression over metric ids")
        else:
            if self.numerator or self.denominator:
                raise ValueError(f"metric {self.id}: numerator/denominator only for ratio")
            if t == "count_distinct" and not (self.distinct_key or self.expression):
                raise ValueError(f"metric {self.id}: count_distinct needs distinct_key (ACC-M22)")
            valued = ("sum", "avg", "min", "max", "median", "percentile")
            if self.duration is not None:
                if t not in valued or self.expression:
                    raise ValueError(
                        f"metric {self.id}: duration replaces the expression of "
                        "sum/avg/min/max/median/percentile"
                    )
            elif t in valued and not self.expression:
                raise ValueError(f"metric {self.id}: {t} needs an expression")
        if (t == "percentile") != (self.percentile is not None):
            raise ValueError(
                f"metric {self.id}: percentile (0-1) is required for, and only for, "
                "type: percentile"
            )
        if t in QUANTILE_TYPES:
            if self.additive:
                raise ValueError(f"metric {self.id}: a {t} is not additive (no totals from parts)")
            if self.per_entity or self.allocate or self.snapshot:
                raise ValueError(
                    f"metric {self.id}: per_entity / allocate / snapshot do not apply to {t}"
                )
        if t not in ATOMIC_TYPES and (self.per_entity or self.time_shift_days or self.cohort):
            raise ValueError(
                f"metric {self.id}: per_entity / time_shift_days / cohort are for atomic metrics"
            )
        if self.snapshot is not None and (
            t not in ("sum", "count", "count_distinct")
            or self.per_entity
            or self.time_shift_days
            or self.allocate
        ):
            raise ValueError(f"metric {self.id}: snapshot works with plain sum / count metrics")
        if self.allocate and (t != "sum" or self.per_entity is not None):
            raise ValueError(f"metric {self.id}: allocate is only for plain sum metrics")
        if len({a.to for a in self.allocate}) != len(self.allocate):
            raise ValueError(f"metric {self.id}: one allocation per target entity")
        if self.per_entity is not None:
            if t not in ("sum", "count"):
                raise ValueError(f"metric {self.id}: per_entity works with sum or count")
            if t == "count" and self.expression:
                raise ValueError(f"metric {self.id}: per_entity count takes no expression")
            if t == "sum" and self.per_entity.having_distinct:
                raise ValueError(f"metric {self.id}: having_distinct is only for per_entity count")
        if self.unit == "currency" and not self.currency:
            raise ValueError(f"metric {self.id}: currency metrics must declare currency (ACC-M11)")
        if self.unit != "currency" and self.currency:
            raise ValueError(f"metric {self.id}: currency is only valid with unit: currency")
        return self


class Dimension(_Strict):
    id: str = Field(pattern=ID)
    label: str = ""
    column: str = Field(pattern=COLREF)
    key: str | None = Field(default=None, pattern=COLREF)
    type: Literal["string", "integer", "decimal", "boolean", "date"] = "string"
    synonyms: tuple[str, ...] = ()
    pii: bool = False
    free_text: bool = False
    indexable: bool = False
    high_cardinality: bool = False
    org_binding: str | None = Field(default=None, pattern=ID)
    #: Other dimensions whose values are the same members (a visitor's state and the ship
    #: state): a row scope on this dimension may be applied through them (ADR-046).
    scope_aliases: tuple[str, ...] = ()
    values_alias: dict[str, str] = Field(default_factory=dict)
    #: TX-03 alias table: stored value -> words users say for it ("UPI": [GPay, PhonePe]).
    #: Indexed as value-index aliases when the value index is built.
    value_synonyms: dict[str, tuple[str, ...]] = Field(default_factory=dict)


class GlossaryTarget(_Strict):
    metric: str | None = Field(default=None, pattern=ID)
    dimension: str | None = Field(default=None, pattern=ID)

    @model_validator(mode="after")
    def _one(self) -> GlossaryTarget:
        if (self.metric is None) == (self.dimension is None):
            raise ValueError("glossary maps_to needs exactly one of metric / dimension")
        return self


class GlossaryTerm(_Strict):
    term: str = Field(min_length=1, max_length=80)
    maps_to: GlossaryTarget


class GoldenFilter(_Strict):
    dimension: str = Field(pattern=ID)
    op: Literal["eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "is_null", "not_null"]
    values: tuple[Any, ...] = ()


class GoldenTime(_Strict):
    start: str  # ISO date or datetime, inclusive, principal timezone
    end: str  # exclusive
    grain: Literal[
        "none", "hour", "day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year"
    ] = "none"


class GoldenExpected(_Strict):
    #: Expected rows: dimension values (in ``dimensions`` order, period first if grain) then
    #: one value per metric.
    rows: tuple[tuple[Any, ...], ...] | None = None
    value: Any = None

    @model_validator(mode="after")
    def _one(self) -> GoldenExpected:
        if (self.rows is None) == (self.value is None):
            raise ValueError("expected needs exactly one of rows / value")
        return self


class GoldenTest(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,95}$")
    metric: str = Field(pattern=ID)
    kind: Literal["scalar", "breakdown", "edge"] = "scalar"
    dimensions: tuple[str, ...] = ()
    filters: tuple[GoldenFilter, ...] = ()
    time: GoldenTime | None = None
    timezone: str = "UTC"
    expected: GoldenExpected
    rel_tolerance: float = Field(default=1e-9, ge=0, le=0.01)
    ordered: bool = False

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        return _check_tz(v)


class ClarificationPolicy(_Strict):
    """ACC-M17 clarify-or-guess, opted into by the model owner. Without it, every term listed
    in ``ambiguous_terms`` is clarified (the owner declared that the readings differ)."""

    #: Answer the first reading, naming the others, when every reading agrees within this
    #: relative difference (on each row, with the same members and ranking) on the data asked.
    guess_within_pct: float = Field(default=2.0, gt=0, le=10)
    #: Terms that are always clarified even when the readings agree.
    always_ask: tuple[str, ...] = ()


class SemanticModel(_Strict):
    semantic_model: ModelHeader
    entities: tuple[Entity, ...] = ()
    joins: tuple[Join, ...] = ()
    calendars: tuple[Calendar, ...] = ()
    metrics: tuple[Metric, ...] = ()
    dimensions: tuple[Dimension, ...] = ()
    glossary: tuple[GlossaryTerm, ...] = ()
    ambiguous_terms: tuple[str, ...] = ()
    clarification_policy: ClarificationPolicy | None = None
    golden_tests: tuple[GoldenTest, ...] = ()

    @model_validator(mode="after")
    def _unique_ids(self) -> SemanticModel:
        for name in ("entities", "joins", "calendars", "metrics", "dimensions", "golden_tests"):
            ids = [x.id for x in getattr(self, name)]
            dup = sorted({i for i in ids if ids.count(i) > 1})
            if dup:
                raise ValueError(f"duplicate {name} ids: {dup}")
        clash = {m.id for m in self.metrics} & {d.id for d in self.dimensions}
        if clash:
            raise ValueError(f"ids used for both a metric and a dimension: {sorted(clash)}")
        return self

    # -- lookups ----------------------------------------------------------------------

    def metric(self, metric_id: str) -> Metric | None:
        return next((m for m in self.metrics if m.id == metric_id), None)

    def dimension(self, dim_id: str) -> Dimension | None:
        return next((d for d in self.dimensions if d.id == dim_id), None)

    def entity(self, entity_id: str) -> Entity | None:
        return next((e for e in self.entities if e.id == entity_id), None)

    def calendar(self, cal_id: str | None) -> Calendar:
        if cal_id is not None:
            cal = next((c for c in self.calendars if c.id == cal_id), None)
            if cal is not None:
                return cal
        return self.calendars[0] if self.calendars else Calendar(id="default")


#: Descriptive fields that do not change what a metric computes. They are left out of the
#: versioned definition (and its hash), so annotating a metric never needs a version bump and
#: stores recorded before the field existed keep their hashes (ADR-057).
ANNOTATION_FIELDS: tuple[str, ...] = ("tax_treatment",)


#: Fields added after definitions were first recorded: left out while empty, so existing
#: metrics keep their hashes and only metrics that use the field record it.
ADDED_FIELDS: tuple[str, ...] = ("preferred_by",)


def versioned_definition(metric: Metric) -> dict[str, Any]:
    """The definition that is versioned and hashed for ``metric`` (IF-STORE metric_versions)."""
    d = metric.model_dump(mode="json")
    for f in ANNOTATION_FIELDS:
        d.pop(f, None)
    for f in ADDED_FIELDS:
        if not d.get(f):
            d.pop(f, None)
    return d
