"""NF-04: retail 4-4-5 / 4-5-4 / 5-4-4 calendars, checked against the published NRF calendar
(fiscal year ends the Saturday nearest 31 January), then compiled and executed on SQLite and
DuckDB with an independently counted reference."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pytest

from insightflow.catalog.connectors.duckdb import DuckDBConnector
from insightflow.catalog.connectors.sqlite import SQLiteConnector
from insightflow.compile.compiler import CompileOptions, compile_metric_query
from insightflow.compile.timeres import resolve_range
from insightflow.context.runtime import OperationScope
from insightflow.errors import CompileError
from insightflow.ir.nodes import AbsoluteRange, MetricQuery, RelativeRange, TimeSpec
from insightflow.semantic import load_model_text
from insightflow.semantic.calendar import (
    fiscal_year_label,
    period_start,
    retail_periods,
    retail_year_start,
    shift,
)
from insightflow.semantic.model import Calendar

NRF = Calendar(id="nrf", fiscal_year_start="02-01", week_start="sunday", retail_pattern="4-5-4",
               retail_year_end="nearest")  # fmt: skip
NRF_YEARS = {  # published NRF 4-5-4 fiscal years: (first day, last day, weeks)
    2022: (date(2022, 1, 30), date(2023, 1, 28), 52),
    2023: (date(2023, 1, 29), date(2024, 2, 3), 53),
    2024: (date(2024, 2, 4), date(2025, 2, 1), 52),
    2025: (date(2025, 2, 2), date(2026, 1, 31), 52),
    2026: (date(2026, 2, 1), date(2027, 1, 30), 52),
}


def d(x: date) -> datetime:
    return datetime(x.year, x.month, x.day)


def test_nrf_years_match_the_published_calendar() -> None:
    for y, (first, last, weeks) in NRF_YEARS.items():
        assert retail_year_start(y, NRF) == d(first), y
        nxt = retail_year_start(y + 1, NRF)
        assert nxt - timedelta(days=1) == d(last) and (nxt - d(first)).days == 7 * weeks, y
        assert d(first).weekday() == 6  # every NRF year starts on a Sunday
        assert fiscal_year_label(d(first) + timedelta(days=100), NRF) == f"FY{y}"


def test_periods_follow_the_pattern_and_the_53rd_week() -> None:
    p25 = retail_periods(2025, NRF)
    weeks = [(b - a).days // 7 for a, b in pairwise(p25)]
    assert weeks == [4, 5, 4] * 4
    p23 = retail_periods(2023, NRF)  # 53 weeks: the last period gets the extra week
    assert [(b - a).days // 7 for a, b in pairwise(p23)] == [4, 5, 4] * 3 + [
        4,
        5,
        5,
    ]
    cal445 = NRF.model_copy(update={"retail_pattern": "4-4-5"})
    p = retail_periods(2025, cal445)
    assert [(b - a).days // 7 for a, b in pairwise(p)] == [4, 4, 5] * 4
    assert p[3] - p[0] == timedelta(weeks=13)  # quarters are always 13 weeks


def test_period_start_and_shift_cross_year_boundaries() -> None:
    mid = datetime(2025, 3, 15, 14, 30)
    assert period_start(mid, "month", NRF) == datetime(2025, 3, 2)  # period 2 starts 4 weeks in
    assert period_start(mid, "fiscal_quarter", NRF) == datetime(2025, 2, 2)
    assert period_start(mid, "fiscal_year", NRF) == datetime(2025, 2, 2)
    first = datetime(2025, 2, 2)
    assert shift(first, "month", -1, NRF) == datetime(2025, 1, 5)  # last (4-week) period of FY2024
    assert shift(first, "month", 12, NRF) == datetime(2026, 2, 1)
    assert shift(first, "fiscal_quarter", -4, NRF) == datetime(2024, 2, 4)
    assert shift(first, "fiscal_year", 1, NRF) == datetime(2026, 2, 1)
    assert period_start(mid, "quarter", NRF) == datetime(2025, 1, 1)  # calendar units unchanged
    mon = Calendar(id="m", fiscal_year_start="04-01", week_start="monday", retail_pattern="4-4-5")
    start = retail_year_start(2025, mon)
    assert start.weekday() == 0 and start - timedelta(days=1) == datetime(
        2025, 3, 30
    )  # last Sunday of March


def test_windows_resolve_to_retail_periods() -> None:
    now = datetime(2025, 3, 15, 12, tzinfo=ZoneInfo("UTC"))
    w = resolve_range(RelativeRange(unit="month", offset=-1), now=now, tz="UTC", cal=NRF)
    assert (w.start, w.end) == (datetime(2025, 2, 2), datetime(2025, 3, 2))
    assert "retail period (4-5-4)" in w.label
    w = resolve_range(RelativeRange(unit="fiscal_year", offset=-1), now=now, tz="UTC", cal=NRF)
    assert (w.start, w.end) == (datetime(2024, 2, 4), datetime(2025, 2, 2))
    w = resolve_range(RelativeRange(unit="month", to_date=True), now=now, tz="UTC", cal=NRF)
    assert (w.start, w.end) == (datetime(2025, 3, 2), datetime(2025, 3, 15, 12))


MODEL = """
semantic_model: {id: retail_test, version: 1}
entities:
  - {id: days, table: days, key: day_id}
