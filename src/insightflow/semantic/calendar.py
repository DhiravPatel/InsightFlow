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


def period_start(dt: datetime, unit: PeriodUnit, cal: Calendar) -> datetime:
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


def shift(start: datetime, unit: PeriodUnit, n: int) -> datetime:
    """Shift a *period start* by ``n`` periods."""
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
    """Indian-style label, e.g. FY2026-27 for a year starting April 2026."""
    start = period_start(dt, "fiscal_year", cal)
    if cal.fiscal_start_month == 1:
        return f"FY{start.year}"
    return f"FY{start.year}-{(start.year + 1) % 100:02d}"
