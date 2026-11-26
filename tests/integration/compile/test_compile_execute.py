"""Compiled SQL vs an independent Python reference, on SQLite and DuckDB (M5 exit criteria).

ACC-M08 fan-out, ACC-M09 totals reconciliation, ACC-M21 tie-breaking, ACC-M22 distinctness,
ACC-M23 ratio at grain, IR-V2-04 / v1 §5 parameter binding.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from insightflow.catalog.connectors.base import CompiledQuery
from insightflow.compile.compiler import CompileOptions, compile_document, compile_metric_query
from insightflow.context.runtime import OperationScope
from insightflow.errors import CompileError
from insightflow.ir import parse_document
from insightflow.ir.nodes import (
    AbsoluteRange,
    FieldRef,
    Filter,
    MetricQuery,
    OrderBy,
    RelativeRange,
    TimeSpec,
    TypedLiteral,
)
from tests.fixtures.rst_model import OUTLET_NAME, settled

TZ = "Asia/Kolkata"
NOW = datetime(2026, 10, 15, 12, tzinfo=ZoneInfo(TZ))
AUG = TimeSpec(range=AbsoluteRange(start=datetime(2026, 8, 1), end=datetime(2026, 9, 1)))


def run(
    conn: Any, model: Any, q: MetricQuery, **opts: Any
) -> tuple[CompiledQuery, list[dict[str, Any]]]:
    compiled = compile_metric_query(
        model, q, CompileOptions(dialect=conn.capabilities().dialect, timezone=TZ, now=NOW, **opts)
    )
    res = conn.execute(compiled, OperationScope())
    names = [c.name for c in res.columns]
    return compiled, [dict(zip(names, r, strict=True)) for r in res.rows]


def approx(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is b
    return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))


def aug_bills(rst: Any) -> list[dict[str, Any]]:
    lo, hi = datetime(2026, 8, 1), datetime(2026, 9, 1)
    return [b for b in rst.bills() if settled(b) and lo <= b["settled_at"] < hi]


def lit(t: str, v: Any) -> TypedLiteral:
    return TypedLiteral(type=t, value=v)  # type: ignore[arg-type]


def dim_filter(dim: str, op: str, *vals: TypedLiteral) -> Filter:
    return Filter(field=FieldRef(kind="dimension", id=dim), op=op, values=vals)  # type: ignore[arg-type]


def test_scalar_and_breakdown_match_reference_and_reconcile(
    conn: Any, rst: Any, rst_resolved: Any
) -> None:
    bills = aug_bills(rst)
    ref_total = sum(b["sub_total"] - b["discount_amount"] for b in bills)
    ref_by_city: dict[str, Decimal] = defaultdict(Decimal)
    city = {1: "Bengaluru", 2: "Bengaluru", 3: "Mumbai", 4: "Mumbai", 5: "Pune"}
    for b in bills:
        ref_by_city[city[b["outlet_id"]]] += b["sub_total"] - b["discount_amount"]
    _, total = run(conn, rst_resolved, MetricQuery(metrics=("net_sales",), time=AUG))
    _, rows = run(
        conn, rst_resolved, MetricQuery(metrics=("net_sales",), dimensions=("city",), time=AUG)
    )
    assert approx(total[0]["net_sales"], ref_total)
    assert {r["city"]: float(r["net_sales"]) for r in rows} == pytest.approx(
        {k: float(v) for k, v in ref_by_city.items()}
    )
    # ACC-M09: parts reconcile to the independently computed total.
    assert approx(sum(r["net_sales"] for r in rows), total[0]["net_sales"])


def test_null_dimension_members_are_kept(conn: Any, rst: Any, rst_resolved: Any) -> None:
    _, rows = run(
        conn, rst_resolved, MetricQuery(metrics=("orders",), dimensions=("channel",), time=AUG)
    )
    ref: dict[Any, int] = defaultdict(int)
    for b in aug_bills(rst):
        ref[b["order_source"]] += 1
    assert {r["channel"]: r["orders"] for r in rows} == dict(ref)
    assert None in {r["channel"] for r in rows}


def test_filters(conn: Any, rst: Any, rst_resolved: Any) -> None:
    bills = aug_bills(rst)
    cases = [
        (dim_filter("channel", "eq", lit("string", "SWG")), lambda b: b["order_source"] == "SWG"),
        (dim_filter("channel", "in", lit("string", "SWG"), lit("string", "ZMT")),
         lambda b: b["order_source"] in ("SWG", "ZMT")),
        (dim_filter("channel", "not_in", lit("string", "DIN")),
         lambda b: b["order_source"] is not None and b["order_source"] != "DIN"),
        (dim_filter("channel", "is_null"), lambda b: b["order_source"] is None),
        (dim_filter("outlet", "starts_with", lit("string", "B")), lambda b: OUTLET_NAME[b["outlet_id"]].startswith("B")),
        (dim_filter("city", "ne", lit("string", "Pune")), lambda b: b["outlet_id"] != 5),
    ]  # fmt: skip
    for f, pred in cases:
        _, rows = run(conn, rst_resolved, MetricQuery(metrics=("orders",), filters=(f,), time=AUG))
        assert rows[0]["orders"] == sum(1 for b in bills if pred(b)), f.op


def test_like_metacharacters_are_escaped(conn: Any, rst_resolved: Any) -> None:
    f = dim_filter("outlet", "starts_with", lit("string", "%"))
    _, rows = run(conn, rst_resolved, MetricQuery(metrics=("orders",), filters=(f,), time=AUG))
    assert rows[0]["orders"] == 0


@pytest.mark.security
def test_injection_in_values_is_inert(conn: Any, rst_resolved: Any) -> None:
    evil = "x' OR '1'='1'; DROP TABLE bills; --"
    compiled, rows = run(conn, rst_resolved, MetricQuery(
        metrics=("orders",), filters=(dim_filter("channel", "eq", lit("string", evil)),), time=AUG))  # fmt: skip
    assert rows[0]["orders"] == 0
    assert evil not in compiled.sql and evil in compiled.params.values()
    _, again = run(conn, rst_resolved, MetricQuery(metrics=("orders",), time=AUG))
    assert again[0]["orders"] > 0


def test_ratio_is_computed_at_grain_not_averaged(conn: Any, rst: Any, rst_resolved: Any) -> None:
    _, rows = run(
        conn,
        rst_resolved,
        MetricQuery(metrics=("aov", "net_sales", "orders"), dimensions=("outlet",), time=AUG),
    )
    for r in rows:
        assert approx(r["aov"], float(r["net_sales"]) / r["orders"])
    _, overall = run(conn, rst_resolved, MetricQuery(metrics=("aov",), time=AUG))
    bills = aug_bills(rst)
    ref = float(sum(b["sub_total"] - b["discount_amount"] for b in bills)) / len(bills)
    assert approx(overall[0]["aov"], ref)
    mean_of_ratios = sum(r["aov"] for r in rows) / len(rows)
    assert not approx(overall[0]["aov"], mean_of_ratios)  # ACC-M23


def test_derived_metric(conn: Any, rst: Any, rst_resolved: Any) -> None:
    bills = aug_bills(rst)
    ref = (
        float(sum(b["discount_amount"] for b in bills))
        / float(sum(b["sub_total"] for b in bills))
        * 100
    )
    _, rows = run(conn, rst_resolved, MetricQuery(metrics=("discount_pct",), time=AUG))
    assert approx(rows[0]["discount_pct"], ref)


def test_count_distinct_and_multi_hop_join(conn: Any, rst: Any, rst_resolved: Any) -> None:
    bills = aug_bills(rst)
    _, rows = run(conn, rst_resolved, MetricQuery(metrics=("customers_served",), time=AUG))
    assert rows[0]["customers_served"] == len(
        {b["customer_id"] for b in bills if b["customer_id"] is not None}
    )
    ids = {b["bill_id"] for b in bills}
    item_cat = {i[0]: i[2] for i in rst.tables["items"]}
    cat_name = dict(rst.tables["categories"])
    ref: dict[str, int] = defaultdict(int)
    for line in rst.tables["bill_items"]:
        if line[1] in ids:
            ref[cat_name[item_cat[line[2]]]] += line[3]
    _, rows = run(
        conn, rst_resolved, MetricQuery(metrics=("qty_sold",), dimensions=("category",), time=AUG)
    )
    assert {r["category"]: r["qty_sold"] for r in rows} == dict(ref)


@pytest.mark.parametrize(("metric", "dim"), [("net_sales", "category"), ("net_sales", "payment_mode"),
                                             ("orders", "item")])  # fmt: skip
def test_fanout_breakdowns_are_refused(rst_resolved: Any, metric: str, dim: str) -> None:
    with pytest.raises(CompileError) as e:
        compile_metric_query(rst_resolved, MetricQuery(metrics=(metric,), dimensions=(dim,), time=AUG),
                             CompileOptions(dialect="sqlite", timezone=TZ, now=NOW))  # fmt: skip
    assert e.value.code == "IF-COMPILE-FANOUT"


def test_grain_buckets_match_reference(conn: Any, rst: Any, rst_resolved: Any) -> None:
    q = MetricQuery(metrics=("orders",), time=TimeSpec(
        range=AbsoluteRange(start=datetime(2026, 7, 1), end=datetime(2026, 10, 1)), grain="week"))  # fmt: skip
    _, rows = run(conn, rst_resolved, q)
    ref: dict[str, int] = defaultdict(int)
    for b in rst.bills():
        ts = b["settled_at"]
        if settled(b) and datetime(2026, 7, 1) <= ts < datetime(2026, 10, 1):
            monday = ts.date().toordinal() - ts.weekday()
            ref[datetime.fromordinal(monday).date().isoformat()] += 1
    assert {r["period"].isoformat(): r["orders"] for r in rows} == dict(ref)
    assert [r["period"] for r in rows] == sorted(r["period"] for r in rows)
    for grain in ("day", "month", "quarter", "year", "fiscal_quarter", "fiscal_year"):
        _, rs = run(
            conn,
            rst_resolved,
            MetricQuery(metrics=("orders",), time=TimeSpec(range=q.time.range, grain=grain)),
        )  # type: ignore[union-attr]
        assert sum(r["orders"] for r in rs) == sum(ref.values()), grain


def test_relative_window_and_assumptions(conn: Any, rst: Any, rst_resolved: Any) -> None:
    q = MetricQuery(
        metrics=("orders",),
        time=TimeSpec(range=RelativeRange(unit="month", offset=-1, to_date=True)),
    )
    compiled, rows = run(conn, rst_resolved, q)
    lo, hi = datetime(2026, 9, 1), datetime(2026, 9, 15, 12)
    assert rows[0]["orders"] == sum(
        1 for b in rst.bills() if settled(b) and lo <= b["settled_at"] < hi
    )
    assert any("same elapsed time" in a for a in compiled.assumptions)
    assert any("definition filters" in a for a in compiled.assumptions)


def test_ordering_limit_and_tie_breaks_are_deterministic(conn: Any, rst_resolved: Any) -> None:
    q = MetricQuery(metrics=("orders",), dimensions=("outlet",), time=AUG,
                    order=(OrderBy(field=FieldRef(kind="metric", id="orders"), dir="desc"),), limit=3)  # fmt: skip
    compiled, rows = run(conn, rst_resolved, q)
    assert len(rows) == 3
    assert [r["orders"] for r in rows] == sorted((r["orders"] for r in rows), reverse=True)
    assert "outlet__key" in compiled.sql.split("ORDER BY")[1]
    assert any("ties at the cut-off" in a for a in compiled.assumptions)


def test_metric_filter_acts_like_having(conn: Any, rst_resolved: Any) -> None:
    f = Filter(field=FieldRef(kind="metric", id="orders"), op="gte", values=(lit("integer", 120),))
    _, all_rows = run(
        conn, rst_resolved, MetricQuery(metrics=("orders",), dimensions=("outlet",), time=AUG)
    )
    _, rows = run(
        conn,
        rst_resolved,
        MetricQuery(metrics=("orders",), dimensions=("outlet",), filters=(f,), time=AUG),
    )
    assert {r["outlet"] for r in rows} == {r["outlet"] for r in all_rows if r["orders"] >= 120}
    _, multi = run(
        conn,
        rst_resolved,
        MetricQuery(metrics=("orders", "aov"), dimensions=("outlet",), filters=(f,), time=AUG),
    )
    assert {r["outlet"] for r in multi} == {r["outlet"] for r in rows}


def test_dialects_agree(rst: Any, rst_resolved: Any) -> None:
    from insightflow.catalog.connectors.duckdb import DuckDBConnector
    from insightflow.catalog.connectors.sqlite import SQLiteConnector

    q = MetricQuery(metrics=("net_sales", "orders", "aov", "discount_pct"), dimensions=("outlet", "daypart"),
                    time=TimeSpec(range=RelativeRange(unit="fiscal_quarter", offset=-1), grain="month"))  # fmt: skip
    results = []
    for c in (SQLiteConnector("s", rst.sqlite_path), DuckDBConnector("d", rst.duckdb_path)):
        _, rows = run(c, rst_resolved, q)
        results.append(rows)
        c.close()
    a, b = results
    assert len(a) == len(b) > 0
    for x, y in zip(a, b, strict=True):
        assert x.keys() == y.keys()
        for k in x:
            assert (
                approx(x[k], y[k]) if isinstance(x[k], int | float | Decimal) else x[k] == y[k]
            ), k


def test_certification_and_warnings(rst_resolved: Any) -> None:
    q = MetricQuery(metrics=("aov",), time=AUG)
    opts = {"dialect": "sqlite", "timezone": TZ, "now": NOW}
    draft = compile_metric_query(rst_resolved, q, CompileOptions(**opts))  # type: ignore[arg-type]
    assert not draft.certified and any("uncertified" in w for w in draft.warnings)
    only_aov = compile_metric_query(
        rst_resolved, q, CompileOptions(**opts, approved=frozenset({("aov", 1)}))
    )  # type: ignore[arg-type]
    assert not only_aov.certified  # components must be certified too
    full = frozenset({("aov", 1), ("net_sales", 1), ("orders", 1)})
    ok = compile_metric_query(rst_resolved, q, CompileOptions(**opts, approved=full))  # type: ignore[arg-type]
    assert ok.certified and ok.warnings == ()
    unreviewed = compile_metric_query(
        rst_resolved, MetricQuery(metrics=("orders",), dimensions=("customer_name",), time=AUG),
        CompileOptions(**opts, approved=full))  # type: ignore[arg-type]  # fmt: skip
    assert not unreviewed.certified and any("bills_customers" in w for w in unreviewed.warnings)


@pytest.mark.parametrize(
    ("q", "code"),
    [
        (MetricQuery(metrics=("ghost",)), "IF-COMPILE-UNKNOWN-METRIC"),
        (MetricQuery(metrics=("orders",), dimensions=("ghost",)), "IF-COMPILE-UNKNOWN-DIMENSION"),
        (MetricQuery(metrics=("orders",), filters=(dim_filter("outlet", "eq", lit("integer", 5)),)), "IF-COMPILE-TYPE"),
        (MetricQuery(metrics=("orders",), limit=10_000), "IF-COMPILE-LIMIT"),
        (MetricQuery(metrics=("orders",), order=(OrderBy(field=FieldRef(kind="metric", id="aov")),)), "IF-COMPILE-INVALID"),
        (MetricQuery(metrics=("orders",), filters=(Filter(field=FieldRef(kind="column", id="bills.status"), op="not_null"),)),
         "IF-COMPILE-UNSUPPORTED"),
    ],
)  # fmt: skip
def test_compile_errors(rst_resolved: Any, q: MetricQuery, code: str) -> None:
    with pytest.raises(CompileError) as e:
        compile_metric_query(
            rst_resolved, q, CompileOptions(dialect="sqlite", timezone=TZ, now=NOW, max_rows=5000)
        )
    assert e.value.code == code


def test_compile_document_and_table_query_status(rst_resolved: Any) -> None:
    doc = parse_document({"root": "n1", "nodes": {
        "n1": {"node": "Compare", "base": "n2", "other": "n3"},
        "n2": {"node": "MetricQuery", "metrics": ["orders"]},
        "n3": {"node": "MetricQuery", "metrics": ["net_sales"]}}})  # fmt: skip
    out = compile_document(
        rst_resolved, doc, CompileOptions(dialect="duckdb", timezone=TZ, now=NOW)
    )
    assert set(out) == {"n2", "n3"} and all(q.dialect == "duckdb" for q in out.values())
    tq = parse_document(
        {"root": "n1", "nodes": {"n1": {"node": "TableQuery", "tables": ["bills"]}}}
    )
    with pytest.raises(CompileError) as e:
        compile_document(rst_resolved, tq, CompileOptions(dialect="sqlite", timezone=TZ, now=NOW))
    assert e.value.code == "IF-COMPILE-UNSUPPORTED"


SNAPSHOT_SQLITE = (
    'SELECT "outlets"."outlet_name" AS "outlet", "outlets"."outlet_id" AS "outlet__key", COUNT(*) AS "orders" '
    'FROM "bills" AS "bills" LEFT JOIN "outlets" AS "outlets" ON "bills"."outlet_id" = "outlets"."outlet_id" '
    'WHERE "bills"."status" = \'settled\' AND "bills"."is_test" = FALSE AND "bills"."settled_at" >= :p1 '
    'AND "bills"."settled_at" < :p2 GROUP BY "outlets"."outlet_name", "outlets"."outlet_id" '
    'ORDER BY "outlet__key" ASC NULLS LAST'
)


def test_golden_sql_snapshot(rst_resolved: Any) -> None:
    q = MetricQuery(metrics=("orders",), dimensions=("outlet",), time=AUG)
    sqlite_q = compile_metric_query(
        rst_resolved, q, CompileOptions(dialect="sqlite", timezone=TZ, now=NOW)
    )
    assert sqlite_q.sql == SNAPSHOT_SQLITE
    assert sqlite_q.params == {"p1": datetime(2026, 8, 1), "p2": datetime(2026, 9, 1)}
    duck = compile_metric_query(
        rst_resolved, q, CompileOptions(dialect="duckdb", timezone=TZ, now=NOW)
    )
    assert duck.sql == SNAPSHOT_SQLITE.replace(":p1", "$p1").replace(":p2", "$p2").replace(
        " NULLS LAST", ""
    )
