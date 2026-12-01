"""Calendar arithmetic (IF-SYS-026, ACC-M12): period starts and shifts on naive local
datetimes, including fiscal quarters/years and configurable week start.

All functions take and return *naive local* datetimes (wall-clock time in the zone the caller
works in). Zone conversion happens at the edges (see ``insightflow.compile.timeres``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from insightflow.semantic.model import Calendar

PeriodUnit = Literal[
    "hour", "day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year"
]
PERIOD_UNITS: tuple[PeriodUnit, ...] = (
    "hour",
    "day",
    "week",
    "month",
    "quarter",
    "year",
    "fiscal_quarter",
    "fiscal_year",
)


def _month_floor(dt: datetime) -> datetime:
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def add_months(dt: datetime, months: int) -> datetime:
    """Shift by whole months; the day is clamped to the target month's length."""
    total = dt.year * 12 + (dt.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    import calendar as _cal

    day = min(dt.day, _cal.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


RETAIL_UNITS = ("month", "fiscal_quarter", "fiscal_year")


def is_retail(unit: str, cal: Calendar | None) -> bool:
    return cal is not None and cal.retail_pattern is not None and unit in RETAIL_UNITS


def retail_year_end(year: int, cal: Calendar) -> datetime:
    """Last day (00:00) of the retail fiscal year that *starts* in calendar year ``year``."""
    import calendar as _cal

    fsm = cal.fiscal_start_month
    a_year, a_month = (year + 1, fsm - 1) if fsm > 1 else (year, 12)
    last_day = datetime(a_year, a_month, _cal.monthrange(a_year, a_month)[1])
    week_end = (0 if cal.week_start == "monday" else 6) - 1
    week_end %= 7  # Sunday (6) for Monday weeks, Saturday (5) for Sunday weeks
    before = last_day - timedelta(days=(last_day.weekday() - week_end) % 7)
    if cal.retail_year_end == "nearest" and (last_day - before).days > 3:
        return before + timedelta(days=7)
    return before


def retail_year_start(year: int, cal: Calendar) -> datetime:
    return retail_year_end(year - 1, cal) + timedelta(days=1)


def retail_year_of(dt: datetime, cal: Calendar) -> int:
    day = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    y = day.year
    while day < retail_year_start(y, cal):
        y -= 1
    while day >= retail_year_start(y + 1, cal):
        y += 1
    return y


def retail_periods(year: int, cal: Calendar) -> list[datetime]:
    """Starts of the 12 retail periods of fiscal year ``year`` plus the next year's start."""
    assert cal.retail_pattern is not None
    weeks = [int(w) for w in cal.retail_pattern.split("-")] * 4
    start, nxt = retail_year_start(year, cal), retail_year_start(year + 1, cal)
    if (nxt - start).days // 7 == 53:
        weeks[-1] += 1
    out, cur = [], start
    for w in weeks:
        out.append(cur)
        cur += timedelta(weeks=w)
    assert cur == nxt, (year, cur, nxt)
    return [*out, nxt]


def _retail_starts(unit: str, year: int, cal: Calendar) -> list[datetime]:
    p = retail_periods(year, cal)
    if unit == "month":
        return p[:12]
    if unit == "fiscal_quarter":
        return [p[0], p[3], p[6], p[9]]
    return [p[0]]


def retail_bounds(
    unit: str, start: datetime, end: datetime, cal: Calendar, *, limit: int
) -> list[tuple[datetime, datetime]]:
    """[start, end) of each retail period of ``unit`` overlapping [start, end), walking whole
    years (one ``retail_periods`` call per year). Raises ``ValueError`` past ``limit`` periods
    or outside the representable date range, before doing unbounded work."""
    try:
        y = retail_year_of(start, cal)
        starts = [s for s in _retail_starts(unit, y, cal) if s <= start]
        cur = starts[-1] if starts else retail_year_start(y, cal)
        out: list[tuple[datetime, datetime]] = []
        while cur < end:
            nxt_year = [s for s in _retail_starts(unit, y, cal) if s > cur]
            if not nxt_year:
                y += 1
                nxt = retail_year_start(y, cal)
            else:
                nxt = nxt_year[0]
            out.append((cur, nxt))
            if len(out) > limit:
                raise ValueError(f"more than {limit} retail periods in the window")
            cur = nxt
        return out
    except OverflowError as e:
        raise ValueError("the window is outside the supported calendar range") from e


def period_start(dt: datetime, unit: PeriodUnit, cal: Calendar) -> datetime:
    if is_retail(unit, cal):
        y = retail_year_of(dt, cal)
        return max(s for s in _retail_starts(unit, y, cal) if s <= dt)
    if unit == "hour":
        return dt.replace(minute=0, second=0, microsecond=0)
    day = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if unit == "day":
        return day
    if unit == "week":
        first = 0 if cal.week_start == "monday" else 6  # Python: Monday=0 .. Sunday=6
        return day - timedelta(days=(day.weekday() - first) % 7)
    if unit == "month":
        return _month_floor(dt)
    if unit == "quarter":
        m = _month_floor(dt)
        return add_months(m, -((m.month - 1) % 3))
    if unit == "year":
        return _month_floor(dt).replace(month=1)
    fy = cal.fiscal_start_month
    m = _month_floor(dt)
    offset = (m.month - fy) % 12
    if unit == "fiscal_year":
        return add_months(m, -offset)
    if unit == "fiscal_quarter":
        return add_months(m, -(offset % 3))
    raise ValueError(f"unknown period unit {unit!r}")


def shift(start: datetime, unit: PeriodUnit, n: int, cal: Calendar | None = None) -> datetime:
    """Shift a *period start* by ``n`` periods (retail periods when ``cal`` has a pattern)."""
    if cal is not None and is_retail(unit, cal):
        y = retail_year_of(start, cal)
        starts = _retail_starts(unit, y, cal)
        i = starts.index(start) + n
        while i < 0:
            y -= 1
            starts = _retail_starts(unit, y, cal)
            i += len(starts)
        while i >= len(starts):
            i -= len(starts)
            y += 1
            starts = _retail_starts(unit, y, cal)
        return starts[i]
    if unit == "hour":
        return start + timedelta(hours=n)
    if unit == "day":
        return start + timedelta(days=n)
    if unit == "week":
        return start + timedelta(weeks=n)
    if unit == "month":
        return add_months(start, n)
    if unit in ("quarter", "fiscal_quarter"):
        return add_months(start, 3 * n)
    if unit in ("year", "fiscal_year"):
        return add_months(start, 12 * n)
    raise ValueError(f"unknown period unit {unit!r}")


def fiscal_year_label(dt: datetime, cal: Calendar) -> str:
    """Indian-style label, e.g. FY2026-27 for a year starting April 2026; retail calendars
    name the year after the calendar year it starts in (FY2025 for NRF Feb 2025 - Jan 2026)."""
    if cal.retail_pattern is not None:
        return f"FY{retail_year_of(dt, cal)}"
    start = period_start(dt, "fiscal_year", cal)
    if cal.fiscal_start_month == 1:
        return f"FY{start.year}"
    return f"FY{start.year}-{(start.year + 1) % 100:02d}"
