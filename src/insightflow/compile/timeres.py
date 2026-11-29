"""Resolve IR time ranges into concrete bounds (ACC-M12, IF-SYS-026).

* Relative ranges are resolved in the **principal's** timezone and the metric's calendar
  (fiscal year start, week start) against an explicit ``now`` (injected for determinism).
* ``to_date`` ranges end at the elapsed time of the current period; earlier periods are cut at
  the same elapsed time, so "this month vs last month" compares equal elapsed time.
* Bounds are half-open ``[start, end)`` and are converted to the zone the time column is
  recorded in before being bound as parameters.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from insightflow.errors import CompileError
from insightflow.ir.nodes import AbsoluteRange, RelativeRange
from insightflow.semantic.calendar import PeriodUnit, period_start, shift
from insightflow.semantic.model import Calendar


@dataclass(frozen=True, slots=True)
class Window:
    """Half-open window as naive wall-clock datetimes in ``tz``."""

    start: datetime
    end: datetime
    tz: str
    label: str

    def to_zone(self, target_tz: str) -> Window:
        if target_tz == self.tz:
            return self
        src, dst = ZoneInfo(self.tz), ZoneInfo(target_tz)

        def conv(dt: datetime) -> datetime:
            return dt.replace(tzinfo=src).astimezone(dst).replace(tzinfo=None)

        return Window(conv(self.start), conv(self.end), target_tz, self.label)

    def as_dates(self) -> tuple[date, date]:
        """For DATE columns: floor the start, ceil the end to whole days (end exclusive)."""
        end = self.end.date()
        if self.end.time() != datetime.min.time():
            end += timedelta(days=1)
        return self.start.date(), end


def _fmt(dt: datetime) -> str:
    return (
        dt.strftime("%Y-%m-%d")
        if dt.time() == datetime.min.time()
        else dt.strftime("%Y-%m-%d %H:%M")
    )


def resolve_range(
    rng: RelativeRange | AbsoluteRange, *, now: datetime, tz: str, cal: Calendar
) -> Window:
    if now.tzinfo is None:
        raise CompileError("`now` must be timezone-aware", code="IF-COMPILE-TIME")
    zone = ZoneInfo(tz)
    if isinstance(rng, AbsoluteRange):

        def as_dt(v: date | datetime) -> datetime:
            return v if isinstance(v, datetime) else datetime(v.year, v.month, v.day)

        s, e = as_dt(rng.start), as_dt(rng.end)
        return Window(s, e, tz, f"{_fmt(s)} to {_fmt(e)} (end exclusive, {tz})")

    unit: PeriodUnit = rng.unit
    local_now = now.astimezone(zone).replace(tzinfo=None)
    current = period_start(local_now, unit, cal)
    first = shift(current, unit, rng.offset - rng.count + 1, cal)
    end = shift(current, unit, rng.offset + 1, cal)
    label_unit = unit.replace("_", " ")
    if cal.retail_pattern is not None and unit == "month":
        label_unit = f"retail period ({cal.retail_pattern})"

    def ago(offset: int) -> str:
        if offset == 0:
            return f"current {label_unit}"
        if offset == -1:
            return f"previous {label_unit}"
        return f"{-offset} {label_unit}s ago"

    if rng.to_date:
        elapsed = local_now - current
        last_start = shift(current, unit, rng.offset, cal)
        last_len = shift(last_start, unit, 1, cal) - last_start
        end = last_start + min(elapsed, last_len)
        if end <= first:
            raise CompileError("to-date window is empty at this moment", code="IF-COMPILE-TIME")
        what = (
            f"{label_unit}-to-date"
            if rng.offset == 0
            else f"{ago(rng.offset)}, same elapsed time as the current {label_unit}"
        )
    elif rng.offset == 0 and rng.count == 1:
        what = f"current {label_unit}"
    elif rng.count == 1:
        what = ago(rng.offset)
    else:
        what = f"{rng.count} {label_unit}s ending with the {ago(rng.offset)}"
    return Window(first, end, tz, f"{what}: {_fmt(first)} to {_fmt(end)} (end exclusive, {tz})")
