"""MetricQuery -> dialect SQL (IF-SYS-034).

Plan for one ``MetricQuery``:

* requested metrics are expanded into *atomic* metrics (sum, count, count_distinct, avg, min,
  max); ratio and derived metrics are computed from their components at the requested grain
  (ACC-M23: SUM(num)/SUM(den), never an average of row ratios);
* each atomic metric becomes one aggregate ``SELECT`` over its base entity, joined along the
  join graph to the entities its dimensions/filters need, with the metric's owner filters,
  the query filters and the time window in ``WHERE``. A join path that would fan out the base
  rows is refused for fan-out-sensitive aggregates (ACC-M08);
* with one atomic metric the query is that ``SELECT``; otherwise each is a CTE and they are
  combined over the union of their dimension keys with null-safe joins, so a member present in
  one metric but not another is kept (totals reconcile);
* every user value is a named bound parameter; identifiers are always quoted;
* ordering is explicit, then by dimension key / period ascending, ``NULLS LAST`` (ACC-M21).

The resulting SQL goes through the safety gateway, which seals it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlglot import exp

from insightflow.catalog.connectors.base import CompiledQuery, Dialect, LogicalType, OutputColumn
from insightflow.compile import gateway
from insightflow.compile.dialects import (
    bucket,
    duration,
    float_type,
    period_logical_type,
    render,
    shift_days,
)
from insightflow.compile.timeres import Window, resolve_range
from insightflow.errors import CompileError
from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import Filter, MetricQuery, TypedLiteral
from insightflow.semantic.calendar import is_retail, retail_bounds
from insightflow.semantic.expressions import parse_column_ref
from insightflow.semantic.joins import JoinPath, JoinStep
from insightflow.semantic.lint import ResolvedMetric, ResolvedModel
from insightflow.semantic.model import QUANTILE_TYPES, Dimension

COMPILER_VERSION = "metric-compiler/1"
_FANOUT_SAFE = frozenset({"count_distinct", "min", "max"})
_LITERAL_FOR_DIM: dict[str, frozenset[str]] = {
    "string": frozenset({"string"}),
    "integer": frozenset({"integer"}),
    "decimal": frozenset({"decimal", "integer"}),
    "boolean": frozenset({"boolean"}),
    "date": frozenset({"date", "timestamp"}),
}


@dataclass(frozen=True, slots=True)
class CompileOptions:
    dialect: Dialect
    timezone: str
    now: datetime
    #: (metric_id, version) pairs with an approval record (ADR-004).
    approved: frozenset[tuple[str, int]] = frozenset()
    max_rows: int = 10_000
    #: Row scope from the policy engine: (dimension id, allowed key values). Injected into
    #: every atomic SELECT on the dimension's key column (OH-02). Empty = unscoped.
    row_filters: tuple[tuple[str, tuple[Any, ...]], ...] = ()


@dataclass(slots=True)
class _Params:
    values: dict[str, Any] = field(default_factory=dict)

    def bind(self, value: Any) -> exp.Placeholder:
        name = f"p{len(self.values) + 1}"
        self.values[name] = value
        return exp.Placeholder(this=name)


def _q(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


def _col(entity: str, column: str) -> exp.Column:
    return exp.Column(this=_q(column), table=_q(entity))


def _table(physical: str, alias: str) -> exp.Table:
    parts = physical.split(".")
    tbl = exp.Table(this=_q(parts[-1]), db=_q(parts[0]) if len(parts) == 2 else None)
    return tbl.as_(_q(alias)) if alias else tbl  # type: ignore[return-value]


def _requote(ast: exp.Expr) -> exp.Expr:
    """Owner expressions reference <entity>.<column>; quote both parts."""

    def fix(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and node.table:
            return _col(node.table, node.name)
        return node

    return ast.copy().transform(fix)


class _MetricCompiler:
    def __init__(
        self, model: ResolvedModel, q: MetricQuery, opts: CompileOptions, node_id: str | None
    ):
        self.rm = model
        self.m = model.model
        self.q = q
        self.opts = opts
        self.node_id = node_id
        self.params = _Params()
        self.warnings: list[str] = []
        self.assumptions: list[str] = []
        self.tables: set[str] = set()
        self.uses_unreviewed = False
        self.privacy_atoms: set[str] = set()
        self.cell_cols: dict[str, list[str]] = {}
        self.window_bounds: tuple[str, str] | None = None

    # -- validation -------------------------------------------------------------------

    def _metric(self, mid: str) -> ResolvedMetric:
        r = self.rm.metrics.get(mid)
        if r is None:
            raise CompileError(f"unknown metric {mid!r}", code="IF-COMPILE-UNKNOWN-METRIC")
        return r

    def _dimension(self, did: str) -> Dimension:
        d = self.m.dimension(did)
        if d is None:
            raise CompileError(f"unknown dimension {did!r}", code="IF-COMPILE-UNKNOWN-DIMENSION")
        return d

    def _atoms(self, mid: str, seen: tuple[str, ...] = ()) -> list[str]:
        if mid in seen:
            raise CompileError(f"metric cycle at {mid!r}", code="IF-COMPILE-INVALID")
        r = self._metric(mid)
        if r.atomic:
            return [mid]
        out: list[str] = []
        for c in r.components:
            for a in self._atoms(c, (*seen, mid)):
                if a not in out:
                    out.append(a)
        return out

    def _all_components(self, mid: str) -> set[str]:
        r = self._metric(mid)
        out = {mid}
        for c in r.components:
            out |= self._all_components(c)
        return out

    # -- pieces -----------------------------------------------------------------------

    def _retail_bucket(self, tcol: exp.Expr, window: Window | None, cal: Any, mt: Any) -> exp.Expr:
        """NF-04: retail periods have no SQL date function, so the bucket is a CASE over the
        period boundaries inside the window (portable across dialects). The CASE is ordered
        (``WHEN t < end_1 THEN p1 ... WHEN t < end_n THEN pn``), so periods can
        never overlap and every row the time filter kept lands in exactly one period.

        * TIMESTAMP columns: each boundary is converted to the column's zone, exactly like the
          time filter, so a row is in the period that contains its instant.
        * DATE columns: a date is a calendar day with no zone, so it is compared with the
          period's own dates, as the Gregorian ``bucket`` does (no zone shift). A day the
          time filter widened in at an edge (a partial day in the column's zone) gets the
          label of the neighbouring period it belongs to, never a wrong one.

        The label is the period's first day in the asker's calendar."""
        if window is None:
            raise CompileError("a retail-calendar grain needs a time range", code="IF-COMPILE-TIME")
        grain = self.q.time.grain if self.q.time else "month"
        bounds = _retail_bounds(grain, window.start, window.end, cal)
        ifs = []
        is_date = mt.time.type == "date"
        if is_date:
            first = bounds[0][0]
            prev = _retail_bounds(grain, first - timedelta(days=1), first, cal)[0][0]
            cond = exp.LT(this=tcol.copy(), expression=self.params.bind(first.date()))
            ifs.append(exp.If(this=cond, true=self.params.bind(prev.date())))
        for b0, b1 in bounds:
            hi: Any = (
                b1.date()
                if is_date
                else Window(b1, b1, window.tz, "").to_zone(mt.time.timezone).end
            )
            cond = exp.LT(this=tcol.copy(), expression=self.params.bind(hi))
            ifs.append(exp.If(this=cond, true=self.params.bind(b0.date())))
        last = self.params.bind(bounds[-1][1].date())  # only a widened DATE edge reaches it
        note = f"time buckets are {cal.retail_pattern} retail periods (calendar {cal.id})"
        if note not in self.assumptions:
            self.assumptions.append(note)
        return exp.Case(ifs=ifs, default=last)

    def _window(self) -> Window | None:
        t = self.q.time
        if t is None or t.range is None:
            self.assumptions.append("no time filter: all available history")
            return None
        first = self._metric(self.q.metrics[0]).metric
        cal = self.m.calendar(t.calendar or first.calendar)
        w = resolve_range(t.range, now=self.opts.now, tz=self.opts.timezone, cal=cal)
        self.assumptions.append(f"time window: {w.label}")
        self.window_bounds = (w.start.isoformat(sep=" "), w.end.isoformat(sep=" "))
        return w

    def _literal(self, lit: TypedLiteral) -> exp.Expr:
        return self.params.bind(lit.value)

    def _dim_predicate(self, f: Filter, column: exp.Expr, dim_type: str) -> exp.Expr:
        allowed = _LITERAL_FOR_DIM.get(dim_type, frozenset())
        for v in f.values:
            if v.type not in allowed:
                raise CompileError(
                    f"filter on {f.field.id!r} ({dim_type}) got a {v.type} value",
                    code="IF-COMPILE-TYPE",
                )
        if f.op in ("ne", "not_in"):
            # ACC-M14: SQL comparison drops blanks; say so rather than surprise the reader.
            note = f"rows with a blank {f.field.id} are not counted by the exclusion"
            if note not in self.assumptions:
                self.assumptions.append(note)
        return self._predicate(f, column)

    def _predicate(self, f: Filter, column: exp.Expr) -> exp.Expr:
        op, vals = f.op, f.values
        c = column.copy()
        if op == "is_null":
            return exp.Is(this=c, expression=exp.Null())
        if op == "not_null":
            return exp.Not(this=exp.Is(this=c, expression=exp.Null()))
        if op in ("in", "not_in"):
            node: exp.Expr = exp.In(this=c, expressions=[self._literal(v) for v in vals])
            return exp.Not(this=node) if op == "not_in" else node
        if op == "between":
            return exp.Between(this=c, low=self._literal(vals[0]), high=self._literal(vals[1]))
        if op == "starts_with":
            raw = str(vals[0].value)
            escaped = raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            return exp.Escape(
                this=exp.Like(this=c, expression=self.params.bind(escaped + "%")),
                expression=exp.Literal.string("\\"),
            )
        cls = {
            "eq": exp.EQ,
            "ne": exp.NEQ,
            "gt": exp.GT,
            "gte": exp.GTE,
            "lt": exp.LT,
            "lte": exp.LTE,
        }[op]
        return cls(this=c, expression=self._literal(vals[0]))

    def _join_tree(
        self,
        base: str,
        targets: set[str],
        metric_id: str,
        fanout_safe: bool,
        allocations: tuple[Any, ...] = (),
    ) -> list[JoinStep]:
        """Join steps from ``base``. A fan-out is allowed only for fan-out-safe aggregates, or
        through exactly one declared allocation step (recorded in ``self.alloc``)."""
        steps: list[JoinStep] = []
        reached: dict[str, JoinStep] = {}
        self.alloc: tuple[Any, JoinStep] | None = None
        by_target = {a[0]: a for a in allocations}
        for target in sorted(targets - {base}):
            path = self.rm.graph.path(base, target)
            if path is None:
                raise CompileError(
                    f"no join path from {base} to {target} for metric {metric_id!r}",
                    code="IF-COMPILE-NO-JOIN-PATH",
                )
            if path.fanout and not fanout_safe and by_target:
                # Route through a declared allocation target: one fan-out step into it, then
                # only many-to-one steps to the dimension's entity.
                for a_to in sorted(by_target):
                    p1 = self.rm.graph.path(base, a_to)
                    p2 = self.rm.graph.path(a_to, target)
                    if (
                        p1 is not None
                        and p2 is not None
                        and sum(st.fanout for st in p1.steps) == 1
                        and p1.steps[-1].fanout
                        and not p2.fanout
                    ):
                        path = JoinPath((*p1.steps, *p2.steps))
                        break
            fan = [st for st in path.steps if st.fanout]
            if path.fanout and not fanout_safe and len(fan) == 1 and fan[0].to_entity in by_target:
                chosen = (by_target[fan[0].to_entity], fan[0])
                if self.alloc is not None and self.alloc[1] != fan[0]:
                    raise CompileError(
                        f"breaking {metric_id!r} down needs two different allocations "
                        f"({self.alloc[0][0]} and {fan[0].to_entity}); not allowed (ACC-M08)",
                        code="IF-COMPILE-FANOUT",
                    )
                self.alloc = chosen
            elif path.fanout and not fanout_safe:
                raise CompileError(
                    f"breaking {metric_id!r} down by {target} would count {base} rows more than "
                    f"once (joins {[s.join_id for s in path.steps]}); not allowed (ACC-M08)",
                    code="IF-COMPILE-FANOUT",
                )
            for s in path.steps:
                prev = reached.get(s.to_entity)
                if prev is None:
                    reached[s.to_entity] = s
                    steps.append(s)
                elif (prev.join_id, prev.from_entity) != (s.join_id, s.from_entity):
                    raise CompileError(
                        f"ambiguous join paths to {s.to_entity}", code="IF-COMPILE-AMBIGUOUS-JOIN"
                    )
            for jid in path.unreviewed:
                self.uses_unreviewed = True
                msg = f"uses unreviewed join {jid!r}"
                if msg not in self.warnings:
                    self.warnings.append(msg)
        return steps

    def _atomic_select(
        self,
        r: ResolvedMetric,
        dims: list[Dimension],
        window: Window | None,
        dim_filters: list[tuple[Filter, Dimension]],
        out_name: str,
    ) -> exp.Select:
        mt = r.metric
        base = r.base_entity
        assert base is not None
        needed = set(r.entities)
        dim_cols = [
            (
                d,
                parse_column_ref(d.column, where=d.id),
                parse_column_ref(d.key, where=d.id) if d.key else None,
            )
            for d in dims
        ]
        for _, col, _key in dim_cols:
            needed.add(col.entity)
        filter_cols = [(f, d, parse_column_ref(d.column, where=d.id)) for f, d in dim_filters]
        for _, _, col in filter_cols:
            needed.add(col.entity)
        scope_cols = self._scope_columns(base, mt.id)
        for col, _values in scope_cols:
            needed.add(col.entity)
        privacy = (
            parse_column_ref(mt.privacy_key, where=mt.id)
            if mt.privacy_key
            and (dims or (self.q.time is not None and self.q.time.grain != "none"))
            else None
        )
        if privacy is not None:
            needed.add(privacy.entity)
        pe = mt.per_entity
        if pe is not None and privacy is not None:
            raise CompileError(
                f"metric {mt.id!r}: small-cell counts are not available for per-entity metrics",
                code="IF-COMPILE-UNSUPPORTED",
            )
        # per_entity takes MAX / COUNT DISTINCT once per entity, so fan-out cannot double count.
        steps = self._join_tree(
            base, needed, mt.id, mt.type in _FANOUT_SAFE or pe is not None, r.allocations
        )
        alloc = self.alloc
        shift = mt.time_shift_days or 0

        ent = self.m.entity(base)
        assert ent is not None
        self.tables.add(ent.table.lower())
        sel = exp.select().from_(_table(ent.table, base))
        for s in steps:
            target = self.m.entity(s.to_entity)
            assert target is not None
            self.tables.add(target.table.lower())
            sel = sel.join(
                _table(target.table, s.to_entity),
                on=exp.EQ(
                    this=_col(s.from_entity, s.from_column),
                    expression=_col(s.to_entity, s.to_column),
                ),
                join_type="left",
            )

        alloc_conds: list[exp.Expr] = []
        if alloc is not None:
            (target, weight, share_filters, alloc_label), step = alloc
            tent = self.m.entity(target)
            assert tent is not None
            total = (
                exp.select(
                    exp.alias_(_col(target, step.to_column), _q("k")),
                    exp.alias_(exp.Sum(this=_col(target, weight.column)), _q("t")),
                )
                .from_(_table(tent.table, target))
                .group_by(_col(target, step.to_column))
            )
            if share_filters:
                total = total.where(exp.and_(*[_requote(f.ast) for f in share_filters]))
            sel = sel.join(
                exp.Subquery(this=total, alias=exp.TableAlias(this=_q("__w"))),
                on=exp.EQ(
                    this=_col("__w", "k"), expression=_col(step.from_entity, step.from_column)
                ),
                join_type="left",
            )
            alloc_conds = [_requote(f.ast) for f in share_filters]
            how = alloc_label or f"{target} rows, in proportion to {weight.column}"
            note = f"{mt.label} is split across {how}; the parts add up to the total"
            if note not in self.assumptions:
                self.assumptions.append(note)
            self._alloc_weight = (_col(target, weight.column), _col("__w", "t"))
        group: list[exp.Expr] = []
        projections: list[exp.Expr] = []
        if self.q.time is not None and self.q.time.grain != "none":
            if r.time_column is None or mt.time is None:
                raise CompileError(
                    f"metric {mt.id!r} has no time column for grain", code="IF-COMPILE-TIME"
                )
            cal = self.m.calendar(self.q.time.calendar or mt.calendar)
        if (
            self.q.time is not None
            and self.q.time.grain != "none"
            and r.snapshot is not None
            and mt.time is not None
        ):
            # Point-in-time state per period: the period list is a parameter table, and the
            # state is read as of each period's end (or start) through a non-equi join.
            periods = self._period_table(window, self.q.time.grain, cal, mt)
            # Joined below with the as-of conditions as ON (no unconditioned cross joins).
            self._periods = exp.Subquery(this=periods, alias=exp.TableAlias(this=_q("__p")))
            group.append(_col("__p", "period"))
            projections.append(exp.alias_(_col("__p", "period"), _q("period")))
        elif self.q.time is not None and self.q.time.grain != "none":
            assert r.time_column is not None
            assert mt.time is not None
            tcol_b: exp.Expr = _col(r.time_column.entity, r.time_column.column)
            if shift:  # last year's rows are labelled with this year's buckets
                tcol_b = shift_days(self.opts.dialect, tcol_b, shift)
            if is_retail(self.q.time.grain, cal):
                b = self._retail_bucket(tcol_b, window, cal, mt)
            else:
                b = bucket(
                    self.opts.dialect,
                    self.q.time.grain,
                    tcol_b,
                    week_start=cal.week_start,
                    fiscal_start_month=cal.fiscal_start_month,
                )
            group.append(b)
            projections.append(exp.alias_(b.copy(), _q("period")))
        for d, col, key in dim_cols:
            c = _col(col.entity, col.column)
            projections.append(exp.alias_(c, _q(d.id)))
            group.append(c.copy())
            if key is not None:
                k = _col(key.entity, key.column)
                projections.append(exp.alias_(k, _q(f"{d.id}__key")))
                group.append(k.copy())

        group_out = (
            ["period"] if self.q.time is not None and self.q.time.grain != "none" else []
        ) + [n for d, _c, kref in dim_cols for n in ((d.id, f"{d.id}__key") if kref else (d.id,))]
        windowed = self._quantile_windowed(r)
        if windowed:
            # Inner stage: one row per value, ranked within its group; nulls are not ranked.
            parts = [g.copy() for g in group]
            projections.append(exp.alias_(self._value(r), _q("__v")))
            projections.append(
                exp.alias_(
                    exp.Window(
                        this=exp.RowNumber(),
                        partition_by=parts,
                        order=exp.Order(expressions=[exp.Ordered(this=self._value(r))]),
                    ),
                    _q("__rn"),
                )
            )
            projections.append(
                exp.alias_(
                    exp.Window(
                        this=exp.Count(this=exp.Star()), partition_by=[g.copy() for g in group]
                    ),
                    _q("__n"),
                )
            )
        elif pe is None:
            agg = self._aggregate(r)
            if alloc is not None:
                wcol, wtot = self._alloc_weight
                assert r.expression is not None
                share = exp.Div(
                    this=exp.Mul(
                        this=exp.Paren(this=_requote(r.expression.ast)), expression=wcol.copy()
                    ),
                    expression=exp.Nullif(this=wtot.copy(), expression=exp.Literal.number(0)),
                )
                agg = exp.Sum(this=share)
            projections.append(exp.alias_(agg, _q(out_name)))
        else:
            for i, ek in enumerate(r.entity_keys):
                kc = _col(ek.entity, ek.column)
                projections.append(exp.alias_(kc, _q(f"__e{i}")))
                group.append(kc.copy())
            if pe.per_day:
                assert r.time_column is not None
                day = bucket(
                    self.opts.dialect,
                    "day",
                    _col(r.time_column.entity, r.time_column.column),
                    week_start="monday",
                    fiscal_start_month=1,
                )
                projections.append(exp.alias_(day, _q("__eday")))
                group.append(day.copy())
            if mt.type == "sum":
                assert r.expression is not None
                projections.append(exp.alias_(exp.Max(this=_requote(r.expression.ast)), _q("__v")))
            elif r.having is not None:
                n = exp.Count(
                    this=exp.Distinct(expressions=[_col(r.having.entity, r.having.column)])
                )
                projections.append(exp.alias_(n, _q("__n")))
        if privacy is not None and windowed:
            projections.append(exp.alias_(_col(privacy.entity, privacy.column), _q("__pk")))
            self.privacy_atoms.add(mt.id)
        elif privacy is not None:
            # OH-07: people behind each cell, used by the executor for small-cell suppression.
            n = exp.Count(this=exp.Distinct(expressions=[_col(privacy.entity, privacy.column)]))
            projections.append(exp.alias_(n, _q(f"{out_name}__n")))
            self.privacy_atoms.add(mt.id)
        sel = sel.select(*projections)

        conds: list[exp.Expr] = [_requote(f.ast) for f in r.filters] + alloc_conds
        for col, values in scope_cols:
            if not values:
                conds.append(exp.false())
            else:
                conds.append(
                    exp.In(
                        this=_col(col.entity, col.column),
                        expressions=[self.params.bind(v) for v in values],
                    )
                )
        for f, d, col in filter_cols:
            conds.append(self._dim_predicate(f, _col(col.entity, col.column), d.type))
        if r.snapshot is not None:
            per_period = self.q.time is not None and self.q.time.grain != "none"
            snap = self._snapshot_conds(r, window, per_period=per_period)
            if per_period:
                sel = sel.join(self._periods, on=exp.and_(*snap), join_type="inner")
            else:
                conds.extend(snap)
        elif window is not None:
            if r.time_column is None or mt.time is None:
                raise CompileError(
                    f"metric {mt.id!r} has no time column; cannot apply a time range",
                    code="IF-COMPILE-TIME",
                )
            w = window.to_zone(mt.time.timezone)
            tcol = _col(r.time_column.entity, r.time_column.column)
            lo: Any
            hi: Any
            if mt.time.type == "date":
                lo, hi = w.as_dates()
            else:
                lo, hi = w.start, w.end
            if shift:
                lo, hi = lo - timedelta(days=shift), hi - timedelta(days=shift)
                note = f"{mt.id}: the same period {shift} days earlier (same weekday last year)"
                if note not in self.assumptions:
                    self.assumptions.append(note)
            conds.append(exp.GTE(this=tcol, expression=self.params.bind(lo)))
            conds.append(exp.LT(this=tcol.copy(), expression=self.params.bind(hi)))
            if mt.time.timezone != window.tz:
                note = f"{mt.id}: window converted to the column's timezone {mt.time.timezone}"
                if note not in self.assumptions:
                    self.assumptions.append(note)
        if mt.cohort is not None:
            if window is None or r.cohort_column is None:
                raise CompileError(
                    f"metric {mt.id!r} compares a fixed set of entities and needs a time range",
                    code="IF-COMPILE-TIME",
                )
            cutoff = _months_before(window.start.date(), mt.cohort.months_before_window)
            conds.append(
                exp.LTE(
                    this=_col(r.cohort_column.entity, r.cohort_column.column),
                    expression=self.params.bind(cutoff),
                )
            )
            note = (
                f"{mt.id} counts only entities with {r.cohort_column.column} on or before "
                f"{cutoff.isoformat()} ({mt.cohort.months_before_window} months before the period)"
            )
            if note not in self.assumptions:
                self.assumptions.append(note)
        if r.filters:
            self.assumptions.append(
                f"{mt.id} applies its definition filters: " + "; ".join(f.text for f in r.filters)
            )
        if mt.type in QUANTILE_TYPES:
            # Quantiles ignore NULLs; filtering them also keeps the small-cell people count to
            # the rows that make up the value (OH-07) and keeps them out of the ranking.
            conds.append(exp.Not(this=exp.Is(this=self._value(r), expression=exp.Null())))
        if conds:
            sel = sel.where(exp.and_(*conds))
        if windowed:
            outer = exp.select(*[exp.alias_(_col("e", n), _q(n)) for n in group_out])
            outer = outer.select(exp.alias_(self._aggregate(r), _q(out_name)))
            if privacy is not None:
                pk = exp.Count(this=exp.Distinct(expressions=[_col("e", "__pk")]))
                outer = outer.select(exp.alias_(pk, _q(f"{out_name}__n")))
            outer = outer.from_(exp.Subquery(this=sel, alias=exp.TableAlias(this=_q("e"))))
            if group_out:
                outer = outer.group_by(*[_col("e", n) for n in group_out])
            return outer
        if group:
            sel = sel.group_by(*group)
        if pe is None:
            return sel
        outer = exp.select(*[exp.alias_(_col("e", n), _q(n)) for n in group_out])
        outer = outer.select(exp.alias_(self._aggregate(r), _q(out_name)))
        outer = outer.from_(exp.Subquery(this=sel, alias=exp.TableAlias(this=_q("e"))))
        if group_out:
            outer = outer.group_by(*[_col("e", n) for n in group_out])
        return outer

    def _scope_columns(self, base: str, metric_id: str) -> list[tuple[Any, tuple[Any, ...]]]:
        """Resolve policy row filters to key columns reachable from ``base`` without fan-out.

        Fails closed (IF-POLICY-UNSCOPABLE) when a scope cannot be applied to this metric.
        """
        out = []
        for dim_id, values in self.opts.row_filters:
            d = self.m.dimension(dim_id)
            if d is None:
                raise CompileError(
                    f"row scope references unknown dimension {dim_id!r}",
                    code="IF-POLICY-UNSCOPABLE",
                )
            # The dimension itself, then declared aliases carrying the same member values
            # (e.g. a visitor's state for session metrics, ship state for orders).
            chosen = None
            for cand in (d, *(self.m.dimension(a) for a in d.scope_aliases)):
                if cand is None:
                    continue
                col = parse_column_ref(cand.key or cand.column, where=cand.id)
                path = self.rm.graph.path(base, col.entity)
                if path is not None and not path.fanout:
                    chosen = col
                    if cand is not d:
                        note = f"organization scope applied through {cand.label or cand.id}"
                        if note not in self.assumptions:
                            self.assumptions.append(note)
                    break
            if chosen is None:
                raise CompileError(
                    f"row scope on {dim_id!r} cannot be applied to metric {metric_id!r}",
                    code="IF-POLICY-UNSCOPABLE",
                )
            out.append((chosen, values))
        if self.opts.row_filters:
            note = "results are limited to your organization scope"
            if note not in self.assumptions:
                self.assumptions.append(note)
        return out

    def _period_table(self, window: Window | None, grain: str, cal: Any, mt: Any) -> exp.Expr:
        """``SELECT :start AS period, :as_of AS __as_of UNION ALL ...`` for each period of the
        window (labels equal the ``bucket`` labels of flow metrics, so ratios line up)."""
        if window is None:
            raise CompileError(
                f"{mt.label}: a trend of a point-in-time value needs a time range",
                code="IF-COMPILE-TIME",
            )
        tz = mt.time.timezone
        w = window.to_zone(tz)
        now = self.opts.now.astimezone(ZoneInfo(tz)).replace(tzinfo=None)
        at_start = mt.snapshot.at == "start"
        parts: list[exp.Expr] = []
        # (label, start, end): retail periods are found in the asker's calendar, like the
        # flow-metric buckets, and only their instants are converted to the column's zone.
        periods: list[tuple[Any, datetime, datetime]]
        if is_retail(grain, cal):
            periods = []
            for b0, b1 in _retail_bounds(grain, window.start, window.end, cal):
                z = Window(b0, b1, window.tz, "").to_zone(tz)
                periods.append((b0.date(), z.start, z.end))
        else:
            periods = [
                (b0.date(), b0, b1)
                for b0, b1 in _period_bounds(
                    grain, w.start, w.end, cal.week_start, cal.fiscal_start_month
                )
            ]
        for label, b0, b1 in periods:
            if b0 > now:
                break  # no state for periods that have not started
            as_of = max(b0, w.start) if at_start else min(b1, w.end, now)
            parts.append(
                exp.select(
                    exp.alias_(self.params.bind(label), _q("period")),
                    exp.alias_(self.params.bind(as_of), _q("__as_of")),
                )
            )
        if not parts:
            raise CompileError(f"{mt.label}: the period has no buckets", code="IF-COMPILE-TIME")
        if len(parts) > 400:
            raise CompileError(
                f"{mt.label}: too many periods for a point-in-time trend ({len(parts)})",
                code="IF-COMPILE-LIMIT",
            )
        out = parts[0]
        for p in parts[1:]:
            out = exp.union(out, p, distinct=False)
        note = (
            f"{mt.label} is the state at the {'start' if at_start else 'end'} of each period "
            "(the current period: as of now)"
        )
        if note not in self.assumptions:
            self.assumptions.append(note)
        return out

    def _snapshot_conds(
        self, r: ResolvedMetric, window: Window | None, *, per_period: bool = False
    ) -> list[exp.Expr]:
        """State as of the end of the window (or now): interval rows alive at that instant,
        or the latest snapshot taken before it. ``per_period``: as of each ``__p`` row."""
        assert r.snapshot is not None
        assert r.metric.time is not None
        if per_period:
            ref: exp.Expr = _col("__p", "__as_of")
            vf, vt, sd = r.snapshot
            if vf is not None:
                out_p: list[exp.Expr] = [exp.LTE(this=_col(vf.entity, vf.column), expression=ref)]
                if vt is not None:
                    c = _col(vt.entity, vt.column)
                    out_p.append(
                        exp.Or(
                            this=exp.Is(this=c, expression=exp.Null()),
                            expression=exp.GT(this=c.copy(), expression=ref.copy()),
                        )
                    )
                return out_p
            assert sd is not None
            ent = self.m.entity(sd.entity)
            assert ent is not None
            latest = (
                exp.select(exp.Max(this=_col("__s", sd.column)))
                .from_(_table(ent.table, "__s"))
                .where(exp.LTE(this=_col("__s", sd.column), expression=ref.copy()))
            )
            self.tables.add(ent.table.lower())
            return [exp.EQ(this=_col(sd.entity, sd.column), expression=exp.Subquery(this=latest))]
        tz = r.metric.time.timezone
        at_start = r.metric.snapshot is not None and r.metric.snapshot.at == "start"
        as_of = (
            (window.to_zone(tz).start if at_start else window.to_zone(tz).end)
            if window is not None
            else self.opts.now.astimezone(ZoneInfo(tz)).replace(tzinfo=None)
        )
        if window is not None and as_of > self.opts.now.astimezone(ZoneInfo(tz)).replace(
            tzinfo=None
        ):
            as_of = self.opts.now.astimezone(ZoneInfo(tz)).replace(tzinfo=None)  # not the future
        if hasattr(as_of, "tzinfo") and as_of.tzinfo is not None:
            as_of = as_of.replace(tzinfo=None)
        vf, vt, sd = r.snapshot
        note = f"{r.metric.label} is the state as of {as_of.isoformat(sep=' ', timespec='minutes')}"
        if note not in self.assumptions:
            self.assumptions.append(note)
        if vf is not None:
            out: list[exp.Expr] = [
                exp.LTE(this=_col(vf.entity, vf.column), expression=self.params.bind(as_of))
            ]
            if vt is not None:
                c = _col(vt.entity, vt.column)
                out.append(
                    exp.Or(
                        this=exp.Is(this=c, expression=exp.Null()),
                        expression=exp.GT(this=c.copy(), expression=self.params.bind(as_of)),
                    )
                )
            return out
        assert sd is not None
        ent = self.m.entity(sd.entity)
        assert ent is not None
        latest = (
            exp.select(exp.Max(this=_col("__s", sd.column)))
            .from_(_table(ent.table, "__s"))
            .where(exp.LTE(this=_col("__s", sd.column), expression=self.params.bind(as_of)))
        )
        self.tables.add(ent.table.lower())
        return [exp.EQ(this=_col(sd.entity, sd.column), expression=exp.Subquery(this=latest))]

    def _value(self, r: ResolvedMetric) -> exp.Expr:
        """The per-row value a valued metric aggregates (its expression, or its duration)."""
        if r.duration is not None and r.metric.duration is not None:
            a, b = r.duration
            return duration(
                self.opts.dialect,
                _col(a.entity, a.column),
                _col(b.entity, b.column),
                r.metric.duration.unit,
            )
        assert r.expression is not None
        return _requote(r.expression.ast)

    def _quantile_windowed(self, r: ResolvedMetric) -> bool:
        """SQLite and MySQL have no percentile aggregate: rank the values in a window and
        interpolate in an outer stage (``e``)."""
        return r.metric.type in QUANTILE_TYPES and self.opts.dialect in ("sqlite", "mysql")

    def _quantile(self, r: ResolvedMetric) -> exp.Expr:
        """Continuous percentile (linear interpolation between the two nearest ranks), the
        PERCENTILE_CONT definition, on every dialect."""
        p = 0.5 if r.metric.type == "median" else float(r.metric.percentile or 0.5)
        if not self._quantile_windowed(r):
            return exp.WithinGroup(
                this=exp.PercentileCont(this=exp.Literal.number(repr(p))),
                expression=exp.Order(expressions=[exp.Ordered(this=self._value(r))]),
            )
        # Outer stage over e(__v, __rn, __n): rank lo = floor(p * (n - 1)) + 1.
        pos = exp.Mul(
            this=exp.Literal.number(repr(p)),
            expression=exp.Paren(
                this=exp.Sub(this=_col("e", "__n"), expression=exp.Literal.number(1))
            ),
        )
        floor: exp.Expr = (
            exp.Cast(this=pos.copy(), to=exp.DataType.build("INTEGER"))  # pos >= 0: truncation
            if self.opts.dialect == "sqlite"
            else exp.Floor(this=pos.copy())
        )
        lo = exp.Add(this=floor.copy(), expression=exp.Literal.number(1))

        def at(rank: exp.Expr, value: exp.Expr) -> exp.Expr:
            return exp.Max(
                this=exp.Case(
                    ifs=[exp.If(this=exp.EQ(this=_col("e", "__rn"), expression=rank), true=value)]
                )
            )

        v_lo = at(lo.copy(), _col("e", "__v"))
        v_hi = at(exp.Add(this=lo.copy(), expression=exp.Literal.number(1)), _col("e", "__v"))
        frac = at(lo.copy(), exp.Sub(this=pos.copy(), expression=floor.copy()))
        step = exp.Mul(
            this=frac, expression=exp.Paren(this=exp.Sub(this=v_hi, expression=v_lo.copy()))
        )
        return exp.Add(
            this=v_lo, expression=exp.Coalesce(this=step, expressions=[exp.Literal.number(0)])
        )

    def _aggregate(self, r: ResolvedMetric) -> exp.Expr:
        t = r.metric.type
        if t in QUANTILE_TYPES:
            return self._quantile(r)
        if r.duration is not None and r.metric.duration is not None:
            a, b = r.duration
            span = duration(
                self.opts.dialect,
                _col(a.entity, a.column),
                _col(b.entity, b.column),
                r.metric.duration.unit,
            )
            return {"sum": exp.Sum, "avg": exp.Avg, "min": exp.Min, "max": exp.Max}[t](this=span)
        pe = r.metric.per_entity
        if pe is not None:  # outer stage over the per-entity subquery "e"
            if t == "sum":
                return exp.Sum(this=_col("e", "__v"))
            if r.having is None:
                return exp.Count(this=exp.Star())
            # Entities below the threshold count 0, so a group with none still reports 0.
            hit = exp.Case(
                ifs=[
                    exp.If(
                        this=exp.GTE(
                            this=_col("e", "__n"), expression=self.params.bind(pe.having_min)
                        ),
                        true=exp.Literal.number(1),
                    )
                ],
                default=exp.Literal.number(0),
            )
            return exp.Coalesce(this=exp.Sum(this=hit), expressions=[exp.Literal.number(0)])
        expr = _requote(r.expression.ast) if r.expression is not None else None
        if t == "count":
            return exp.Count(this=expr if expr is not None else exp.Star())
        if t == "count_distinct":
            target = _col(r.distinct_key.entity, r.distinct_key.column) if r.distinct_key else expr
            return exp.Count(this=exp.Distinct(expressions=[target]))
        assert expr is not None
        return {"sum": exp.Sum, "avg": exp.Avg, "min": exp.Min, "max": exp.Max}[t](this=expr)

    def _metric_expr(self, mid: str, atom_col: Mapping[str, exp.Expr]) -> exp.Expr:
        r = self._metric(mid)
        if r.atomic:
            return atom_col[mid].copy()
        if r.metric.type == "ratio":
            num = self._metric_expr(r.components[0], atom_col)
            den = self._metric_expr(r.components[1], atom_col)
            return exp.Div(
                this=exp.Cast(this=num, to=float_type(self.opts.dialect)),
                expression=exp.Nullif(this=den, expression=exp.Literal.number(0)),
            )
        assert r.formula is not None

        def rewrite(node: exp.Expr) -> exp.Expr:
            # Post-order: rewrite children first (sqlglot's transform does not descend into
            # nodes it has just replaced, which would skip nested metric references).
            for key, value in list(node.args.items()):
                if isinstance(value, exp.Expr):
                    node.set(key, rewrite(value))
                elif isinstance(value, list):
                    node.set(key, [rewrite(v) if isinstance(v, exp.Expr) else v for v in value])
            if isinstance(node, exp.Column) and not node.table:
                inner = self._metric_expr(node.name, atom_col)
                comp = self._metric(node.name)
                if comp.atomic and comp.metric.additive:
                    # ADR-025: a group absent from an additive component means no activity,
                    # so "line_sales - return_amount" is not NULL for a store without returns.
                    inner = exp.Coalesce(this=inner, expressions=[exp.Literal.number(0)])
                return exp.Paren(this=inner)
            if isinstance(node, exp.Div):
                return exp.Div(
                    this=exp.Cast(this=node.this, to=float_type(self.opts.dialect)),
                    expression=exp.Nullif(this=node.expression, expression=exp.Literal.number(0)),
                )
            return node

        return rewrite(r.formula.ast.copy())

    # -- main -------------------------------------------------------------------------

    def compile(self) -> CompiledQuery:
        q = self.q
        k_path = False  # True when the result joins per-metric CTEs on the key set "k"
        requested = [self._metric(m) for m in q.metrics]
        dims = [self._dimension(d) for d in q.dimensions]
        dim_filters: list[tuple[Filter, Dimension]] = []
        metric_filters: list[Filter] = []
        for f in q.filters:
            if f.field.kind == "dimension":
                dim_filters.append((f, self._dimension(f.field.id)))
            elif f.field.kind == "metric":
                if f.field.id not in q.metrics:
                    raise CompileError(
                        f"metric filter on {f.field.id!r} which is not requested",
                        code="IF-COMPILE-INVALID",
                    )
                if any(v.type not in ("integer", "decimal") for v in f.values):
                    raise CompileError("metric filters need numeric values", code="IF-COMPILE-TYPE")
                metric_filters.append(f)
            else:
                raise CompileError(
                    "column filters are only valid in TableQuery", code="IF-COMPILE-UNSUPPORTED"
                )
        for o in q.order:
            if o.field.id not in (*q.metrics, *q.dimensions) and not (
                o.field.kind == "dimension" and o.field.id == "period"
            ):
                raise CompileError(
                    f"order by {o.field.id!r} which is not in the query", code="IF-COMPILE-INVALID"
                )
        if q.compare is not None:
            raise CompileError(
                "MetricQuery.compare is executed by the Compare node, not compiled "
                "into one statement",
                code="IF-COMPILE-UNSUPPORTED",
            )
        if q.limit is not None and q.limit > self.opts.max_rows:
            raise CompileError(
                f"limit {q.limit} exceeds max_result_rows {self.opts.max_rows}",
                code="IF-COMPILE-LIMIT",
            )

        atoms: list[str] = []
        for r in requested:
            for a in self._atoms(r.metric.id):
                if a not in atoms:
                    atoms.append(a)
        window = self._window()
        has_period = q.time is not None and q.time.grain != "none"
        dim_out: list[str] = (["period"] if has_period else []) + [
            name for d in dims for name in ((d.id, f"{d.id}__key") if d.key else (d.id,))
        ]

        single = len(atoms) == 1 and len(requested) == 1 and requested[0].atomic
        metric_out: dict[str, exp.Expr] = {}
        if single:
            sel = self._atomic_select(
                requested[0], dims, window, dim_filters, requested[0].metric.id
            )
            for f in metric_filters:
                sel = sel.having(self._predicate(f, self._aggregate(requested[0])))
            metric_out[requested[0].metric.id] = exp.column(requested[0].metric.id, quoted=True)
            if requested[0].metric.id in self.privacy_atoms:
                rid = requested[0].metric.id
                self.cell_cols[rid] = [f"{rid}__n"]
            final = sel
        else:
            ctes = {
                a: self._atomic_select(self._metric(a), dims, window, dim_filters, "m")
                for a in atoms
            }
            cte_alias = {a: f"a_{i + 1}" for i, a in enumerate(atoms)}
            atom_col = {a: _col(cte_alias[a], "m") for a in atoms}
            cte_list: list[tuple[str, exp.Expr]] = [(cte_alias[a], ctes[a]) for a in atoms]
            if dim_out:
                keys: exp.Expr | None = None
                for a in atoms:
                    part = exp.select(
                        *[exp.column(c, table=cte_alias[a], quoted=True) for c in dim_out]
                    ).from_(exp.Table(this=_q(cte_alias[a])))
                    keys = part if keys is None else exp.union(keys, part, distinct=True)
                assert keys is not None
                cte_list.append(("k", keys))
                k_path = True
                final = exp.select(*[exp.alias_(_col("k", c), _q(c)) for c in dim_out]).from_(
                    exp.Table(this=_q("k"))
                )
                for a in atoms:
                    on = exp.and_(
                        *[
                            exp.NullSafeEQ(this=_col("k", c), expression=_col(cte_alias[a], c))
                            for c in dim_out
                        ]
                    )
                    final = final.join(exp.Table(this=_q(cte_alias[a])), on=on, join_type="left")
            else:
                final = exp.select().from_(exp.Table(this=_q(cte_alias[atoms[0]])))
                for a in atoms[1:]:
                    final = final.join(exp.Table(this=_q(cte_alias[a])), join_type="cross")
            for name, body in cte_list:
                final = final.with_(name, as_=body)
            for r in requested:
                e = self._metric_expr(r.metric.id, atom_col)
                metric_out[r.metric.id] = e
                final = final.select(exp.alias_(e.copy(), _q(r.metric.id)))
                for a in self._atoms(r.metric.id):
                    if a in self.privacy_atoms:
                        name = f"{r.metric.id}__n__{a}"
                        final = final.select(exp.alias_(_col(cte_alias[a], "m__n"), _q(name)))
                        self.cell_cols.setdefault(r.metric.id, []).append(name)
            conds = [self._predicate(f, metric_out[f.field.id]) for f in metric_filters]
            if conds:
                final = final.where(exp.and_(*conds))

        # Ordering (ACC-M21): explicit keys, then period / dimension keys ascending. When the
        # result joins per-metric CTEs on the key set ``k``, dimension keys are ordered by
        # ``k.<column>``: a bare alias is ambiguous in MySQL because every CTE has that column.
        def sort_key(name: str) -> exp.Expr:
            return _col("k", name) if k_path and name in dim_out else _q(name)

        order: list[exp.Ordered] = []
        used: set[str] = set()
        for o in q.order:
            name = o.field.id
            used.add(name)
            order.append(exp.Ordered(this=sort_key(name), desc=o.dir == "desc", nulls_first=False))
        for c in dim_out:
            is_key = c.endswith("__key")
            base_name = c.removesuffix("__key")
            if c in used or (is_key and base_name in used):
                continue
            if not is_key and f"{c}__key" in dim_out:
                continue  # dimensions with a key tie-break on the key, not the display value
            order.append(exp.Ordered(this=sort_key(c), desc=False, nulls_first=False))
        if order:
            final = final.order_by(*order)
        if q.limit is not None:
            final = final.limit(q.limit)
            if q.order:
                self.assumptions.append("ties at the cut-off are broken by dimension key ascending")

        sql = render(final, self.opts.dialect)
        output = self._output(requested, dims, has_period)
        certified = (not self.uses_unreviewed) and all(
            (mid, self._metric(mid).metric.version) in self.opts.approved
            for r in requested
            for mid in self._all_components(r.metric.id)
        )
        if not certified:
            self.warnings.append(
                "uncertified: not every metric in this answer has an approved "
                "definition and passing golden tests"
            )
        return gateway.approve(
            dialect=self.opts.dialect,
            sql=sql,
            params=self.params.values,
            allowed_tables=self.tables,
            output=output,
            certified=certified,
            warnings=tuple(self.warnings),
            assumptions=tuple(self.assumptions),
            ir_node_id=self.node_id,
            compiler_version=COMPILER_VERSION,
            window=self.window_bounds,
        )

    def _output(
        self, requested: list[ResolvedMetric], dims: list[Dimension], has_period: bool
    ) -> tuple[OutputColumn, ...]:
        cols: list[OutputColumn] = []
        if has_period:
            assert self.q.time is not None
            cols.append(OutputColumn("period", "period", period_logical_type(self.q.time.grain)))  # type: ignore[arg-type]
        for d in dims:
            cols.append(OutputColumn(d.id, "dimension", d.type, ref=d.id))
            if d.key:
                cols.append(OutputColumn(f"{d.id}__key", "dimension_key", "unknown", ref=d.id))
        for r in requested:
            mt = r.metric
            lt: LogicalType
            if mt.type in ("count", "count_distinct"):
                lt = "integer"
            elif mt.type in ("ratio",) or (mt.type == "derived" and mt.unit != "currency"):
                lt = "float"
            elif mt.unit == "currency":
                lt = "decimal"
            else:
                lt = "unknown"
            cols.append(
                OutputColumn(
                    mt.id,
                    "metric",
                    lt,
                    ref=mt.id,
                    unit=mt.unit,
                    currency=mt.currency,
                )
            )
            for name in self.cell_cols.get(mt.id, []):
                cols.append(OutputColumn(name, "cell_count", "integer", ref=mt.id))
        return tuple(cols)


MAX_RETAIL_PERIODS = 400


def _retail_bounds(
    grain: str, start: datetime, end: datetime, cal: Any
) -> list[tuple[datetime, datetime]]:
    """[start, end) of each retail period of ``grain`` overlapping [start, end) (NF-04).
    Capped before the list is built: a wide window fails fast as a compile error."""
    try:
        return retail_bounds(grain, start, end, cal, limit=MAX_RETAIL_PERIODS)
    except ValueError as e:
        raise CompileError(f"retail calendar: {e}", code="IF-COMPILE-TIME") from e


def _period_bounds(
    grain: str, start: datetime, end: datetime, week_start: str, fiscal_start_month: int
) -> list[tuple[datetime, datetime]]:
    """[start, end) of each calendar period of ``grain`` that overlaps [start, end)."""

    def floor(d: datetime) -> datetime:
        d0 = datetime(d.year, d.month, d.day)
        if grain == "day":
            return d0
        if grain == "week":
            wd = 0 if week_start == "monday" else 6
            return d0 - timedelta(days=(d0.weekday() - wd) % 7)
        months = {"month": 1, "quarter": 3, "year": 12, "fiscal_quarter": 3, "fiscal_year": 12}
        if grain not in months:
            raise CompileError(f"grain {grain!r} is not supported", code="IF-COMPILE-UNSUPPORTED")
        k = months[grain]
        anchor = fiscal_start_month - 1 if grain.startswith("fiscal") else 0
        idx = d.year * 12 + d.month - 1 - anchor
        idx -= idx % k
        idx += anchor
        return datetime(idx // 12, idx % 12 + 1, 1)

    def step(d: datetime) -> datetime:
        if grain == "day":
            return d + timedelta(days=1)
        if grain == "week":
            return d + timedelta(days=7)
        k = {"month": 1, "quarter": 3, "year": 12, "fiscal_quarter": 3, "fiscal_year": 12}[grain]
        idx = d.year * 12 + d.month - 1 + k
        return datetime(idx // 12, idx % 12 + 1, 1)

    out = []
    cur = floor(start)
    while cur < end:
        nxt = step(cur)
        out.append((cur, nxt))
        cur = nxt
    return out


def _months_before(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    m += 1
    last = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31,
            30, 31, 30, 31][m - 1]  # fmt: skip
    return date(y, m, min(d.day, last))


def compile_metric_query(
    model: ResolvedModel, query: MetricQuery, opts: CompileOptions, *, node_id: str | None = None
) -> CompiledQuery:
    return _MetricCompiler(model, query, opts, node_id).compile()


def compile_document(
    model: ResolvedModel, doc: IRDocument, opts: CompileOptions
) -> dict[str, CompiledQuery]:
    """Compile every executable query node. Non-query nodes are handled by other engines."""
    out: dict[str, CompiledQuery] = {}
    for nid in sorted(doc.nodes):
        node = doc.nodes[nid]
        if node.node == "MetricQuery":
            out[nid] = compile_metric_query(model, node, opts, node_id=nid)
        elif node.node == "TableQuery":
            raise CompileError(
                "TableQuery compilation (constrained text-to-SQL) is not "
                "implemented yet (docs/PLAN.md M15)",
                code="IF-COMPILE-UNSUPPORTED",
            )
    return out


def compile_dimension_values(
    model: ResolvedModel, dimension_id: str, opts: CompileOptions, *, limit: int = 50_000
) -> CompiledQuery:
    """Bounded distinct values of an indexable dimension for the value index (VI-01, VI-03).

    Returns ``value, key, n`` ordered by frequency; ``limit + 1`` rows are requested so the
    caller can tell whether the column was truncated.
    """
    d = model.model.dimension(dimension_id)
    if d is None:
        raise CompileError(
            f"unknown dimension {dimension_id!r}", code="IF-COMPILE-UNKNOWN-DIMENSION"
        )
    if not d.indexable or d.pii or d.free_text:
        raise CompileError(
            f"dimension {dimension_id!r} is not eligible for the value index (VI-01)",
            code="IF-COMPILE-NOT-INDEXABLE",
        )
    col = parse_column_ref(d.column, where=d.id)
    key = parse_column_ref(d.key, where=d.id) if d.key else col
    ent = model.model.entity(col.entity)
    if ent is None:
        raise CompileError(f"unknown entity {col.entity!r}", code="IF-COMPILE-INVALID")
    value_col, key_col = _col(col.entity, col.column), _col(key.entity, key.column)
    sel = (
        exp.select(
            exp.alias_(value_col, _q("value")),
            exp.alias_(key_col.copy(), _q("key")),
            exp.alias_(exp.Count(this=exp.Star()), _q("n")),
        )
        .from_(_table(ent.table, col.entity))
        .where(exp.Not(this=exp.Is(this=value_col.copy(), expression=exp.Null())))
        .group_by(value_col.copy(), key_col.copy())
        .order_by(
            exp.Ordered(this=_q("n"), desc=True, nulls_first=False),
            exp.Ordered(this=_q("value"), desc=False, nulls_first=False),
        )
        .limit(limit + 1)
    )
    output = (
        OutputColumn("value", "dimension", d.type, ref=d.id),
        OutputColumn("key", "dimension_key", "unknown", ref=d.id),
        OutputColumn("n", "metric", "integer"),
    )
    return gateway.approve(
        dialect=opts.dialect,
        sql=render(sel, opts.dialect),
        params={},
        allowed_tables=[ent.table.lower()],
        output=output,
        compiler_version=COMPILER_VERSION,
    )


def compile_coverage(
    model: ResolvedModel, query: MetricQuery, opts: CompileOptions, *, node_id: str | None = None
) -> CompiledQuery:
    """ACC-M14: rows of the first metric's base entity in the window, ignoring the metric's
    own filters and the question's filters (row scope still applies). ``0`` means no data was
    loaded for the period; ``> 0`` with an empty answer means no matching activity."""
    from dataclasses import replace as _replace

    mc = _MetricCompiler(model, query, opts, node_id)
    r = mc._metric(query.metrics[0])
    if not r.atomic:
        r = mc._metric(mc._atoms(r.metric.id)[0])
    counted = _replace(
        r,
        metric=r.metric.model_copy(
            update={
                "type": "count",
                "expression": None,
                "filters": (),
                "privacy_key": None,
                "per_entity": None,
                "time_shift_days": None,
                "cohort": None,
                "duration": None,
                "allocate": (),
            }
        ),
        expression=None,
        filters=(),
        distinct_key=None,
        duration=None,
        allocations=(),
        entities=frozenset(
            {e for e in (r.base_entity, r.time_column.entity if r.time_column else None) if e}
        ),
    )
    window = mc._window()
    sel = mc._atomic_select(counted, [], window, [], "n")
    return gateway.approve(
        dialect=opts.dialect,
        sql=render(sel, opts.dialect),
        params=mc.params.values,
        allowed_tables=mc.tables,
        output=(OutputColumn("n", "metric", "integer"),),
        ir_node_id=node_id,
        compiler_version=COMPILER_VERSION,
        window=mc.window_bounds,
    )
