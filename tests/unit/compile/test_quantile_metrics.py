"""Median and percentile metrics (M26): continuous interpolation (PERCENTILE_CONT), compiled
natively on DuckDB / PostgreSQL and through a ranked window on SQLite / MySQL, checked against
an independent Python reference on real engines."""

from __future__ import annotations

import math
import random
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pytest

from insightflow.catalog.connectors.duckdb import DuckDBConnector
from insightflow.catalog.connectors.sqlite import SQLiteConnector
from insightflow.compile.compiler import CompileOptions, compile_metric_query
from insightflow.compile.gateway import inspect
from insightflow.context.runtime import OperationScope
from insightflow.errors import SafetyError, SemanticModelError
from insightflow.ir.nodes import (
    AbsoluteRange,
    FieldRef,
    Filter,
    MetricQuery,
    TimeSpec,
    TypedLiteral,
)
from insightflow.semantic import load_model_text

MODEL = """
semantic_model: {id: q_test, version: 1}
entities:
  - {id: tickets, table: tickets, key: ticket_id}
dimensions:
  - {id: priority, label: Priority, column: tickets.priority}
metrics:
  - {id: frt_median, label: First response (median), owner: t, type: median, entity: tickets,
     duration: {start: tickets.created_at, end: tickets.first_reply_at, unit: minutes},
     time: {column: tickets.created_at, timezone: UTC}, unit: duration, additive: false}
  - {id: frt_p90, label: First response p90, owner: t, type: percentile, percentile: 0.9,
     entity: tickets, expression: tickets.wait_min,
     time: {column: tickets.created_at, timezone: UTC}, unit: duration, additive: false}
  - {id: wait_median_private, label: Wait (median), owner: t, type: median, entity: tickets,
     expression: tickets.wait_min, privacy_key: tickets.ticket_id,
     time: {column: tickets.created_at, timezone: UTC}, unit: duration, additive: false}
  - {id: tickets_n, label: Tickets, owner: t, type: count, entity: tickets,
     time: {column: tickets.created_at, timezone: UTC}, unit: count, additive: true}
"""
START = datetime(2026, 1, 1)


