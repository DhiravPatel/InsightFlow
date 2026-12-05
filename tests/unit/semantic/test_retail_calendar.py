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


# -- review hardening: zones, DATE columns, boundaries, snapshots, caps, FY labels ---------

ZONED = """
semantic_model: {id: retail_zoned, version: 1}
entities:
  - {id: ev, table: ev, key: ev_id}
  - {id: dd, table: dd, key: dd_id}
  - {id: subs, table: subs, key: sub_id}
calendars:
  - {id: gregorian, fiscal_year_start: "04-01"}
  - {id: nrf, fiscal_year_start: "02-01", week_start: sunday, retail_pattern: "4-5-4", retail_year_end: nearest}
metrics:
  - {id: ev_value, label: Event value, owner: t, type: sum, entity: ev, expression: ev.v,
     time: {column: ev.ts, timezone: Asia/Kolkata}, calendar: nrf, unit: count}
  - {id: day_value, label: Day value, owner: t, type: sum, entity: dd, expression: dd.v,
     time: {column: dd.d, timezone: Asia/Kolkata, type: date}, calendar: nrf, unit: count}
  - {id: active_subs, label: Active subscriptions, owner: t, type: count, entity: subs,
     expression: subs.sub_id, snapshot: {valid_from: subs.started_at, valid_to: subs.ended_at},
     time: {column: subs.started_at, timezone: Asia/Kolkata}, calendar: nrf, unit: count}
"""
ASKER = "America/New_York"  # west of the columns' zone: boundaries fall mid-day there
WINDOW = AbsoluteRange(start=datetime(2025, 2, 2), end=datetime(2025, 8, 3))  # 6 periods


def _local_period(local: datetime, starts: list[datetime]) -> date:
    return max(s for s in starts if s <= local).date()


@pytest.fixture(scope="module")
def zoned(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    """Events every 7 hours with distinct weights (so a row moving across a boundary changes
    the numbers), several exactly on a period boundary in the asker's zone; one dated row
    per day with a distinct weight; subscriptions with staggered lifetimes."""
    ist, ny = ZoneInfo("Asia/Kolkata"), ZoneInfo(ASKER)
    ev, t, i = [], datetime(2025, 1, 25), 0
    while t < datetime(2025, 8, 10):
        ev.append((i, t, i % 97 + 1))
        t += timedelta(hours=7)
        i += 1
    for b in retail_periods(2025, NRF)[:8]:  # rows exactly at the asker's period starts
        at = b.replace(tzinfo=ny).astimezone(ist).replace(tzinfo=None)
        ev.append((i, at, 1000))
        i += 1
    days = [(k, date(2025, 1, 20) + timedelta(days=k), k + 1) for k in range(220)]
    subs = [
        (k, datetime(2025, 1, 1) + timedelta(days=9 * k, hours=k % 24),
         None if k % 3 == 0 else datetime(2025, 1, 1) + timedelta(days=9 * k + 40 + k))
        for k in range(30)
    ]  # fmt: skip
    path = tmp_path_factory.mktemp("zoned") / "z.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE ev (ev_id INTEGER, ts TIMESTAMP, v INTEGER)")
    con.executemany("INSERT INTO ev VALUES (?, ?, ?)", ev)
    con.execute("CREATE TABLE dd (dd_id INTEGER, d DATE, v INTEGER)")
    con.executemany("INSERT INTO dd VALUES (?, ?, ?)", days)
    con.execute("CREATE TABLE subs (sub_id INTEGER, started_at TIMESTAMP, ended_at TIMESTAMP)")
    con.executemany("INSERT INTO subs VALUES (?, ?, ?)", subs)
    con.close()
    return {"conn": DuckDBConnector("z", path), "ev": ev, "days": days, "subs": subs}


def _run(zoned: dict[str, object], metric: str, grain: str = "month") -> list[tuple[str, int]]:
    model = load_model_text(ZONED)
    opts = CompileOptions(dialect="duckdb", timezone=ASKER,
                          now=datetime(2025, 12, 1, tzinfo=ZoneInfo("UTC")))  # fmt: skip
    q = MetricQuery(metrics=(metric,), time=TimeSpec(range=WINDOW, grain=grain))
    res = zoned["conn"].execute(compile_metric_query(model, q, opts), OperationScope())  # type: ignore[attr-defined]
    return [(str(r[0])[:10], int(r[1])) for r in res.rows]


def test_timestamp_rows_land_in_the_period_containing_their_instant(
    zoned: dict[str, object],
) -> None:
    ist, ny = ZoneInfo("Asia/Kolkata"), ZoneInfo(ASKER)
    starts = retail_periods(2025, NRF)
    want: dict[date, int] = {}
    for _i, ts, v in zoned["ev"]:  # type: ignore[attr-defined]
        local = ts.replace(tzinfo=ist).astimezone(ny).replace(tzinfo=None)
        if WINDOW.start <= local < WINDOW.end:
            p = _local_period(local, starts)
            want[p] = want.get(p, 0) + v
    got = _run(zoned, "ev_value")
    assert got == sorted((p.isoformat(), v) for p, v in want.items())
    assert len(got) == 6


