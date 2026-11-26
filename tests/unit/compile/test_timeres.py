"""Time resolution (ACC-M12): principal timezone, fiscal calendar, equal elapsed time, DST."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

from insightflow.compile.timeres import resolve_range
from insightflow.errors import CompileError
from insightflow.ir.nodes import AbsoluteRange, RelativeRange
from insightflow.semantic.model import Calendar

IST = "Asia/Kolkata"
CAL = Calendar(id="in", fiscal_year_start="04-01", week_start="monday", timezone=IST)
NOW = datetime(2026, 11, 26, 14, 30, tzinfo=ZoneInfo(IST))  # Thursday


def r(**kw: object) -> tuple[datetime, datetime]:
    w = resolve_range(RelativeRange(**kw), now=NOW, tz=IST, cal=CAL)  # type: ignore[arg-type]
    return w.start, w.end


def test_current_and_previous_periods() -> None:
    assert r(unit="day") == (datetime(2026, 11, 26), datetime(2026, 11, 27))
    assert r(unit="day", offset=-1) == (datetime(2026, 11, 25), datetime(2026, 11, 26))
    assert r(unit="week") == (datetime(2026, 11, 23), datetime(2026, 11, 30))
    assert r(unit="month", offset=-1) == (datetime(2026, 10, 1), datetime(2026, 11, 1))
    assert r(unit="quarter") == (datetime(2026, 10, 1), datetime(2027, 1, 1))
    assert r(unit="fiscal_quarter", offset=-1) == (datetime(2026, 7, 1), datetime(2026, 10, 1))
    assert r(unit="fiscal_year") == (datetime(2026, 4, 1), datetime(2027, 4, 1))
    assert r(unit="day", count=7) == (datetime(2026, 11, 20), datetime(2026, 11, 27))


def test_to_date_aligns_equal_elapsed_time() -> None:
    assert r(unit="month", to_date=True) == (datetime(2026, 11, 1), datetime(2026, 11, 26, 14, 30))
    # Last month cut at the same elapsed time (25 days 14:30) -> Oct 26 14:30.
    assert r(unit="month", offset=-1, to_date=True) == (
        datetime(2026, 10, 1),
        datetime(2026, 10, 26, 14, 30),
    )
    # February is shorter than the elapsed time of a 31-day month: clamp to month end.
    late = datetime(2026, 3, 31, 12, tzinfo=ZoneInfo(IST))
    w = resolve_range(
        RelativeRange(unit="month", offset=-1, to_date=True), now=late, tz=IST, cal=CAL
    )
    assert (w.start, w.end) == (datetime(2026, 2, 1), datetime(2026, 3, 1))


def test_now_is_interpreted_in_the_principal_timezone() -> None:
    utc_now = datetime(2026, 11, 26, 20, 0, tzinfo=ZoneInfo("UTC"))  # already Nov 27 in IST
    w = resolve_range(RelativeRange(unit="day"), now=utc_now, tz=IST, cal=CAL)
    assert w.start == datetime(2026, 11, 27)


def test_window_conversion_handles_dst() -> None:
    ny = "America/New_York"
    w = resolve_range(AbsoluteRange(start=date(2026, 3, 8), end=date(2026, 3, 9)),
                      now=NOW, tz=ny, cal=CAL).to_zone("UTC")  # fmt: skip
    assert (w.start, w.end) == (datetime(2026, 3, 8, 5), datetime(2026, 3, 9, 4))  # 23-hour day


def test_errors() -> None:
    with pytest.raises(CompileError, match="aware"):
        resolve_range(RelativeRange(unit="day"), now=datetime(2026, 1, 1), tz=IST, cal=CAL)
    start_of_month = datetime(2026, 11, 1, 0, 0, tzinfo=ZoneInfo(IST))
    with pytest.raises(CompileError, match="empty"):
        resolve_range(
            RelativeRange(unit="month", to_date=True), now=start_of_month, tz=IST, cal=CAL
        )


def test_date_column_bounds() -> None:
    w = resolve_range(RelativeRange(unit="month", to_date=True), now=NOW, tz=IST, cal=CAL)
    assert w.as_dates() == (date(2026, 11, 1), date(2026, 11, 27))


@given(
    st.datetimes(min_value=datetime(2000, 1, 2), max_value=datetime(2090, 1, 1),
                 timezones=st.just(ZoneInfo("UTC"))),
    st.sampled_from(["day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year"]),
    st.integers(min_value=-24, max_value=0),
    st.integers(min_value=1, max_value=6),
)  # fmt: skip
def test_window_properties(now: datetime, unit: str, offset: int, count: int) -> None:
    w = resolve_range(
        RelativeRange(unit=unit, offset=offset, count=count), now=now, tz=IST, cal=CAL
    )  # type: ignore[arg-type]
    local_now = now.astimezone(ZoneInfo(IST)).replace(tzinfo=None)
    assert w.start < w.end
    if offset == 0:
        assert w.start <= local_now < w.end
    else:
        assert w.end <= local_now
