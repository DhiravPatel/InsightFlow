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
from datetime import datetime
from typing import Any

from sqlglot import exp

from insightflow.catalog.connectors.base import CompiledQuery, Dialect, LogicalType, OutputColumn
from insightflow.compile import gateway
from insightflow.compile.dialects import bucket, float_type, period_logical_type
from insightflow.compile.timeres import Window, resolve_range
from insightflow.errors import CompileError
from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import Filter, MetricQuery, TypedLiteral
from insightflow.semantic.expressions import parse_column_ref
from insightflow.semantic.joins import JoinStep
from insightflow.semantic.lint import ResolvedMetric, ResolvedModel
from insightflow.semantic.model import Dimension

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

    def _window(self) -> Window | None:
        t = self.q.time
        if t is None or t.range is None:
            self.assumptions.append("no time filter: all available history")
            return None
        first = self._metric(self.q.metrics[0]).metric
        cal = self.m.calendar(t.calendar or first.calendar)
        w = resolve_range(t.range, now=self.opts.now, tz=self.opts.timezone, cal=cal)
        self.assumptions.append(f"time window: {w.label}")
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
        self, base: str, targets: set[str], metric_id: str, fanout_safe: bool
    ) -> list[JoinStep]:
        steps: list[JoinStep] = []
        reached: dict[str, JoinStep] = {}
        for target in sorted(targets - {base}):
            path = self.rm.graph.path(base, target)
            if path is None:
                raise CompileError(
                    f"no join path from {base} to {target} for metric {metric_id!r}",
                    code="IF-COMPILE-NO-JOIN-PATH",
                )
            if path.fanout and not fanout_safe:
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
        steps = self._join_tree(base, needed, mt.id, mt.type in _FANOUT_SAFE)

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

        group: list[exp.Expr] = []
        projections: list[exp.Expr] = []
        if self.q.time is not None and self.q.time.grain != "none":
            if r.time_column is None or mt.time is None:
                raise CompileError(
                    f"metric {mt.id!r} has no time column for grain", code="IF-COMPILE-TIME"
                )
            cal = self.m.calendar(self.q.time.calendar or mt.calendar)
            b = bucket(
                self.opts.dialect,
                self.q.time.grain,
                _col(r.time_column.entity, r.time_column.column),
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

        projections.append(exp.alias_(self._aggregate(r), _q(out_name)))
        if privacy is not None:
            # OH-07: people behind each cell, used by the executor for small-cell suppression.
            n = exp.Count(this=exp.Distinct(expressions=[_col(privacy.entity, privacy.column)]))
            projections.append(exp.alias_(n, _q(f"{out_name}__n")))
            self.privacy_atoms.add(mt.id)
        sel = sel.select(*projections)

        conds: list[exp.Expr] = [_requote(f.ast) for f in r.filters]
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
        if window is not None:
            if r.time_column is None or mt.time is None:
                raise CompileError(
                    f"metric {mt.id!r} has no time column; cannot apply a time range",
                    code="IF-COMPILE-TIME",
                )
            w = window.to_zone(mt.time.timezone)
            tcol = _col(r.time_column.entity, r.time_column.column)
            if mt.time.type == "date":
                lo, hi = w.as_dates()
            else:
                lo, hi = w.start, w.end
            conds.append(exp.GTE(this=tcol, expression=self.params.bind(lo)))
            conds.append(exp.LT(this=tcol.copy(), expression=self.params.bind(hi)))
            if mt.time.timezone != window.tz:
                note = f"{mt.id}: window converted to the column's timezone {mt.time.timezone}"
                if note not in self.assumptions:
                    self.assumptions.append(note)
        if r.filters:
            self.assumptions.append(
                f"{mt.id} applies its definition filters: " + "; ".join(f.text for f in r.filters)
            )
        if conds:
            sel = sel.where(exp.and_(*conds))
        if group:
            sel = sel.group_by(*group)
        return sel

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
            col = parse_column_ref(d.key or d.column, where=dim_id)
            path = self.rm.graph.path(base, col.entity)
            if path is None or path.fanout:
                raise CompileError(
                    f"row scope on {dim_id!r} cannot be applied to metric {metric_id!r}",
                    code="IF-POLICY-UNSCOPABLE",
                )
            out.append((col, values))
        if self.opts.row_filters:
            note = "results are limited to your organization scope"
            if note not in self.assumptions:
                self.assumptions.append(note)
        return out

    def _aggregate(self, r: ResolvedMetric) -> exp.Expr:
        t = r.metric.type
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
                return exp.Paren(this=self._metric_expr(node.name, atom_col))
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

        # Ordering (ACC-M21): explicit keys, then period / dimension keys ascending.
        order: list[exp.Ordered] = []
        used: set[str] = set()
        for o in q.order:
            name = o.field.id
            used.add(name)
            order.append(exp.Ordered(this=_q(name), desc=o.dir == "desc", nulls_first=False))
        for c in dim_out:
            is_key = c.endswith("__key")
            base_name = c.removesuffix("__key")
            if c in used or (is_key and base_name in used):
                continue
            if not is_key and f"{c}__key" in dim_out:
                continue  # dimensions with a key tie-break on the key, not the display value
            order.append(exp.Ordered(this=_q(c), desc=False, nulls_first=False))
        if order:
            final = final.order_by(*order)
        if q.limit is not None:
            final = final.limit(q.limit)
            if q.order:
                self.assumptions.append("ties at the cut-off are broken by dimension key ascending")

        sql = final.sql(dialect=self.opts.dialect)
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
        sql=sel.sql(dialect=opts.dialect),
        params={},
        allowed_tables=[ent.table.lower()],
        output=output,
        compiler_version=COMPILER_VERSION,
    )
