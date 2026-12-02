"""Pure-Python metric reference used to compute golden-test expectations (IF-SYS-113-V02).

Independent of the SQL compiler: a pack describes each atomic metric as a filter and a value
over "wide" Python records (rows already joined to their many-to-one parents), and each
ratio/derived metric as a formula over atomics. Group semantics mirror SQL:

* an atomic ``sum`` over no rows is ``None`` (SQL NULL); ``count`` is 0;
* grouped results contain only groups that have rows;
* a ratio/derived result is computed per union of component groups; a missing component or a
  zero denominator gives ``None`` (NULL arithmetic and NULLIF);
* ``entity_count`` / ``entity_sum`` aggregate once per entity first (per group): count the
  entities with at least ``min_distinct`` distinct ``distinct`` values, or sum one value per
  entity (its maximum, matching the compiler's MAX);
* ``shift_days`` measures the window that many days earlier; ``cohort(row, window_start)``
  keeps only rows of entities that existed long enough before the window.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

Record = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Atomic:
    source: str
    agg: str  # sum | count | count_distinct | avg | min | max | median | percentile | entity_*
    keep: Callable[[Record], bool]
    value: Callable[[Record], Any] | None = None  # sum value, distinct key or entity value
    entity: Callable[[Record], Any] | None = None  # entity key for entity_* aggregations
    distinct: Callable[[Record], Any] | None = None  # entity_count: what must repeat
    min_distinct: int = 1
    shift_days: int = 0
    cohort: Callable[[Record, datetime], bool] | None = None
    #: Allocation sources (ACC-M08 rewrite): records of a child entity carrying ``__share``,
    #: the row's share of its parent; used when a requested dimension is only on the child.
    alloc: tuple[str, ...] = ()
    #: Point-in-time metrics: given the source rows and the as-of instant, the row filter
    #: replacing the window (interval state, or the latest snapshot before as-of).
    snapshot: Callable[[list[Record], datetime], Callable[[Record], bool]] | None = None
    #: Upper bound for as-of (the dataset's "now": state is never read from the future).
    now: datetime | None = None
    #: Read point-in-time state at the window start instead of its end.
    snapshot_at_start: bool = False
    #: median / percentile: the fraction (continuous interpolation, PERCENTILE_CONT).
    q: float | None = None


@dataclass(frozen=True, slots=True)
class Formula:
    components: tuple[str, ...]
    fn: Callable[..., Any]  # called with component values in order; never sees None
    #: ``derived`` metrics treat a missing/NULL additive component as 0 (ADR-025);
    #: ``ratio`` metrics do not.
    coalesce: bool = False
    #: When set, only these atomic components are coalesced (the compiler's rule: atomic
    #: and additive components only).
    coalesce_only: frozenset[str] | None = None


Group = tuple[Any, ...]


def _in(ts: datetime | None, start: datetime, end: datetime) -> bool:
    return ts is not None and start <= ts < end


def atomic(
    a: Atomic,
    rows: Iterable[Record],
    start: datetime,
    end: datetime,
    dims: Sequence[str],
) -> dict[Group, Any]:
    acc: dict[Group, Any] = {}
    seen: dict[Group, set[Any]] = {}
    per: dict[Group, dict[Any, Any]] = {}
    lo, hi = start - timedelta(days=a.shift_days), end - timedelta(days=a.shift_days)
    state = None
    if a.snapshot is not None:
        point = start if a.snapshot_at_start else end
        as_of = min(point, a.now) if a.now is not None else point
        state = a.snapshot(list(rows), as_of)
    vals: dict[Group, list[Any]] = {}
    for r in rows:
        if state is not None:
            if not state(r) or not a.keep(r):
                continue
        elif not _in(r["__ts"], lo, hi) or not a.keep(r):
            continue
        if a.cohort is not None and not a.cohort(r, start):
            continue
        g = tuple(r[d] for d in dims)
        if a.agg in ("entity_count", "entity_sum"):
            assert a.entity is not None
            ents = per.setdefault(g, {})
            k = a.entity(r)
            if a.agg == "entity_count":
                assert a.distinct is not None
                ents.setdefault(k, set()).add(a.distinct(r))
            else:
                assert a.value is not None
                v = a.value(r)
                ents[k] = v if k not in ents or ents[k] is None else max(ents[k], v)
            continue
        if a.agg in ("avg", "min", "max", "median", "percentile"):
            assert a.value is not None
            v = a.value(r)
            vals.setdefault(g, [])
            if v is not None:
                vals[g].append(Decimal(v) if not isinstance(v, Decimal) else v)
            continue
        if a.agg == "count":
            acc[g] = acc.get(g, 0) + 1
        elif a.agg == "count_distinct":
            assert a.value is not None
            seen.setdefault(g, set()).add(a.value(r))
            acc[g] = len(seen[g])
        else:
            assert a.value is not None
            v = a.value(r)
            if v is None:
                acc.setdefault(g, None)
                continue
            acc[g] = (acc.get(g) or Decimal(0)) + Decimal(v)
    for g, xs in vals.items():
        if not xs:
            acc[g] = None
        elif a.agg == "avg":
            acc[g] = sum(xs, Decimal(0)) / len(xs)
        elif a.agg in ("median", "percentile"):
            acc[g] = _quantile(xs, a.q if a.q is not None else 0.5)
        else:
            acc[g] = min(xs) if a.agg == "min" else max(xs)
    for g, ents in per.items():
        if a.agg == "entity_count":
            acc[g] = sum(1 for seen_ in ents.values() if len(seen_) >= a.min_distinct)
        else:
            nums = [Decimal(v) for v in ents.values() if v is not None]
            acc[g] = sum(nums, Decimal(0)) if nums else None
    if not dims and () not in acc:
        acc[()] = 0 if a.agg in ("count", "count_distinct", "entity_count") else None
    return acc


def _quantile(xs: list[Decimal], q: float) -> Decimal:
    """Linear interpolation between the two closest ranks (the PERCENTILE_CONT definition),
    written independently of the compiler's SQL."""
    ys = sorted(xs)
    pos = Decimal(str(q)) * (len(ys) - 1)
    lo = int(pos)  # pos >= 0
    hi = min(lo + 1, len(ys) - 1)
    return ys[lo] + (pos - lo) * (ys[hi] - ys[lo])


