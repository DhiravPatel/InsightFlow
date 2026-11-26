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

MetricType = Literal["sum", "count", "count_distinct", "avg", "min", "max", "ratio", "derived"]
Unit = Literal["currency", "count", "percent", "ratio", "duration", "quantity"]
_DURATION_RE = re.compile(r"P(?=\d|T\d)(\d+D)?(T(?=\d)(\d+H)?(\d+M)?(\d+S)?)?")
ATOMIC_TYPES = frozenset({"sum", "count", "count_distinct", "avg", "min", "max"})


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
    filters: tuple[str, ...] = ()
    time: TimeBinding | None = None
    calendar: str | None = Field(default=None, pattern=ID)
    unit: Unit
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    direction: Literal["up_good", "down_good", "neutral"] = "neutral"
    additive: bool | None = None
    plausible_range: PlausibleRange | None = None
    persona_default: tuple[Persona, ...] = ()
    certified: bool = False
    version: int = Field(default=1, ge=1)
    visibility: Literal["scoped", "company_aggregate_allowed"] = "scoped"
    peer_benchmark: Literal["none", "anonymized"] = "none"
    #: ISO-8601 duration, e.g. PT2H or P1D (ACC-M13).
    freshness_sla: str | None = None
    golden_tests: tuple[str, ...] = ()
    #: People key for small-cell suppression (OH-07), e.g. employees.employee_id.
    privacy_key: str | None = Field(default=None, pattern=COLREF)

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
            if t in ("sum", "avg", "min", "max") and not self.expression:
                raise ValueError(f"metric {self.id}: {t} needs an expression")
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
    values_alias: dict[str, str] = Field(default_factory=dict)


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


class SemanticModel(_Strict):
    semantic_model: ModelHeader
    entities: tuple[Entity, ...] = ()
    joins: tuple[Join, ...] = ()
    calendars: tuple[Calendar, ...] = ()
    metrics: tuple[Metric, ...] = ()
    dimensions: tuple[Dimension, ...] = ()
    glossary: tuple[GlossaryTerm, ...] = ()
    ambiguous_terms: tuple[str, ...] = ()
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