def test_date_rows_are_bucketed_by_their_own_date_with_no_overlap(
    zoned: dict[str, object],
) -> None:
    starts = retail_periods(2025, NRF)
    got = dict(_run(zoned, "day_value"))
    for p0, p1 in pairwise(starts[:7]):  # each period holds exactly its own dates
        want = sum(v for _k, d, v in zoned["days"] if p0.date() <= d < p1.date())  # type: ignore[attr-defined]
        assert got[p0.date().isoformat()] == want, p0
    # The asker's window ends at 00:00 New York = 09:30 IST, so the time filter keeps the
    # partial IST day 2025-08-03; it is labelled with its own (next) period, never folded in.
    edge = {k: v for k, v in got.items() if k not in {s.date().isoformat() for s in starts[:6]}}
    assert edge == {"2025-08-03": next(v for _k, d, v in zoned["days"] if d == date(2025, 8, 3))}  # type: ignore[attr-defined]
    # The period's first date is in that period, not the previous one (review finding).
    first_day = next(v for _k, d, v in zoned["days"] if d == date(2025, 3, 2))  # type: ignore[attr-defined]
    assert got["2025-03-02"] >= first_day


def test_point_in_time_retail_periods_match_the_flow_buckets(
    zoned: dict[str, object],
) -> None:
    ist, ny = ZoneInfo("Asia/Kolkata"), ZoneInfo(ASKER)
    got = _run(zoned, "active_subs")
    flow = [p for p, _v in _run(zoned, "ev_value")]
    assert [p for p, _v in got] == flow  # same labels, so ratios line up
    starts = retail_periods(2025, NRF)
    for (label, value), end in zip(got, starts[1:7], strict=True):
        as_of = end.replace(tzinfo=ny).astimezone(ist).replace(tzinfo=None)
        alive = sum(1 for _k, a, b in zoned["subs"] if a <= as_of and (b is None or b > as_of))  # type: ignore[attr-defined]
        assert value == alive, label


def test_wide_or_unbounded_retail_windows_fail_fast_as_compile_errors() -> None:
    import time

    model = load_model_text(ZONED)
    opts = CompileOptions(dialect="duckdb", timezone="UTC",
                          now=datetime(2025, 12, 1, tzinfo=ZoneInfo("UTC")))  # fmt: skip
    for rng in (
        AbsoluteRange(start=datetime(1900, 1, 1), end=datetime(2200, 1, 1)),
        AbsoluteRange(start=datetime(2020, 1, 1), end=datetime(9999, 12, 31)),
        RelativeRange(unit="fiscal_year", count=1200),
    ):
        t0 = time.perf_counter()
        with pytest.raises(CompileError) as e:
            compile_metric_query(
                model, MetricQuery(metrics=("ev_value",), time=TimeSpec(range=rng, grain="month")),
                opts,
            )  # fmt: skip
        assert e.value.code == "IF-COMPILE-TIME", rng
        assert time.perf_counter() - t0 < 2.0, rng


def test_fy_labels_resolve_to_retail_years() -> None:
    from insightflow.normalize.dates import TimeContext, find_times

    retail = TimeContext(today=date(2026, 3, 1), calendar=NRF)
    (m,) = find_times("net sales fy2023", retail)
    assert (m.range.start, m.range.end) == (date(2023, 1, 29), date(2024, 2, 4))  # 53 weeks
    plain = TimeContext(today=date(2026, 3, 1), fiscal_start_month=4)
    (m2,) = find_times("net sales fy2023", plain)
    assert (m2.range.start, m2.range.end) == (date(2023, 4, 1), date(2024, 4, 1))


def test_agent_windows_use_the_metric_calendar_not_the_first_one(
    zoned: dict[str, object],
) -> None:
    from insightflow.agent.templates import Request, measure

    model = load_model_text(ZONED)  # the Gregorian calendar is listed first
    now = datetime(2025, 4, 20, 12, tzinfo=ZoneInfo("UTC"))
    req = Request(question="q", persona="vp", model=model, metrics=["ev_value"], dimensions=[],
                  times=[], cues=set(), tz=ASKER, now=now, locale="en-IN", level="L6")  # fmt: skip
    assert req.calendar().id == "nrf"
    w = req.window(RelativeRange(unit="month", offset=-1))
    assert (w.start, w.end) == (datetime(2025, 3, 2), datetime(2025, 4, 6))  # 5-week period

    class Tools:
        def metric_query(self, q: MetricQuery, purpose: str) -> object:
            opts = CompileOptions(dialect="duckdb", timezone=ASKER, now=now)
            cq = compile_metric_query(model, q, opts)
            res = zoned["conn"].execute(cq, OperationScope())  # type: ignore[attr-defined]
            names = [c.name for c in cq.output]

            class R:
                hidden: tuple[tuple[int, str], ...] = ()  # TabularResult (M29): no suppression

                def records(self) -> list[dict[str, object]]:
                    return [dict(zip(names, r, strict=True)) for r in res.rows]

            return R()

    a, b = RelativeRange(unit="month", offset=-2), RelativeRange(unit="month", offset=-1)
    out_a, out_b = measure(req, Tools(), ("ev_value",), (), a, b)  # type: ignore[arg-type]
    by_period = dict(_run(zoned, "ev_value"))
    assert out_a[()]["ev_value"] == by_period["2025-02-02"]
    assert out_b[()]["ev_value"] == by_period["2025-03-02"]