def _shared(value: Callable[[Record], Any]) -> Callable[[Record], Any]:
    def fn(r: Record) -> Any:
        v = value(r)
        return None if v is None else Decimal(v) * r["__share"]

    return fn


def compute(
    metric: str,
    atomics: dict[str, Atomic],
    formulas: dict[str, Formula],
    sources: dict[str, list[Record]],
    start: datetime,
    end: datetime,
    dims: Sequence[str],
) -> dict[Group, Any]:
    if metric in atomics:
        a = atomics[metric]
        rows = sources[a.source]
        if dims and rows and not all(d in rows[0] for d in dims):
            for alt in a.alloc:
                arows = sources[alt]
                if arows and all(d in arows[0] for d in dims):
                    if a.agg == "count_distinct":  # distinct keys need no share
                        return atomic(replace(a, source=alt), arows, start, end, dims)
                    assert a.value is not None
                    return atomic(
                        replace(a, source=alt, value=_shared(a.value)), arows, start, end, dims
                    )
        return atomic(a, rows, start, end, dims)
    f = formulas[metric]
    parts = [compute(c, atomics, formulas, sources, start, end, dims) for c in f.components]
    keys: set[Group] = set().union(*(p.keys() for p in parts))
    out: dict[Group, Any] = {}
    if not dims:
        keys = {()}
    for g in keys:
        vals = [p.get(g) for p in parts]
        if f.coalesce:
            vals = [
                (0 if v is None else v)
                if c in atomics and (f.coalesce_only is None or c in f.coalesce_only)
                else v
                for c, v in zip(f.components, vals, strict=True)
            ]
        if any(v is None for v in vals):
            out[g] = None
            continue
        try:
            out[g] = f.fn(*vals)
        except ZeroDivisionError:
            out[g] = None
    return out


def ratio(scale: float = 1.0) -> Callable[[Any, Any], float]:
    def fn(num: Any, den: Any) -> float:
        if den == 0:
            raise ZeroDivisionError
        return float(num) / float(den) * scale

    return fn


def as_float(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    return v


def golden_set(
    metric: str,
    atomics: dict[str, Atomic],
    formulas: dict[str, Formula],
    sources: dict[str, list[Record]],
    *,
    scalar: tuple[datetime, datetime],
    breakdown: tuple[datetime, datetime, str],
    edge: tuple[datetime, datetime, str | None],
    timezone: str,
) -> list[dict[str, Any]]:
    """Three golden tests (scalar, breakdown, edge/null) for one metric (XVI metric cards)."""

    def window(a: datetime, b: datetime) -> dict[str, str]:
        return {"start": a.isoformat(sep=" "), "end": b.isoformat(sep=" ")}

    tests: list[dict[str, Any]] = []
    s = compute(metric, atomics, formulas, sources, scalar[0], scalar[1], ())
    value = as_float(s[()])
    tests.append(
        {
            "id": f"{metric}.scalar",
            "metric": metric,
            "kind": "scalar",
            "time": window(*scalar),
            "timezone": timezone,
            "expected": {"value": value} if value is not None else {"rows": [[None]]},
        }
    )
    a, b, dim = breakdown
    rows = compute(metric, atomics, formulas, sources, a, b, (dim,))
    tests.append(
        {
            "id": f"{metric}.by_{dim}",
            "metric": metric,
            "kind": "breakdown",
            "dimensions": [dim],
            "time": window(a, b),
            "timezone": timezone,
            "expected": {"rows": [[g[0], as_float(v)] for g, v in sorted(rows.items(), key=_key)]},
        }
    )
    a, b, edim = edge
    dims_e = (edim,) if edim else ()
    rows = compute(metric, atomics, formulas, sources, a, b, dims_e)
    expected: dict[str, Any] = (
        {"rows": [[*g, as_float(v)] for g, v in sorted(rows.items(), key=_key)]}
        if edim
        else ({"value": as_float(rows[()])} if rows[()] is not None else {"rows": [[None]]})
    )
    tests.append(
        {
            "id": f"{metric}.edge",
            "metric": metric,
            "kind": "edge",
            "dimensions": list(dims_e),
            "time": window(a, b),
            "timezone": timezone,
            "expected": expected,
        }
    )
    return tests


def _key(item: tuple[Group, Any]) -> str:
    return repr([(x is None, str(x)) for x in item[0]])
