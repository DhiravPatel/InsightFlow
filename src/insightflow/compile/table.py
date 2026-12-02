"""Constrained text-to-SQL: ``TableQuery`` IR -> parameterized, gateway-approved SQL (§103, IX.8.2).

Only the IR is ever compiled; model-written SQL never reaches this module (IF-SYS-103-V02).

* **Readable tables** (V01): every table must be a semantic-model entity and granted by policy
  (``Grant.tables``); columns must exist in the discovered catalog.
* **Columns:** PII columns (semantic ``pii`` dimensions, catalog ``pii_class``) and free-text
  columns are never readable here; neither are columns of dimensions the principal may not see.
* **Joins** (V03): only join-graph edges; unreviewed edges add a warning; fan-out joins are
  rejected when aggregating (ACC-M08). No cross joins, no subqueries (V05).
* **Aggregations** (V05): count, count_distinct, sum, avg, min, max; median and percentile
  (continuous, PERCENTILE_CONT) where the source has the aggregate (DuckDB, PostgreSQL, file
  folders), refused elsewhere (IX.8.2 "dialect-supported"). Certified median / percentile
  *metrics* work on every source (compiler). Window functions are never generated here.
* **Row scope:** the policy's org filters are injected on the binding key reached through the
  join graph; a table that cannot reach it is refused (fail closed, IF-POLICY-UNSCOPABLE).
* **Labelling** (V04): the result is always ``certified = false``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlglot import exp

from insightflow.catalog.connectors.base import CatalogSnapshot, CompiledQuery, OutputColumn
from insightflow.compile import gateway
from insightflow.compile.compiler import (
    COMPILER_VERSION,
    CompileOptions,
    _col,
    _MetricCompiler,
    _Params,
    _q,
    _table,
)
from insightflow.compile.dialects import render
from insightflow.errors import CompileError
from insightflow.ir.nodes import FieldRef, TableQuery
from insightflow.semantic.expressions import parse_column_ref
from insightflow.semantic.lint import ResolvedModel

AGGREGATIONS = {"count": exp.Count, "sum": exp.Sum, "avg": exp.Avg, "min": exp.Min, "max": exp.Max}
DEFAULT_LIMIT = 200
UNCERTIFIED = (
    "uncertified: answered from tables outside the semantic layer (constrained text-to-SQL); "
    "an owner can promote it to a metric"
)


class _TableCompiler(_MetricCompiler):
    def __init__(
        self,
        model: ResolvedModel,
        q: TableQuery,
        opts: CompileOptions,
        node_id: str | None,
        catalog: CatalogSnapshot | None,
        readable: frozenset[str],
        visible_dimensions: frozenset[str] | None,
    ) -> None:
        self.rm = model
        self.m = model.model
        self.tq = q
        self.opts = opts
        self.node_id = node_id
        self.params = _Params()
        self.warnings: list[str] = []
        self.assumptions: list[str] = []
        self.tables: set[str] = set()
        self.uses_unreviewed = False
        self.catalog = catalog
        self.readable = readable
        self.visible = visible_dimensions

    def _columns_of(self, entity: str) -> dict[str, Any]:
        ent = self.m.entity(entity)
        assert ent is not None
        if self.catalog is None:
            raise CompileError(
                "table queries need a discovered catalog", code="IF-COMPILE-NO-CATALOG"
            )
        t = next(
            (
                t
                for t in self.catalog.tables
                if t.qualified_name.lower() == ent.table.lower()
                or t.name.lower() == ent.table.lower()
            ),
            None,
        )
        if t is None:
            raise CompileError(
                f"table {ent.table!r} is not in the catalog", code="IF-COMPILE-INVALID"
            )
        return {c.name.lower(): c for c in t.columns}

    def _forbidden(self) -> set[str]:
        out: set[str] = set()
        for d in self.m.dimensions:
            hidden = d.pii or d.free_text or (self.visible is not None and d.id not in self.visible)
            if hidden:
                out.add(d.column.lower())
        return out

    def _column(self, ref: FieldRef, tables: set[str]) -> exp.Column:
        if ref.kind != "column" or "." not in ref.id:
            raise CompileError(
                f"table queries use table.column references, got {ref.id!r}",
                code="IF-COMPILE-INVALID",
            )
        entity, column = ref.id.split(".", 1)
        if entity not in tables:
            raise CompileError(
                f"column {ref.id!r} is not from a queried table", code="IF-COMPILE-INVALID"
            )
        info = self._columns_of(entity).get(column.lower())
        if info is None:
            raise CompileError(f"unknown column {ref.id!r}", code="IF-COMPILE-INVALID")
        if ref.id.lower() in self._forbidden() or info.pii_class or info.free_text:
            raise CompileError(f"column {ref.id!r} is not readable", code="IF-POLICY-COLUMN")
        return _col(entity, column)

    def compile(self) -> CompiledQuery:
        q = self.tq
        tables = list(dict.fromkeys(q.tables))
        for t in tables:
            if self.m.entity(t) is None:
                raise CompileError(f"unknown table {t!r}", code="IF-COMPILE-INVALID")
            if "*" not in self.readable and t not in self.readable:
                raise CompileError(f"table {t!r} is not readable for you", code="IF-POLICY-TABLE")
        base = tables[0]
        aggregating = bool(q.aggregations)
        scope = self._scope_columns(base, f"table query on {base}")
        needed = set(tables[1:]) | {c.entity for c, _ in scope}
        steps = self._join_tree(base, needed, f"table query on {base}", not aggregating)
        joined = {base} | {s.to_entity for s in steps}
        missing = set(tables) - joined
        if missing:
            raise CompileError(f"no join path to {sorted(missing)}", code="IF-COMPILE-NO-JOIN-PATH")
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
        out: list[OutputColumn] = []
        group: list[exp.Expr] = []
        names: dict[str, str] = {}
        for ref in q.projections:
            c = self._column(ref, joined)
            name = ref.id.replace(".", "__")
            sel = sel.select(exp.alias_(c, _q(name)))
            group.append(c.copy())
            names[ref.id] = name
            out.append(OutputColumn(name, "dimension", "unknown", ref=ref.id))
        for a in q.aggregations:
            if a.fn == "count_distinct":
                if a.field is None:
                    raise CompileError("count_distinct needs a column", code="IF-COMPILE-INVALID")
                agg: exp.Expr = exp.Count(
                    this=exp.Distinct(expressions=[self._column(a.field, joined)])
                )
            elif a.fn in ("median", "percentile"):
                if a.field is None:
                    raise CompileError(f"{a.fn} needs a column", code="IF-COMPILE-INVALID")
                if self.opts.dialect not in ("duckdb", "postgres"):
                    raise CompileError(
                        f"{a.fn} is not available for uncertified queries on this source; "
                        "define a median / percentile metric instead",
                        code="IF-COMPILE-UNSUPPORTED",
                    )
                p = 0.5 if a.fn == "median" else float(a.p or 0.5)
                agg = exp.WithinGroup(
                    this=exp.PercentileCont(this=exp.Literal.number(repr(p))),
                    expression=exp.Order(
                        expressions=[exp.Ordered(this=self._column(a.field, joined))]
                    ),
                )
            elif a.fn in AGGREGATIONS:
                arg = self._column(a.field, joined) if a.field is not None else exp.Star()
                if a.fn != "count" and a.field is None:
                    raise CompileError(f"{a.fn} needs a column", code="IF-COMPILE-INVALID")
                agg = AGGREGATIONS[a.fn](this=arg)
            else:
                raise CompileError(
                    f"aggregation {a.fn!r} is not allowed here", code="IF-COMPILE-UNSUPPORTED"
                )
            name = f"{a.fn}__{a.field.id.replace('.', '__') if a.field else 'rows'}"
            sel = sel.select(exp.alias_(agg, _q(name)))
            names[f"{a.fn}:{a.field.id if a.field else '*'}"] = name
            out.append(OutputColumn(name, "metric", "unknown", ref=a.field.id if a.field else None))
        if not out:
            raise CompileError(
                "a table query needs projections or aggregations", code="IF-COMPILE-INVALID"
            )
        conds: list[exp.Expr] = []
        for f in q.filters:
            conds.append(self._predicate(f, self._column(f.field, joined)))
        for col, values in scope:
            conds.append(
                exp.In(
                    this=_col(col.entity, col.column),
                    expressions=[self.params.bind(v) for v in values],
                )
            )
        if conds:
            sel = sel.where(exp.and_(*conds))
        if aggregating and group:
            sel = sel.group_by(*group)
        for o in q.order:
            key = names.get(o.field.id) or next(
                (v for k, v in names.items() if k.endswith(f":{o.field.id}")), None
            )
            if key is None:
                raise CompileError(
                    f"order by {o.field.id!r} which is not selected", code="IF-COMPILE-INVALID"
                )
            sel = sel.order_by(exp.Ordered(this=exp.column(key, quoted=True), desc=o.dir == "desc"))
        limit = min(q.limit or DEFAULT_LIMIT, self.opts.max_rows)
        sel = sel.limit(limit)
        if q.limit is None:
            self.assumptions.append(f"listing limited to {limit} rows")
        self.warnings.append(UNCERTIFIED)
        if self.uses_unreviewed:
            self.warnings.append("the join path includes an unreviewed edge; check the result")
        return gateway.approve(
            dialect=self.opts.dialect,
            sql=render(sel, self.opts.dialect),
            params=self.params.values,
            allowed_tables=self.tables,
            output=tuple(out),
            certified=False,
            warnings=tuple(self.warnings),
            assumptions=tuple(self.assumptions),
            ir_node_id=self.node_id,
            compiler_version=COMPILER_VERSION,
        )


def compile_table_query(
    model: ResolvedModel,
    q: TableQuery,
    opts: CompileOptions,
    *,
    catalog: CatalogSnapshot | None,
    readable_tables: Iterable[str],
    visible_dimensions: Iterable[str] | None = None,
    node_id: str | None = None,
) -> CompiledQuery:
    return _TableCompiler(
        model,
        q,
        opts,
        node_id,
        catalog,
        frozenset(readable_tables),
        frozenset(visible_dimensions) if visible_dimensions is not None else None,
    ).compile()


__all__ = ["compile_table_query", "parse_column_ref"]
