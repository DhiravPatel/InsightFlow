"""Seeded fixture generator driven by a pack's ``fixture.yaml`` (FX-01, FX-02, FX-04).

One ``random.Random(seed)`` and a fixed evaluation order make the output byte-identical for a
seed and size. Spec shape (see any ``packs/<id>/fixture.yaml``)::

    fixture:
      start: 2025-04-01            # first day with events
      end: 2026-10-15 12:00        # evaluation "now" (exclusive)
      events: {tiny: 900, small: 100000, medium: 1000000}   # driver-table rows
      seasonality: {weekday: {5: 1.4, 6: 1.3}, month_end: 1.1, growth: 0.12,
                    festivals: {2025-10-20: 1.8}}
      tables:                      # generated in this order
        <name>: {key: id, rows: [[...]], columns: [...]}          # static rows
        <name>: {key: id, count: 300 | "events/4", columns: {...}} # entity table
        <name>: {key: id, driver: true, time: col, columns: {...}} # one row per event
        <name>: {key: id, parent: <table>, per_parent: [1, 2, 3], columns: {...}}
        <name>: {key: id, daily: {for_each: <table>}, time: col, columns: {...}}
      quality: {table: t, test_flag: col, duplicate_flag: col, natural_key: col,
                loaded_at: col, late_rate: 0.002, duplicate_rate: 0.001}
      anomalies: [{name, kind: drop|spike, ...}]

Column generators (``null: p`` makes any of them optional)::

    {seq: true}                    1, 2, 3 ... (keys are implicit)
    {ref: table [, skew: 1.1]}     a key of ``table`` (Zipf-like skew optional)
    {choice: {a: 0.6, b: 0.4}} | {choice: [a, b]}
    {int: [lo, hi]} | {float: [lo, hi], round: 2} | {money: [lo, hi]}
    {flag: 0.03}                   boolean with that probability
    {const: v} | {format: "Guest {i}"}
    {event: true}                  the event timestamp (driver / daily tables)
    {after: col, minutes|hours|days: [lo, hi]}   a timestamp after another column
    {date_of: col}                 the date part of a timestamp column
    {parent: col}                  the parent row's column (child tables)
    {lookup: "table.col", by: fk_col}            a column of the referenced row
    {expr: "qty * price"}          arithmetic over this row's columns (SQL semantics)
    {null_unless: {col: [v1, v2]}} combined with any generator: NULL otherwise
"""

from __future__ import annotations

import bisect
import math
import random
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from insightflow.packs.declarative.evaluate import evaluate, parse
from insightflow.packs.framework import Dataset, Table

CENT = Decimal("0.01")


def _dt(v: Any) -> datetime:
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    return datetime.fromisoformat(str(v))


def _poisson(rng: random.Random, lam: float) -> int:
    if lam > 30:
        return max(0, round(rng.gauss(lam, math.sqrt(lam))))
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


