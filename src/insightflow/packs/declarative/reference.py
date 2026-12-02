"""Pure-Python golden-metric reference for declarative packs (IF-SYS-113-V02, ADR-045).

Each metric definition of the pack's semantic model is *interpreted* in Python over the
fixture rows: wide records follow many-to-one joins (missing parents are NULL, like the
compiler's LEFT JOIN), filters and expressions are evaluated with SQL semantics
(:mod:`.evaluate`), and aggregation, ratios, derived formulas, per-entity aggregation,
cohorts, time shifts, allocation, durations and point-in-time state use :mod:`refcalc`.
No code is shared with the SQL compiler, so a compiler defect shows up as a failed golden
test. What this cannot catch is a definition that is wrong in the model itself (the
hand-written RST/RTL references re-derive the card instead); ADR-045 records that limit.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from insightflow.packs.declarative.evaluate import evaluate
from insightflow.packs.framework import Dataset, Pack
from insightflow.packs.refcalc import Atomic, Formula, Record, as_float, compute, golden_set
from insightflow.semantic import ResolvedModel, load_model_text
from insightflow.semantic.lint import ResolvedMetric

PER_DAY = {"days": 1, "hours": 24, "minutes": 1440}


@dataclass
class Reference:
    ATOMICS: dict[str, Atomic]
    FORMULAS: dict[str, Formula]
    model: ResolvedModel
    _sources: dict[str, list[Record]]

    def sources(self, ds: Dataset) -> dict[str, list[Record]]:
        del ds
        return self._sources


def _months_before(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def _dt(v: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    return datetime.fromisoformat(str(v))


class _Builder:
    def __init__(self, pack: Pack, ds: Dataset) -> None:
        self.ds = ds
        self.rm = load_model_text(pack.model_text)
        self.m = self.rm.model
        self.ent_table = {e.id: e.table for e in self.m.entities}
        self.sources: dict[str, list[Record]] = {}
        self._wide: dict[str, list[dict[str, Any]]] = {}

    # -- records ----------------------------------------------------------------------

    def parents(self, entity: str) -> list[tuple[str, str, str, str]]:
        """(from_entity, from_col, to_entity, to_col) many-to-one steps reachable upward."""
        out, seen, todo = [], {entity}, [entity]
        while todo:
            cur = todo.pop(0)
            for j in self.m.joins:
                if j.status == "rejected":
                    continue
                le, lc = j.left.split(".")
                re_, rc = j.right.split(".")
                steps = []
                if j.cardinality in ("many_to_one", "one_to_one"):
                    steps.append((le, lc, re_, rc))
                if j.cardinality in ("one_to_many", "one_to_one"):
                    steps.append((re_, rc, le, lc))
                for a, ac, b, bc in steps:
                    if a == cur and b not in seen:
                        seen.add(b)
                        todo.append(b)
                        out.append((a, ac, b, bc))
        return out

    def wide(self, entity: str) -> list[dict[str, Any]]:
        if entity in self._wide:
            return self._wide[entity]
        rows = [
            {f"{entity}.{k}": v for k, v in r.items()}
            for r in self.ds.records(self.ent_table[entity])
        ]
        for a, ac, b, bc in self.parents(entity):
            idx = {r[bc]: r for r in self.ds.records(self.ent_table[b])}
            cols = self.ds.tables[self.ent_table[b]].columns
            for row in rows:
                p = idx.get(row.get(f"{a}.{ac}"))
                for c in cols:
                    row[f"{b}.{c}"] = p[c] if p is not None else None
        for d in self.m.dimensions:
            for row in rows:
                if d.column in row:
                    row[d.id] = row[d.column]
        self._wide[entity] = rows
        return rows

    def source(
        self, entity: str, time_col: str | None, share: tuple[str, str] | None = None
    ) -> str:
        """Records of ``entity`` with ``__ts`` from ``time_col``; with ``share`` = (parent
        key column on this entity, weight column) each row carries its allocation share."""
        name = f"{entity}@{time_col}" + (f"#{share[1]}" if share else "")
        if name in self.sources:
            return name
        rows = [dict(r) for r in self.wide(entity)]
        for r in rows:
            r["__ts"] = _dt(r.get(time_col)) if time_col else None
        if share is not None:
            key, weight = share
            tot: dict[Any, Decimal] = {}
            for r in rows:
                if r.get("__keep_share", True) and r.get(weight) is not None:
                    tot[r[key]] = tot.get(r[key], Decimal(0)) + Decimal(str(r[weight]))
            kept = []
            for r in rows:
                t = tot.get(r[key])
                if r.get(weight) is None or not t:
                    continue
                r["__share"] = Decimal(str(r[weight])) / t
                kept.append(r)
            rows = kept
        self.sources[name] = rows
        return name

    # -- metrics ----------------------------------------------------------------------

    def _keep(self, r: ResolvedMetric) -> Callable[[Record], bool]:
        filters = [f.ast for f in r.filters]
        return lambda rec: all(evaluate(f, rec) is True for f in filters)

    def _value(self, r: ResolvedMetric) -> Callable[[Record], Any] | None:
        mt = r.metric
        if r.duration is not None and mt.duration is not None:
            a, b = r.duration
            k = PER_DAY[mt.duration.unit]

            def dur(rec: Record) -> Any:
                x, y = (
                    _dt(rec.get(f"{a.entity}.{a.column}")),
                    _dt(rec.get(f"{b.entity}.{b.column}")),
                )
                if x is None or y is None:
                    return None
                return Decimal(str((y - x).total_seconds() / 86400 * k))

            return dur
        if mt.type == "count_distinct":
            key = f"{r.distinct_key.entity}.{r.distinct_key.column}" if r.distinct_key else None
            if key is not None:
                return lambda rec: rec.get(key)
            assert r.expression is not None
            ast = r.expression.ast
            return lambda rec: evaluate(ast, rec)
        if r.expression is not None:
            ast = r.expression.ast
            return lambda rec: evaluate(ast, rec)
        return None

    def _snapshot(
        self, r: ResolvedMetric
    ) -> Callable[[list[Record], datetime], Callable[[Record], bool]] | None:
        if r.snapshot is None:
            return None
        vf, vt, sd = r.snapshot
        if vf is not None:
            fk, tk = f"{vf.entity}.{vf.column}", (f"{vt.entity}.{vt.column}" if vt else None)

            def interval(rows: list[Record], as_of: datetime) -> Callable[[Record], bool]:
                del rows

                def keep(rec: Record) -> bool:
                    a = _dt(rec.get(fk))
                    if a is None or a > as_of:
                        return False
                    if tk is None:
                        return True
                    b = _dt(rec.get(tk))
                    return b is None or b > as_of

                return keep

            return interval
        assert sd is not None
        sk = f"{sd.entity}.{sd.column}"
        table_rows = self.ds.records(self.ent_table[sd.entity])

        def latest(rows: list[Record], as_of: datetime) -> Callable[[Record], bool]:
            del rows
            dates = [_dt(x[sd.column]) for x in table_rows if x[sd.column] is not None]
            cand = [d for d in dates if d is not None and d <= as_of]
            pick = max(cand) if cand else None
            return lambda rec: pick is not None and _dt(rec.get(sk)) == pick

        return latest

    def atomic(self, r: ResolvedMetric) -> Atomic:
        mt = r.metric
        assert r.base_entity is not None
        tcol = f"{r.time_column.entity}.{r.time_column.column}" if r.time_column else None
        reach = {r.base_entity} | {b for _a, _ac, b, _bc in self.parents(r.base_entity)}
        missing = set(r.entities) - reach
        if missing:
            raise ValueError(
                f"metric {mt.id}: the reference reads one row per {r.base_entity}; "
                f"{sorted(missing)} are not reachable many-to-one (set `entity:`)"
            )
        src = self.source(r.base_entity, tcol)
        agg: str = mt.type
        kw: dict[str, Any] = {}
        pe = mt.per_entity
        if pe is not None:
            keys = [f"{k.entity}.{k.column}" for k in r.entity_keys]

            def ent(rec: Record) -> Any:
                base = tuple(rec.get(k) for k in keys)
                return (*base, rec["__ts"].date()) if pe.per_day else base

            kw["entity"] = ent
            if agg == "count":
                agg = "entity_count"
                h = f"{r.having.entity}.{r.having.column}" if r.having else None
                kw["distinct"] = (lambda rec: rec.get(h)) if h else (lambda rec: 1)
                kw["min_distinct"] = pe.having_min if h else 1
            else:
                agg = "entity_sum"
        if mt.cohort is not None and r.cohort_column is not None:
            ck, months = (
                f"{r.cohort_column.entity}.{r.cohort_column.column}",
                mt.cohort.months_before_window,
            )

            def cohort(rec: Record, start: datetime) -> bool:
                v = rec.get(ck)
                if v is None:
                    return False
                cut = _months_before(start.date(), months)
                if isinstance(v, datetime) or (isinstance(v, str) and len(v) > 10):
                    # SQL compares a timestamp with the cut-off date at midnight
                    return bool(_dt(v) <= datetime(cut.year, cut.month, cut.day))  # type: ignore[operator]
                d = v if isinstance(v, date) else _dt(v).date()  # type: ignore[union-attr]
                return d <= cut

            kw["cohort"] = cohort
        alloc: list[str] = []
        for target, weight, share_filters, _label in r.allocations:
            fk = next(
                (
                    j
                    for j in self.m.joins
                    if j.left.startswith(f"{target}.") and j.right.startswith(f"{r.base_entity}.")
                ),
                None,
            )
            if fk is None:
                continue
            wkey = f"{weight.entity}.{weight.column}"
            name = self.source(target, tcol, share=(fk.left, wkey))
            if share_filters:  # rows that carry no share are not part of the split
                rows = [
                    x
                    for x in self.sources[name]
                    if all(evaluate(f.ast, x) is True for f in share_filters)
                ]
                tot: dict[Any, Decimal] = {}
                for x in rows:
                    tot[x[fk.left]] = tot.get(x[fk.left], Decimal(0)) + Decimal(str(x[wkey]))
                for x in rows:
                    x["__share"] = (
                        Decimal(str(x[wkey])) / tot[x[fk.left]] if tot[x[fk.left]] else Decimal(0)
                    )
                self.sources[name] = rows
            alloc.append(name)
        if agg in ("count_distinct", "min", "max"):  # fan-out safe: child records may carry dims
            for j in self.m.joins:
                child, parent = j.left.split(".")[0], j.right.split(".")[0]
                if parent == r.base_entity and j.cardinality == "many_to_one" and child != parent:
                    alloc.append(self.source(child, tcol))
        return Atomic(
            src,
            agg,
            self._keep(r),
            self._value(r),
            shift_days=mt.time_shift_days or 0,
            alloc=tuple(alloc),
            snapshot=self._snapshot(r),
            now=self.ds.now,
            snapshot_at_start=bool(mt.snapshot and mt.snapshot.at == "start"),
            q=0.5 if mt.type == "median" else mt.percentile,
            **kw,
        )

    def formula(self, r: ResolvedMetric) -> Formula:
        mt = r.metric
        comps = tuple(r.components)
        if mt.type == "ratio":
            num, den = comps

            def ratio(a: Any, b: Any) -> float:
                if float(b) == 0:
                    raise ZeroDivisionError
                return float(a) / float(b)

            return Formula((num, den), ratio)
        assert r.formula is not None
        ast = r.formula.ast
        ratio_m = re.fullmatch(
            r"\s*\(?\s*(\w+)\s*/\s*(\w+)\s*(?:-\s*1\s*\))?\s*(?:\*\s*[\d.]+)?\s*",
            mt.expression or "",
        )
        if ratio_m and {ratio_m.group(1), ratio_m.group(2)} == set(comps):
            comps = (ratio_m.group(1), ratio_m.group(2))  # numerator first (eval contract)
        names = list(comps)

        def fn(*vals: Any) -> Any:
            env = dict(zip(names, vals, strict=True))
            v = evaluate(ast, env)
            if v is None:
                raise ZeroDivisionError  # NULLIF / missing component -> NULL
            return float(v)

        coalesce_only = frozenset(
            c for c in comps if self.rm.metrics[c].atomic and self.rm.metrics[c].metric.additive
        )
        return Formula(comps, fn, coalesce=True, coalesce_only=coalesce_only)

    def build(self) -> Reference:
        atomics: dict[str, Atomic] = {}
        formulas: dict[str, Formula] = {}
        for mid, r in self.rm.metrics.items():
            if r.atomic:
                atomics[mid] = self.atomic(r)
            else:
                formulas[mid] = self.formula(r)
        return Reference(atomics, formulas, self.rm, self.sources)


_REFS: dict[tuple[str, str], Reference] = {}


def reference_for(pack: Pack, ds: Dataset) -> Reference:
    key = (pack.id, f"{ds.seed}:{ds.size}:{id(ds)}")
    if key not in _REFS:
        _REFS.clear() if len(_REFS) > 8 else None
        _REFS[key] = _Builder(pack, ds).build()
    return _REFS[key]


# -- golden metric tests (three per metric: scalar, breakdown, edge) --------------------------


def _month(d: datetime, k: int) -> datetime:
    y, m = divmod(d.year * 12 + d.month - 1 + k, 12)
    return datetime(y, m + 1, 1)


def golden_tests(pack: Pack, ds: Dataset) -> list[dict[str, Any]]:
    ref = reference_for(pack, ds)
    tz = pack.meta.get("timezone", "UTC")
    now = ds.now
    sep, oct_, aug = _month(now, -1), _month(now, 0), _month(now, -2)
    firsts = [r["__ts"] for src in ref._sources.values() for r in src[:1] if r.get("__ts")]
    start: datetime = min(firsts, default=now)
    before = (_month(start, -3), _month(start, 0))
    order = list(pack.meta.get("golden_breakdown", [d.id for d in ref.model.model.dimensions]))
    tests: list[dict[str, Any]] = []
    unsupported = set(pack.meta.get("unsupported_metrics") or {})
    for mid in ref.model.metrics:
        if mid in unsupported:
            continue
        dim = _breakdown_dim(ref, mid, order)
        if dim is None:
            continue
        tests += golden_set(
            mid,
            ref.ATOMICS,
            ref.FORMULAS,
            ref._sources,
            scalar=(aug, sep),
            breakdown=(sep, oct_, dim),
            edge=(before[0], before[1], None),
            timezone=tz,
        )
    return tests


def _breakdown_dim(ref: Reference, mid: str, order: list[str]) -> str | None:
    """The first dimension every atomic component reaches without fan-out."""
    atoms = _atoms(ref, mid)
    for d in order:
        if all(
            any(d in rows[0] for rows in [ref._sources[ref.ATOMICS[a].source]] if rows)
            for a in atoms
        ):
            return d
    return None


def _atoms(ref: Reference, mid: str) -> list[str]:
    if mid in ref.ATOMICS:
        return [mid]
    out: list[str] = []
    for c in ref.FORMULAS[mid].components:
        out += [a for a in _atoms(ref, c) if a not in out]
    return out


def scalar(pack: Pack, ds: Dataset, metric: str, a: datetime, b: datetime) -> Any:
    ref = reference_for(pack, ds)
    return as_float(compute(metric, ref.ATOMICS, ref.FORMULAS, ref._sources, a, b, ())[()])


def by(pack: Pack, ds: Dataset, metric: str, dim: str, a: datetime, b: datetime) -> dict[Any, Any]:
    ref = reference_for(pack, ds)
    return {
        g[0]: as_float(v)
        for g, v in compute(metric, ref.ATOMICS, ref.FORMULAS, ref._sources, a, b, (dim,)).items()
    }


__all__ = ["Reference", "by", "golden_tests", "reference_for", "scalar", "timedelta"]
