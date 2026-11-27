"""Deterministic answer templates (template-first narrative, IX.4; U-05).

Every number in the text is read from a result cell (or a delta computed from two cells by the
executor); nothing is estimated. Amounts are shown with locale grouping (NF-01) and rounded to
two decimals for display only; the exact values are in ``data`` and ``kpis``. Persona styles,
jargon lists and the claim checker arrive in M10/M12.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from insightflow.execute.coordinator import CompareResult, ExecutionResult, TabularResult
from insightflow.normalize.numbers import display
from insightflow.semantic.lint import ResolvedModel

MAX_SHORT = 280
MAX_TABLE_ROWS = 20


@dataclass(slots=True)
class Composed:
    short: str
    full: str
    kpis: list[dict[str, Any]] = field(default_factory=list)
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Any, ...], ...] = ()
    notes: list[str] = field(default_factory=list)


fmt = display  # moved to normalize.numbers so lower layers (agent) can format


def window_label(res: TabularResult) -> str:
    for a in res.compiled.assumptions:
        if a.startswith("time window: "):
            return a.removeprefix("time window: ").split(" (end exclusive")[0]
    return "all available history"


def _clip(text: str) -> str:
    return text if len(text) <= MAX_SHORT else text[: MAX_SHORT - 1].rstrip() + "…"


def _metric_meta(model: ResolvedModel, mid: str) -> tuple[str, str | None, str | None]:
    m = model.model.metric(mid)
    return (m.label, m.unit, m.currency) if m else (mid, None, None)


def _dim_label(model: ResolvedModel, did: str) -> str:
    d = model.model.dimension(did)
    return (d.label or d.id) if d else did


def _visible_columns(res: TabularResult) -> list[int]:
    return [i for i, c in enumerate(res.output) if c.role != "dimension_key"]


def compose_tabular(
    res: TabularResult, model: ResolvedModel, locale: str, scope: str = ""
) -> Composed:
    win = window_label(res) + (f"; {scope}" if scope else "")
    metrics = res.metric_columns
    dims = [c.name for c in res.output if c.role == "dimension"]
    has_period = any(c.role == "period" for c in res.output)
    keep = _visible_columns(res)
    columns = tuple(res.output[i].name for i in keep)
    rows = tuple(tuple(r[i] for i in keep) for r in res.rows)
    recs = res.records()
    out = Composed("", "", columns=columns, rows=rows)
    if not recs:
        out.short = _clip(
            f"No rows matched for {win}. This can mean no activity or no data "
            "loaded for the period."
        )
        return out
    lead = metrics[0]
    label = _metric_meta(model, lead)[0]

    def show(rec: dict[str, Any], mid: str) -> str:
        _, u, c = _metric_meta(model, mid)
        return fmt(rec.get(mid), u, c, locale)

    if not dims and not has_period:
        rec = recs[0]
        parts = [f"{_metric_meta(model, m)[0]}: {show(rec, m)}" for m in metrics]
        out.short = _clip("; ".join(parts) + f" ({win}).")
        for m in metrics:
            lab, u, c = _metric_meta(model, m)
            out.kpis.append(
                {
                    "label": lab,
                    "value": rec.get(m),
                    "unit": u,
                    "currency": c,
                    "period": win,
                    "metric_id": m,
                }
            )
    elif has_period and not dims:
        valid = [r for r in recs if r.get(lead) is not None]
        latest = recs[-1]
        top = max(valid, key=lambda r: r[lead]) if valid else latest
        out.short = _clip(
            f"{label} by period ({win}): {len(recs)} periods; latest {latest['period']}: "
            f"{show(latest, lead)}; highest {top['period']}: {show(top, lead)}."
        )
    elif has_period:
        dlab = " and ".join(_dim_label(model, d) for d in dims)

        def who(r: dict[str, Any]) -> str:
            return " / ".join("(blank)" if r[d] is None else str(r[d]) for d in dims)

        periods = sorted({r["period"] for r in recs if r["period"] is not None})
        members = {tuple(r[d] for d in dims) for r in recs}
        last = periods[-1] if periods else None
        in_last = [r for r in recs if r["period"] == last and r.get(lead) is not None]
        head = (
            f"{label} by {dlab} and period ({win}): {len(members)} {dlab.lower()} values "
            f"over {len(periods)} periods"
        )
        if in_last:
            best = max(in_last, key=lambda r: r[lead])
            head += f"; latest {last}: highest {who(best)} {show(best, lead)}"
        out.short = _clip(head + ".")
    else:
        dlab = " and ".join(_dim_label(model, d) for d in dims)
        ordered = bool(res.compiled.sql and " LIMIT " in res.compiled.sql.upper())

        def member(r: dict[str, Any]) -> str:
            return " / ".join("(blank)" if r[d] is None else str(r[d]) for d in dims)

        listed = ", ".join(f"{member(r)} {show(r, lead)}" for r in recs[:5])
        if ordered:
            out.short = _clip(f"{label} by {dlab} ({win}): {listed}.")
        else:
            valid = [r for r in recs if r.get(lead) is not None]
            if len(valid) == 1:
                out.short = _clip(
                    f"{label} for {member(valid[0])} ({win}): {show(valid[0], lead)}."
                )
            elif valid:
                hi = max(valid, key=lambda r: r[lead])
                lo = min(valid, key=lambda r: r[lead])
                out.short = _clip(
                    f"{label} by {dlab} ({win}): {len(recs)} {dlab.lower()} values; highest "
                    f"{member(hi)} {show(hi, lead)}, lowest {member(lo)} {show(lo, lead)}."
                )
            else:
                out.short = _clip(f"{label} by {dlab} ({win}): values hidden for privacy.")
    out.full = _table(columns, rows, res, model, locale)
    return out


def _change(e: dict[str, Any], unit: str | None) -> str:
    """ ", +4.2%" for amounts and counts; ", +1.6 pts" for percentages (CHF-03)."""
    if unit == "percent":
        return f", {e['delta']:+.1f} pts" if e.get("delta") is not None else ""
    return f", {e['delta_pct']:+.1f}%" if e.get("delta_pct") is not None else ""


def compose_compare(
    res: CompareResult, model: ResolvedModel, locale: str, scope: str = ""
) -> Composed:
    base_win, other_win = window_label(res.base), window_label(res.other)
    if scope:
        other_win += f"; {scope}"
    lead = res.metrics[0]
    label, unit, cur = _metric_meta(model, lead)
    columns = (
        *res.key_columns,
        *[
            f"{m}{suffix}"
            for m in res.metrics
            for suffix in ("", "__other", "__delta", "__delta_pct")
        ],
    )
    rows = tuple(
        (
            *[r.keys.get(k) for k in res.key_columns],
            *[
                r.values[m].get(f)
                for m in res.metrics
                for f in ("base", "other", "delta", "delta_pct")
            ],
        )
        for r in res.rows
    )
    out = Composed("", "", columns=columns, rows=rows)
    if not res.rows:
        out.short = _clip(f"No rows matched for {base_win} or {other_win}.")
        return out
    if not res.key_columns:
        v = res.rows[0].values
        parts = []
        for m in res.metrics:
            lab, u, c = _metric_meta(model, m)
            e = v[m]
            pct = _change(e, u)
            parts.append(
                f"{lab}: {fmt(e['base'], u, c, locale)} vs {fmt(e['other'], u, c, locale)}{pct}"
            )
            out.kpis.append(
                {
                    "label": lab,
                    "value": e["base"],
                    "unit": u,
                    "currency": c,
                    "delta": e["delta"],
                    "delta_pct": e.get("delta_pct"),
                    "period": base_win,
                    "metric_id": m,
                }
            )
        out.short = _clip("; ".join(parts) + f" ({base_win} vs {other_win}).")
    else:
        dim = res.key_columns[0]
        dlab = _dim_label(model, dim)
        changes = [r for r in res.rows if r.values[lead].get("delta") is not None]
        if changes:
            up = max(changes, key=lambda r: r.values[lead]["delta"])
            down = min(changes, key=lambda r: r.values[lead]["delta"])

            def d(r: Any) -> str:
                e = r.values[lead]
                if unit == "percent":  # CHF-03: differences of percentages are points
                    pts = f"{e['delta']:+.1f} pts" if e.get("delta") is not None else "n/a"
                    return f"{r.keys[dim]} {pts}"
                pct = f" ({e['delta_pct']:+.1f}%)" if e.get("delta_pct") is not None else ""
                return f"{r.keys[dim]} {fmt(e['delta'], unit, cur, locale)}{pct}"

            out.short = _clip(
                f"{label} by {dlab}, {base_win} vs {other_win}: largest increase "
                f"{d(up)}; largest decrease {d(down)}."
            )
        else:
            out.short = _clip(
                f"{label} by {dlab}, {base_win} vs {other_win}: no comparable values."
            )
    out.notes.extend(res.notes)
    return out


def _table(
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    res: TabularResult,
    model: ResolvedModel,
    locale: str,
) -> str:
    meta = {c.name: c for c in res.output}
    head = "| " + " | ".join(columns) + " |\n|" + "---|" * len(columns)
    body = []
    for r in rows[:MAX_TABLE_ROWS]:
        cells = []
        for name, v in zip(columns, r, strict=True):
            c = meta.get(name)
            cells.append(
                fmt(v, c.unit, c.currency, locale)
                if c and c.role == "metric"
                else ("(blank)" if v is None else str(v))
            )
        body.append("| " + " | ".join(cells) + " |")
    more = (
        f"\n\nShowing the first {MAX_TABLE_ROWS} of {len(rows)} rows; all rows are in the data."
        if len(rows) > MAX_TABLE_ROWS
        else ""
    )
    return head + "\n" + "\n".join(body) + more


def describe_filters(filters: Sequence[Any], model: ResolvedModel) -> str:
    """'Order channel = Swiggy (SWG)' style text for the filters a query applied."""
    words = {
        "eq": "=",
        "ne": "≠",
        "in": "in",
        "not_in": "not in",
        "gt": ">",
        "gte": "≥",
        "lt": "<",
        "lte": "≤",
        "between": "between",
        "is_null": "is blank",
        "not_null": "is not blank",
        "starts_with": "starts with",
    }
    parts = []
    for f in filters:
        if f.field.kind != "dimension":
            continue
        d = model.model.dimension(f.field.id)
        label = (d.label or d.id) if d else f.field.id
        alias = d.values_alias if d else {}
        vals = ", ".join(
            f"{alias[str(v.value)]} ({v.value})" if str(v.value) in alias else str(v.value)
            for v in f.values
        )
        parts.append(f"{label} {words.get(f.op, f.op)} {vals}".strip())
    return "; ".join(parts)


def compose(
    result: ExecutionResult,
    root: str,
    model: ResolvedModel,
    locale: str = "en-IN",
    filters: Sequence[Any] = (),
) -> Composed:
    node = result.nodes[root]
    scope = describe_filters(filters, model)
    if isinstance(node, CompareResult):
        return compose_compare(node, model, locale, scope)
    return compose_tabular(node, model, locale, scope)