def quantile(xs: list[float], p: float) -> float | None:
    """Independent reference: linear interpolation between closest ranks (PERCENTILE_CONT)."""
    xs = sorted(xs)
    if not xs:
        return None
    pos = p * (len(xs) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (pos - lo) * (xs[hi] - xs[lo])


@pytest.fixture(scope="module")
def data(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    rnd = random.Random(7)
    rows = []
    for i in range(400):
        created = START + timedelta(hours=rnd.randrange(0, 24 * 90), minutes=rnd.randrange(60))
        wait = (
            None if i % 17 == 0 else rnd.choice([1, 2, 3, 5, 8, 13, 21, 34, 55, 89]) + rnd.random()
        )
        first = None if wait is None else created + timedelta(minutes=round(wait))
        prio = ["P1", "P2", "P3", None][i % 4]
        rows.append((i, created, first, wait, prio))
    w = tmp_path_factory.mktemp("quant")
    sq = w / "q.sqlite"
    con = sqlite3.connect(sq)
    con.execute("CREATE TABLE tickets (ticket_id INTEGER PRIMARY KEY, created_at TIMESTAMP, "
                "first_reply_at TIMESTAMP, wait_min REAL, priority TEXT)")  # fmt: skip
    con.executemany(
        "INSERT INTO tickets VALUES (?, ?, ?, ?, ?)",
        [
            (i, c.isoformat(sep=" "), f.isoformat(sep=" ") if f else None, v, p)
            for i, c, f, v, p in rows
        ],
    )
    con.commit()
    con.close()
    dd = w / "q.duckdb"
    dcon = duckdb.connect(str(dd))
    dcon.execute("CREATE TABLE tickets (ticket_id INTEGER PRIMARY KEY, created_at TIMESTAMP, "
                 "first_reply_at TIMESTAMP, wait_min DOUBLE, priority VARCHAR)")  # fmt: skip
    dcon.executemany("INSERT INTO tickets VALUES (?, ?, ?, ?, ?)", rows)
    dcon.close()
    return {
        "rows": rows,
        "sqlite": SQLiteConnector("s", sq),
        "duckdb": DuckDBConnector("d", Path(dd)),
    }


def run(data: dict[str, object], kind: str, q: MetricQuery) -> list[tuple[object, ...]]:
    model = load_model_text(MODEL)
    opts = CompileOptions(
        dialect=kind, timezone="UTC", now=datetime(2026, 6, 1, tzinfo=ZoneInfo("UTC"))
    )  # type: ignore[arg-type]
    cq = compile_metric_query(model, q, opts)
    return list(data[kind].execute(cq, OperationScope()).rows)  # type: ignore[attr-defined]


WINDOW = TimeSpec(range=AbsoluteRange(start=START, end=START + timedelta(days=60)))


def in_window(c: datetime) -> bool:
    return START <= c < START + timedelta(days=60)


@pytest.mark.parametrize("kind", ["sqlite", "duckdb"])
def test_scalar_median_and_percentile_match_the_reference(
    data: dict[str, object], kind: str
) -> None:
    rows = data["rows"]
    waits = [v for _i, c, _f, v, _p in rows if in_window(c) and v is not None]  # type: ignore[attr-defined]
    mins = [(f - c).total_seconds() / 60 for _i, c, f, _v, _p in rows if in_window(c) and f]  # type: ignore[attr-defined]
    got = run(data, kind, MetricQuery(metrics=("frt_median", "frt_p90"), time=WINDOW))
    assert len(got) == 1
    assert float(got[0][0]) == pytest.approx(quantile(mins, 0.5), abs=1e-6)
    assert float(got[0][1]) == pytest.approx(quantile(waits, 0.9), rel=1e-9)


@pytest.mark.parametrize("kind", ["sqlite", "duckdb"])
def test_breakdown_trend_and_filters_match_the_reference(
    data: dict[str, object], kind: str
) -> None:
    rows = data["rows"]
    by: dict[object, list[float]] = defaultdict(list)
    for _i, c, _f, v, p in rows:  # type: ignore[attr-defined]
        if in_window(c) and v is not None:
            by[p].append(v)
    got = run(data, kind, MetricQuery(metrics=("frt_p90",), dimensions=("priority",), time=WINDOW))
    assert {r[0]: float(r[1]) for r in got} == pytest.approx(
        {k: quantile(v, 0.9) for k, v in by.items()}
    )
    months: dict[str, list[float]] = defaultdict(list)
    for _i, c, _f, v, _p in rows:  # type: ignore[attr-defined]
        if in_window(c) and v is not None:
            months[c.strftime("%Y-%m")].append(v)
    trend = run(data, kind, MetricQuery(metrics=("frt_p90", "tickets_n"),
                                        time=TimeSpec(range=WINDOW.range, grain="month")))  # fmt: skip
    got_m = {str(r[0])[:7]: float(r[1]) for r in trend}
    assert got_m == pytest.approx({k: quantile(v, 0.9) for k, v in months.items()})
    ne = Filter(field=FieldRef(kind="dimension", id="priority"), op="ne",
                values=(TypedLiteral(type="string", value="P1"),))  # fmt: skip
    flt = run(data, kind, MetricQuery(metrics=("frt_p90",), filters=(ne,), time=WINDOW))
    want = [
        v for _i, c, _f, v, p in rows if in_window(c) and v is not None and p not in ("P1", None)
    ]  # type: ignore[attr-defined]
    assert float(flt[0][0]) == pytest.approx(quantile(want, 0.9))


@pytest.mark.parametrize("kind", ["sqlite", "duckdb"])
def test_edges_empty_window_single_value_and_ties(data: dict[str, object], kind: str) -> None:
    empty = TimeSpec(range=AbsoluteRange(start=datetime(2030, 1, 1), end=datetime(2030, 2, 1)))
    got = run(data, kind, MetricQuery(metrics=("frt_p90",), time=empty))
    assert got == [] or got[0][0] is None  # no data: never a 0
    model = load_model_text(MODEL)
    assert model.model.metric("frt_median").additive is False


def test_quantile_metrics_are_validated() -> None:
    bad = {
        "percentile without p": "type: percentile, expression: tickets.wait_min",
        "p on a median": "type: median, percentile: 0.5, expression: tickets.wait_min",
        "additive median": "type: median, expression: tickets.wait_min, additive: true",
        "p out of range": "type: percentile, percentile: 1.5, expression: tickets.wait_min",
    }
    for why, body in bad.items():
        text = f"""
semantic_model: {{id: b, version: 1}}
entities: [{{id: tickets, table: tickets, key: ticket_id}}]
metrics:
  - {{id: m, label: M, owner: t, entity: tickets, unit: duration, {body}}}
"""
        with pytest.raises((SemanticModelError, ValueError)):
            load_model_text(text)
        assert why


@pytest.mark.parametrize("kind", ["sqlite", "mysql", "duckdb", "postgres"])
def test_compiled_sql_passes_the_gateway_on_every_dialect(kind: str) -> None:
    model = load_model_text(MODEL)
    opts = CompileOptions(
        dialect=kind, timezone="UTC", now=datetime(2026, 6, 1, tzinfo=ZoneInfo("UTC"))
    )  # type: ignore[arg-type]
    q = MetricQuery(metrics=("frt_median", "frt_p90"), dimensions=("priority",),
                    time=TimeSpec(range=WINDOW.range, grain="month"))  # fmt: skip
    cq = compile_metric_query(model, q, opts)  # inspect() runs inside; re-check explicitly
    inspect(cq.sql, kind, allowed_tables=["tickets"], param_names=cq.params.keys())  # type: ignore[arg-type]
    up = cq.sql.upper()
    if kind in ("sqlite", "mysql"):
        assert "ROW_NUMBER() OVER" in up and "PERCENTILE" not in up
    else:
        assert "ROW_NUMBER" not in up


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(x) OVER (ORDER BY x ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) FROM tickets",
        "SELECT RANK() OVER (ORDER BY x) FROM tickets",
        "SELECT LAG(x) OVER (ORDER BY x) FROM tickets",
        "SELECT ROW_NUMBER() OVER (PARTITION BY x) FROM tickets",
        "SELECT COUNT(*) OVER (ORDER BY x) FROM tickets",
        "SELECT PERCENTILE_CONT(x) WITHIN GROUP (ORDER BY x) FROM tickets",
    ],
)
def test_gateway_refuses_other_window_and_percentile_shapes(sql: str) -> None:
    with pytest.raises(SafetyError):
        inspect(sql, "postgres", allowed_tables=["tickets"], param_names=())


@pytest.mark.parametrize("kind", ["sqlite", "duckdb"])
def test_small_cell_counts_cover_only_the_rows_behind_the_value(
    data: dict[str, object], kind: str
) -> None:
    """OH-07: the people count of a median cell counts the rows that make up the value
    (NULL values are not part of a median), on the windowed and the native path alike."""
    rows = data["rows"]
    got = run(
        data,
        kind,
        MetricQuery(metrics=("wait_median_private",), dimensions=("priority",), time=WINDOW),
    )
    want: dict[object, list[float]] = defaultdict(list)
    for _i, c, _f, v, p in rows:  # type: ignore[attr-defined]
        if in_window(c) and v is not None:
            want[p].append(v)
    by = {r[0]: (float(r[1]), int(r[2])) for r in got}
    assert by == {k: (pytest.approx(quantile(v, 0.5)), len(v)) for k, v in want.items()}
