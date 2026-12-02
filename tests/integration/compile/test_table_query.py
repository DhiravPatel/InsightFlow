"""Constrained text-to-SQL (§103, IX.8.2): TableQuery compile, ACLs, scope, allow-list, fuzz."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
import sqlglot
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlglot import exp

from insightflow.compile.compiler import CompileOptions
from insightflow.compile.table import compile_table_query
from insightflow.context.runtime import OperationScope
from insightflow.errors import CompileError, InsightFlowError
from insightflow.ir.nodes import Aggregation, FieldRef, Filter, OrderBy, TableQuery, TypedLiteral


@pytest.fixture(scope="module")
def ctx(rst_pack_env: Any) -> dict[str, Any]:
    env = rst_pack_env
    gov = env.certifier()
    return {"env": env, "model": env.client._model(gov), "catalog": env.client.catalog(gov, "pos"),
            "conn": env.client.connector("pos")}  # fmt: skip


def opts(**kw: Any) -> CompileOptions:
    return CompileOptions(
        dialect="sqlite", timezone="Asia/Kolkata", now=datetime(2026, 10, 15, tzinfo=UTC), **kw
    )


def col(i: str) -> FieldRef:
    return FieldRef(kind="column", id=i)


def run(c: dict[str, Any], q: TableQuery, readable: Any = ("*",), **kw: Any) -> Any:
    cq = compile_table_query(c["model"], q, opts(**kw), catalog=c["catalog"], readable_tables=readable,
                             visible_dimensions=None)  # fmt: skip
    return cq, c["conn"].execute(cq, OperationScope())


def test_listing_with_bound_filters_and_default_limit(ctx: dict[str, Any]) -> None:
    q = TableQuery(tables=("bills",), projections=(col("bills.bill_id"), col("bills.sub_total")),
                   filters=(Filter(field=col("bills.sub_total"), op="gt",
                                   values=(TypedLiteral(type="decimal", value="500"),)),),
                   order=(OrderBy(field=col("bills.sub_total"), dir="desc"),))  # fmt: skip
    cq, res = run(ctx, q)
    assert cq.certified is False and any(w.startswith("uncertified") for w in cq.warnings)
    assert "500" not in cq.sql and cq.params  # literals are parameters
    assert "LIMIT 200" in cq.sql.upper() and len(res.rows) <= 200
    assert all(float(r[1]) > 500 for r in res.rows)
    assert [float(r[1]) for r in res.rows] == sorted((float(r[1]) for r in res.rows), reverse=True)


def test_aggregation_over_an_approved_join(ctx: dict[str, Any]) -> None:
    q = TableQuery(tables=("bills", "outlets"), projections=(col("outlets.outlet_name"),),
                   aggregations=(Aggregation(fn="count"), Aggregation(fn="sum", field=col("bills.sub_total"))))  # fmt: skip
    cq, res = run(ctx, q)
    assert "GROUP BY" in cq.sql.upper() and "JOIN" in cq.sql.upper()
    assert {r[0] for r in res.rows} <= {"Koramangala", "Indiranagar", "Bandra", "Powai", "Baner"}
    assert sum(r[1] for r in res.rows) == len([b for b in ctx["env"].dataset.records("bills")])


@pytest.mark.security
@pytest.mark.parametrize(
    ("q", "code"),
    [(TableQuery(tables=("customers",), projections=(col("customers.customer_name"),)), "IF-POLICY-COLUMN"),
     (TableQuery(tables=("customers",), projections=(col("customers.phone"),)), "IF-POLICY-COLUMN"),
     (TableQuery(tables=("bills",), projections=(col("bills.no_such"),)), "IF-COMPILE-INVALID"),
     (TableQuery(tables=("bills",), projections=(col("items.item_name"),)), "IF-COMPILE-INVALID"),
     (TableQuery(tables=("nope",), projections=(col("nope.x"),)), "IF-COMPILE-INVALID"),
     (TableQuery(tables=("bills", "bill_items"), aggregations=(Aggregation(fn="sum", field=col("bills.sub_total")),)),
      "IF-COMPILE-FANOUT"),
     (TableQuery(tables=("bills",), aggregations=(Aggregation(fn="median", field=col("bills.sub_total")),)),
      "IF-COMPILE-UNSUPPORTED")],
)  # fmt: skip
def test_rejections(ctx: dict[str, Any], q: TableQuery, code: str) -> None:
    with pytest.raises(CompileError) as e:
        run(ctx, q)
    assert e.value.code == code


@pytest.mark.security
def test_table_grants_and_row_scope(ctx: dict[str, Any]) -> None:
    q = TableQuery(
        tables=("bills",),
        projections=(col("bills.outlet_id"),),
        aggregations=(Aggregation(fn="count"),),
    )
    with pytest.raises(CompileError) as e:
        run(ctx, q, readable=("outlets",))
    assert e.value.code == "IF-POLICY-TABLE"
    _cq, res = run(ctx, q, row_filters=(("outlet", (1,)),))
    assert {r[0] for r in res.rows} == {1}  # scope injected on the binding key
    with pytest.raises(CompileError) as e:  # items cannot reach outlets: fail closed
        run(
            ctx,
            TableQuery(tables=("items",), projections=(col("items.item_name"),)),
            row_filters=(("outlet", (1,)),),
        )
    assert e.value.code == "IF-POLICY-UNSCOPABLE"


@pytest.mark.security
@settings(
    max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(st.data())
def test_fuzz_never_accepts_unsafe_or_unscoped_sql(
    ctx: dict[str, Any], data: st.DataObject
) -> None:
    """Random TableQuery IR: either a typed refusal, or SQL that the gateway approved, that only
    touches model tables, executes, and honours the row scope."""
    cat = {t.name: [c.name for c in t.columns] for t in ctx["catalog"].tables}
    tables = data.draw(st.lists(st.sampled_from(sorted(cat)), min_size=1, max_size=3, unique=True))
    pool = [f"{t}.{c}" for t in tables for c in cat[t]] + ["bills.secret", "outlets.outlet_name"]
    proj = data.draw(st.lists(st.sampled_from(pool), max_size=3, unique=True))
    aggs = data.draw(st.lists(st.tuples(st.sampled_from(["count", "count_distinct", "sum", "avg", "min", "max",
                                                         "median"]), st.sampled_from(pool)), max_size=2))  # fmt: skip
    flt = data.draw(st.lists(st.tuples(st.sampled_from(pool), st.sampled_from(["eq", "gt", "is_null"]),
                                       st.text(max_size=12)), max_size=2))  # fmt: skip
    scoped = data.draw(st.booleans())
    try:
        q = TableQuery(
            tables=tuple(tables), projections=tuple(col(p) for p in proj),
            aggregations=tuple(Aggregation(fn=f, field=None if f == "count" else col(c)) for f, c in aggs),  # type: ignore[arg-type]
            filters=tuple(Filter(field=col(c), op=op, values=() if op == "is_null" else
                                 (TypedLiteral(type="string", value=v),)) for c, op, v in flt),  # type: ignore[arg-type]
        )  # fmt: skip
        cq, _res = run(ctx, q, row_filters=(("outlet", (2,)),) if scoped else ())
    except (InsightFlowError, ValueError):
        return  # typed refusal (compile, policy or IR validation)
    assert set(cq.tables) <= {e.table for e in ctx["model"].model.entities}
    assert cq.certified is False
    tree = sqlglot.parse_one(cq.sql, read="sqlite")
    assert not [lit for lit in tree.find_all(exp.Literal) if lit.is_string]  # values are bound
    if scoped:
        assert any(v == 2 for v in cq.params.values())


def test_median_and_percentile_where_the_source_has_them(
    ctx: dict[str, Any], tmp_path: Any
) -> None:
    """IX.8.2: median / percentile are "dialect-supported": DuckDB and PostgreSQL compute them
    (continuous, PERCENTILE_CONT); SQLite and MySQL refuse (see test_rejections)."""
    import math
    from pathlib import Path

    from insightflow.catalog.connectors.base import IntrospectScope
    from insightflow.catalog.connectors.duckdb import DuckDBConnector

    path = ctx["env"].dataset.write_duckdb(Path(tmp_path) / "rst.duckdb")
    conn = DuckDBConnector("d", path)
    try:
        cat = conn.introspect(IntrospectScope(), OperationScope())
        q = TableQuery(tables=("bills",), aggregations=(
            Aggregation(fn="median", field=col("bills.sub_total")),
            Aggregation(fn="percentile", field=col("bills.sub_total"), p=0.9)))  # fmt: skip
        o = CompileOptions(
            dialect="duckdb", timezone="Asia/Kolkata", now=datetime(2026, 10, 15, tzinfo=UTC)
        )
        cq = compile_table_query(
            ctx["model"], q, o, catalog=cat, readable_tables=("*",), visible_dimensions=None
        )
        assert cq.certified is False
        row = conn.execute(cq, OperationScope()).rows[0]
        xs = sorted(float(b["sub_total"]) for b in ctx["env"].dataset.records("bills"))

        def ref(p: float) -> float:
            pos = p * (len(xs) - 1)
            lo = math.floor(pos)
            return xs[lo] + (pos - lo) * (xs[min(lo + 1, len(xs) - 1)] - xs[lo])

        assert float(row[0]) == pytest.approx(ref(0.5)) and float(row[1]) == pytest.approx(ref(0.9))
    finally:
        conn.close()