class _Gen:
    def __init__(self, spec: Mapping[str, Any], seed: int, size: str) -> None:
        self.spec = spec
        self.rng = random.Random(seed)  # noqa: S311 - fixture data, not security
        self.size = size
        self.start = _dt(spec["start"])
        self.end = _dt(spec["end"])
        self.days = (self.end.date() - self.start.date()).days + 1
        self.events = int(spec["events"][size])
        self.tables: dict[str, list[dict[str, Any]]] = {}
        self.columns: dict[str, list[str]] = {}
        self.keys: dict[str, str] = {}
        self.by_key: dict[str, dict[Any, dict[str, Any]]] = {}
        self.truth: dict[str, Any] = {}
        self._cum: dict[tuple[str, float], list[float]] = {}

    # -- values -----------------------------------------------------------------------

    def _count(self, v: Any) -> int:
        if isinstance(v, int):
            return v
        num, _, den = str(v).partition("/")
        assert num.strip() == "events"
        return max(1, self.events // int(den or 1))

    def _ref(self, table: str, skew: float) -> Any:
        keys = [r[self.keys[table]] for r in self.tables[table]]
        if not skew:
            return self.rng.choice(keys)
        cum = self._cum.get((table, skew))
        if cum is None:
            acc, cum = 0.0, []
            for i in range(len(keys)):
                acc += 1.0 / (i + 1) ** skew
                cum.append(acc)
            self._cum[(table, skew)] = cum
        x = self.rng.random() * cum[-1]
        return keys[bisect.bisect_left(cum, x)]

    def value(self, g: Mapping[str, Any], row: dict[str, Any], ctx: dict[str, Any]) -> Any:
        rng = self.rng
        cond = g.get("null_unless")
        if cond and not all(row.get(c) in vals for c, vals in cond.items()):
            return None
        if g.get("requires") and row.get(g["requires"]) is None:
            return None
        p_null = g.get("null", g.get(None))  # type: ignore[call-overload]  # YAML: `null:` key is None
        if p_null and rng.random() < float(p_null):
            return None
        if "seq" in g:
            return ctx["i"]
        if "ref" in g:
            return self._ref(g["ref"], float(g.get("skew", 0)))
        if "choice" in g:
            c = g["choice"]
            if isinstance(c, Mapping):
                return rng.choices(list(c), weights=[float(w) for w in c.values()])[0]
            return rng.choice(list(c))
        if "int" in g:
            lo, hi = g["int"]
            return rng.randint(int(lo), int(hi))
        if "float" in g:
            lo, hi = g["float"]
            return round(rng.uniform(float(lo), float(hi)), int(g.get("round", 2)))
        if "money" in g:
            lo, hi = g["money"]
            return (Decimal(rng.randint(int(lo * 100), int(hi * 100))) / 100).quantize(CENT)
        if "flag" in g:
            return rng.random() < float(g["flag"])
        if "const" in g:
            return g["const"]
        if "format" in g:
            return str(g["format"]).format(i=ctx["i"], **{k: v for k, v in row.items()})
        if "event" in g:
            return ctx["ts"]
        if "after" in g:
            base = row.get(g["after"])
            if base is None:
                return None
            for unit in ("minutes", "hours", "days"):
                if unit in g:
                    lo, hi = g[unit]
                    when = _dt(base) + timedelta(**{unit: rng.uniform(float(lo), float(hi))})
                    when = when.replace(microsecond=0)
                    return when if when < self.end else None  # not yet happened
            raise ValueError(f"after needs minutes/hours/days: {g}")
        if "date_of" in g:
            v = row.get(g["date_of"])
            return None if v is None else _dt(v).date()
        if "parent" in g:
            return ctx["parent"][g["parent"]]
        if "lookup" in g:
            table, col = str(g["lookup"]).split(".")
            ref = self.by_key[table].get(row.get(g["by"]))
            return None if ref is None else ref[col]
        if "expr" in g:
            v = evaluate(parse(str(g["expr"])), row)
            if isinstance(v, Decimal):
                v = v.quantize(Decimal(1) / (10 ** int(g.get("round", 2))))
            return v
        raise ValueError(f"unknown column generator {dict(g)}")

    def row(self, cols: Mapping[str, Any], ctx: dict[str, Any], key: str) -> dict[str, Any]:
        r: dict[str, Any] = {key: ctx["i"]}
        for name, g in cols.items():
            r[name] = self.value(g, r, ctx)
        return r

    # -- time -------------------------------------------------------------------------

    def _rate(self, day: date, d: int) -> float:
        s = self.spec.get("seasonality", {})
        f = float(s.get("weekday", {}).get(day.weekday(), 1.0))
        f *= float(s.get("month_end", 1.0)) if day.day >= 28 else 1.0
        fest = {str(k): float(v) for k, v in (s.get("festivals") or {}).items()}
        f *= fest.get(day.isoformat(), 1.0)
        return f * (1 + float(s.get("growth", 0.0)) * d / self.days)

    def _event_times(self, n_target: int, hours: tuple[int, int]) -> list[datetime]:
        weights = [self._rate(self.start.date() + timedelta(days=d), d) for d in range(self.days)]
        base = n_target / sum(weights)
        out = []
        for d, w in enumerate(weights):
            day = self.start.date() + timedelta(days=d)
            for _ in range(_poisson(self.rng, base * w)):
                ts = datetime(day.year, day.month, day.day, self.rng.randint(*hours),
                              self.rng.randint(0, 59), self.rng.randint(0, 59))  # fmt: skip
                if ts < self.end:
                    out.append(ts)
        return out

    # -- anomalies --------------------------------------------------------------------

    def _anomalies(self, table: str) -> list[dict[str, Any]]:
        return [a for a in self.spec.get("anomalies", []) if a["table"] == table]

    def _in_week(self, a: Mapping[str, Any], ts: Any) -> bool:
        if ts is None:
            return False
        start = date.fromisoformat(str(a["week"]))
        return start <= _dt(ts).date() < start + timedelta(days=7)

    # -- tables -----------------------------------------------------------------------

    def build(self) -> None:
        for name, t in self.spec["tables"].items():
            key = t.get("key", "id")
            self.keys[name] = key
            cols: Mapping[str, Any] = t.get("columns", {})
            rows: list[dict[str, Any]] = []
            if "rows" in t:
                names = list(t["columns"])
                rows = [dict(zip(names, r, strict=True)) for r in t["rows"]]
                self.columns[name] = names
            else:
                self.columns[name] = [key, *cols]
                if "count" in t:
                    for i in range(1, self._count(t["count"]) + 1):
                        rows.append(self.row(cols, {"i": i}, key))
                elif t.get("driver"):
                    hours = tuple(t.get("hours", (8, 21)))
                    times = self._event_times(self.events, (int(hours[0]), int(hours[1])))
                    rows = self._events(name, cols, key, times, t)
                elif "parent" in t:
                    rows = self._children(name, t, cols, key)
                elif "daily" in t:
                    rows = self._daily(name, t, cols, key)
                elif "ledger" in t:
                    self.columns[name] += ["change_type", "effective_at", "delta"]
                    rows = self._ledger(name, t, cols, key)
                else:
                    raise ValueError(f"table {name}: no rows/count/driver/parent/daily")
            self.tables[name] = rows
            self.by_key[name] = {r[key]: r for r in rows}

    def _drop(self, name: str, row: dict[str, Any], ts: Any) -> bool:
        for a in self._anomalies(name):
            if a["kind"] == "drop" and row.get(a["column"]) == a["member"] and self._in_week(a, ts):
                pct = self.truth.setdefault(a["name"], {}).get("injected_drop_pct")
                if pct is None:
                    lo, hi = a.get("pct", (0.18, 0.30))
                    pct = round(self.rng.uniform(float(lo), float(hi)) * 100, 2)
                    self.truth[a["name"]].update(
                        {"injected_drop_pct": pct, "week_start": str(a["week"]), **a["truth"]}
                    )
                return bool(self.rng.random() < float(pct) / 100)
        return False

    def _events(
        self, name: str, cols: Mapping[str, Any], key: str, times: list[datetime], t: Any
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for ts in times:
            r = self.row(cols, {"i": len(rows) + 1, "ts": ts}, key)
            if not self._drop(name, r, ts):
                rows.append(r)
        for i, r in enumerate(rows, start=1):  # keys stay dense after drops
            r[key] = i
        return rows

    def _children(
        self, name: str, t: Mapping[str, Any], cols: Mapping[str, Any], key: str
    ) -> list[dict[str, Any]]:
        parent = t["parent"]
        ptime = t.get("parent_time")
        counts = list(t.get("per_parent", [1]))
        rows: list[dict[str, Any]] = []
        spikes = [a for a in self._anomalies(name) if a["kind"] == "spike"]
        where = t.get("parent_where") or {}
        for p in self.tables[parent]:
            if any(p.get(c) not in vals for c, vals in where.items()):
                continue
            ts = p.get(ptime) if ptime else None
            n = self.rng.choice(counts)
            for _ in range(n):
                ctx = {"i": len(rows) + 1, "parent": p, "ts": ts}
                r = self.row(cols, ctx, key)
                if not self._drop(name, r, ts):
                    rows.append(r)
            for a in spikes:
                if "column" in a and p.get(a["column"]) != a["member"]:
                    continue  # a spike concentrated in one parent member
                if self._in_week(a, ts) and self.rng.random() < float(a.get("rate", 0.3)):
                    ctx = {"i": len(rows) + 1, "parent": p, "ts": ts}
                    r = self.row(
                        {**cols, **{c: {"const": v} for c, v in a["set"].items()}}, ctx, key
                    )
                    for c, g in cols.items():  # re-derive columns that depend on the override
                        if "lookup" in g or "expr" in g:
                            r[c] = self.value(g, r, ctx)
                    rows.append(r)
                    self.truth.setdefault(a["name"], {"week_start": str(a["week"]), **a["truth"]})
        return rows

    def _ledger(
        self, name: str, t: Mapping[str, Any], cols: Mapping[str, Any], key: str
    ) -> list[dict[str, Any]]:
        """Balance movements per parent: an opening row (+base at start), in-life steps up or
        down, and a closing row (-running balance at end). The running sum of ``delta`` up to
        any instant is the parent's balance then, so stock metrics (MRR as of a date) and
        movement metrics (new / expansion / contraction / churn) always agree."""
        lg = t["ledger"]
        up = set(lg.get("up", ()))
        types = lg["types"]
        rows: list[dict[str, Any]] = []
        anomalies = self._anomalies(name)

        def emit(p: dict[str, Any], kind: str, when: datetime, delta: Decimal) -> None:
            ctx = {"i": len(rows) + 1, "parent": p, "ts": when}
            r = self.row(cols, ctx, key)
            r.update({"change_type": kind, "effective_at": when, "delta": delta})
            rows.append(r)

        for p in self.tables[lg["parent"]]:
            start, end = p.get(lg["start"]), p.get(lg.get("end", ""))
            if start is None:
                continue
            start = _dt(start)
            stop = _dt(end) if end is not None else self.end
            for a in anomalies:  # concentrated churn in one member during one week
                if a["kind"] == "drop" and p.get(a["column"]) == a["member"]:
                    wk = datetime.fromisoformat(str(a["week"]))
                    if start < wk < stop and self._drop(name, p, wk):
                        when = wk + timedelta(hours=self.rng.randint(1, 160))
                        stop = min(stop, when)
                        end = stop
            balance = Decimal(str(p[lg["base"]])).quantize(CENT)
            emit(p, lg.get("open_type", "new"), start, balance)
            n = self.rng.choice(list(lg.get("steps", [0])))
            span = (stop - start).total_seconds()
            times = sorted(start + timedelta(seconds=self.rng.uniform(0, span)) for _ in range(n))
            for a in anomalies:
                if a["kind"] == "spike" and p.get(a["column"]) == a["member"]:
                    wk = datetime.fromisoformat(str(a["week"]))
                    if start < wk < stop and self.rng.random() < float(a.get("rate", 0.3)):
                        times.append(wk + timedelta(hours=self.rng.randint(1, 160)))
                        self.truth.setdefault(
                            a["name"], {"week_start": str(a["week"]), **a["truth"]}
                        )
            lo, hi = lg.get("magnitude", (0.05, 0.3))
            for when in sorted(times):
                if when >= stop or when >= self.end:
                    continue
                spike = any(
                    a["kind"] == "spike"
                    and self._in_week(a, when)
                    and p.get(a["column"]) == a["member"]
                    for a in anomalies
                )
                kind = (
                    sorted(up)[0]
                    if spike
                    else self.rng.choices(list(types), weights=[float(w) for w in types.values()])[
                        0
                    ]
                )
                frac = Decimal(
                    str(round(self.rng.uniform(float(lo), float(hi)) * (3 if spike else 1), 3))
                )
                step = (balance * frac).quantize(CENT)
                if kind not in up:
                    step = -min(step, (balance * Decimal("0.5")).quantize(CENT))
                balance += step
                emit(p, kind, when.replace(microsecond=0), step)
            if end is not None and stop < self.end:
                emit(p, lg.get("close_type", "cancel"), stop.replace(microsecond=0), -balance)
                p[lg["end"]] = stop.replace(microsecond=0)  # parent end follows a forced churn
        return rows

    def _daily(
        self, name: str, t: Mapping[str, Any], cols: Mapping[str, Any], key: str
    ) -> list[dict[str, Any]]:
        """One row per member of ``for_each`` per day (traffic, stock snapshots, ad stats)."""
        spec = t["daily"]
        members = self.tables[spec["for_each"]]
        every = int(spec.get("every_days", 1))
        rows: list[dict[str, Any]] = []
        for d in range(0, self.days, every):
            day = self.start.date() + timedelta(days=d)
            ts = datetime(day.year, day.month, day.day)
            if ts >= self.end:
                break
            scale = self._rate(day, d)
            within = spec.get("within")
            for m in members:
                if within:
                    a, b = m.get(within["start"]), m.get(within.get("end", ""))
                    if a is None or _dt(a) > ts or (b is not None and _dt(b) <= ts):
                        continue
                if (
                    "probability" in spec
                    and self.rng.random() >= float(spec["probability"]) * scale
                ):
                    continue
                ctx = {"i": len(rows) + 1, "parent": m, "ts": ts, "scale": scale}
                r = self.row(cols, ctx, key)
                for c, g in cols.items():
                    if g.get("scaled") and isinstance(r.get(c), int):
                        r[c] = round(r[c] * scale)
                if not self._drop(name, r, ts):
                    rows.append(r)
        return rows

    # -- data quality (FX-01) ---------------------------------------------------------

    def derive(self) -> None:
        """``derive: [{table, column, min_of: "facts.col", by: fk_col, where: {col: [v]}}]``:
        e.g. a customer's first order time, from the generated orders."""
        for d in self.spec.get("derive", []):
            ftable, fcol = str(d["min_of"]).split(".")
            first: dict[Any, Any] = {}
            for r in self.tables[ftable]:
                if any(r.get(c) not in vals for c, vals in (d.get("where") or {}).items()):
                    continue
                k, v = r.get(d["by"]), r.get(fcol)
                if k is not None and v is not None and (k not in first or v < first[k]):
                    first[k] = v
            key = self.keys[d["table"]]
            for r in self.tables[d["table"]]:
                r[d["column"]] = first.get(r[key])
            if d["column"] not in self.columns[d["table"]]:
                self.columns[d["table"]].append(d["column"])

    def quality(self) -> None:
        for q in self.spec.get("quality", []):
            rows = self.tables[q["table"]]
            if not rows:
                continue
            late = 0
            if q.get("loaded_at"):
                col, src = q["loaded_at"], q["from"]
                for r in rows:
                    if r.get(src) is None:  # not happened yet: nothing was loaded
                        r[col] = None
                        continue
                    base = _dt(r[src])
                    if self.rng.random() < float(q.get("late_rate", 0.002)):
                        r[col] = base + timedelta(days=self.rng.randint(2, 5))
                        late += 1
                    else:
                        r[col] = base + timedelta(minutes=self.rng.randint(1, 20))
                if late == 0:
                    r = next(x for x in rows[len(rows) // 3 :] + rows if x.get(src) is not None)
                    r[col] = _dt(r[src]) + timedelta(days=3)
                    late = 1
                if col not in self.columns[q["table"]]:
                    self.columns[q["table"]].append(col)
            dupes = 0
            if q.get("duplicate_flag"):
                flag, key = q["duplicate_flag"], self.keys[q["table"]]
                for r in rows:
                    r.setdefault(flag, False)
                extra = []
                for r in rows:
                    if self.rng.random() < float(q.get("duplicate_rate", 0.001)):
                        extra.append({**r, key: r[key] + 10_000_000, flag: True})
                if not extra:
                    r = rows[len(rows) // 2]
                    extra.append({**r, key: r[key] + 10_000_000, flag: True})
                rows.extend(extra)
                dupes = len(extra)
                if flag not in self.columns[q["table"]]:
                    self.columns[q["table"]].append(flag)
            self.truth[f"{q['table']}_quality"] = {"late_arriving_rows": late, "duplicates": dupes}

    # -- output -----------------------------------------------------------------------

    def dataset(self, pack: str, seed: int) -> Dataset:
        tables: dict[str, Table] = {}
        ddl = []
        for name, rows in self.tables.items():
            cols = self.columns[name]
            tables[name] = Table(tuple(cols), [tuple(r.get(c) for c in cols) for r in rows])
            defs = []
            for c in cols:
                sample = next((r.get(c) for r in rows if r.get(c) is not None), None)
                sql_t = _sql_type(sample)
                pk = " PRIMARY KEY" if c == self.keys[name] else ""
                defs.append(f"{c} {sql_t}{pk}")
            ddl.append(f"CREATE TABLE {name} ({', '.join(defs)});")
        return Dataset(
            pack=pack,
            seed=seed,
            size=self.size,
            ddl="\n".join(ddl),
            tables=tables,
            ground_truth=self.truth,
            now=self.end,
        )


def _sql_type(v: Any) -> str:
    if isinstance(v, bool):
        return "BOOLEAN"
    if isinstance(v, int):
        return "BIGINT"
    if isinstance(v, Decimal):
        return "DECIMAL(16,2)"
    if isinstance(v, float):
        return "DOUBLE"
    if isinstance(v, datetime):
        return "TIMESTAMP"
    if isinstance(v, date):
        return "DATE"
    return "VARCHAR"


def generate(pack: str, spec: Mapping[str, Any], seed: int = 42, size: str = "tiny") -> Dataset:
    if size not in spec["events"]:
        raise ValueError(f"size must be one of {sorted(spec['events'])}")
    g = _Gen(spec, seed, size)
    g.build()
    g.quality()
    g.derive()
    return g.dataset(pack, seed)