calendars:
  - {id: nrf, fiscal_year_start: "02-01", week_start: sunday, retail_pattern: "4-5-4", retail_year_end: nearest, timezone: UTC}
metrics:
  - id: day_count
    label: Day count
    owner: test
    type: sum
    entity: days
    expression: days.one
    time: {column: days.ts, timezone: UTC}
    calendar: nrf
    unit: count
"""


@pytest.fixture(scope="module")
def sources(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    w = tmp_path_factory.mktemp("retail")
    rows = [
        (i, (datetime(2022, 12, 1) + timedelta(days=i)).strftime("%Y-%m-%d 10:00:00"), 1)
        for i in range(1600)
    ]
    sq = w / "r.sqlite"
    con = sqlite3.connect(sq)
    con.execute(
        "CREATE TABLE days (day_id INTEGER PRIMARY KEY, ts TIMESTAMP NOT NULL, one INTEGER NOT NULL)"
    )
    con.executemany("INSERT INTO days VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()
    dd = w / "r.duckdb"
    dcon = duckdb.connect(str(dd))
    dcon.execute(
        "CREATE TABLE days (day_id INTEGER PRIMARY KEY, ts TIMESTAMP NOT NULL, one INTEGER NOT NULL)"
    )
    dcon.executemany("INSERT INTO days VALUES (?, ?, ?)", rows)
    dcon.close()
    return {"sqlite": SQLiteConnector("s", sq), "duckdb": DuckDBConnector("d", Path(dd))}


@pytest.mark.parametrize("kind", ["sqlite", "duckdb"])
def test_compiled_buckets_count_the_days_of_each_retail_period(
    sources: dict[str, object], kind: str
) -> None:
    conn = sources[kind]
    model = load_model_text(MODEL)
    now = datetime(2026, 3, 20, 9, tzinfo=ZoneInfo("UTC"))
    opts = CompileOptions(dialect=kind, timezone="UTC", now=now)  # type: ignore[arg-type]
    q = MetricQuery(
        metrics=("day_count",),
        time=TimeSpec(range=RelativeRange(unit="fiscal_year", offset=-1), grain="month"),
    )
    cq = compile_metric_query(model, q, opts)
    res = conn.execute(cq, OperationScope())  # type: ignore[attr-defined]
    got = [(str(r[0])[:10], int(r[1])) for r in res.rows]
    starts = retail_periods(2025, NRF)
    want = [(a.date().isoformat(), (b - a).days) for a, b in pairwise(starts)]
    assert got == want  # 12 periods of 28/35/28 days, FY2025
    assert any("4-5-4 retail periods" in a for a in cq.assumptions)
    q2 = MetricQuery(
        metrics=("day_count",), time=TimeSpec(range=RelativeRange(unit="fiscal_quarter", offset=-1))
    )
    total = conn.execute(compile_metric_query(model, q2, opts), OperationScope()).rows[0][0]  # type: ignore[attr-defined]
    assert int(total) == 91  # 13 weeks
    q3 = MetricQuery(
        metrics=("day_count",), time=TimeSpec(range=RelativeRange(unit="fiscal_year", offset=-3))
    )
    assert (
        int(conn.execute(compile_metric_query(model, q3, opts), OperationScope()).rows[0][0]) == 371
    )  # type: ignore[attr-defined]


def test_retail_grain_without_a_window_is_refused() -> None:
    model = load_model_text(MODEL)
    opts = CompileOptions(
        dialect="sqlite", timezone="UTC", now=datetime(2026, 3, 20, tzinfo=ZoneInfo("UTC"))
    )
    with pytest.raises(CompileError) as e:
        compile_metric_query(
            model, MetricQuery(metrics=("day_count",), time=TimeSpec(grain="month")), opts
        )
    assert e.value.code == "IF-COMPILE-TIME"
    ok = TimeSpec(
        range=AbsoluteRange(start=datetime(2025, 2, 2), end=datetime(2025, 5, 4)), grain="month"
    )
    sql = compile_metric_query(
        model, MetricQuery(metrics=("day_count",), time=ok), opts
    ).sql.upper()
    assert sql.count("WHEN") == 6  # 3 periods, in the projection and in GROUP BY
