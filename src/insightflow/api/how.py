"""UI-01 "how calculated": an answer's IR in plain words, without SQL (SEC2-09).

Built from the validated IR document and the semantic model only, never from result values,
so it carries no number that the claim checker would have to trace. Metric definitions show
the physical expression only to principals who may see SQL; everyone else gets the metric's
description (or its type) so the drawer reveals no schema they cannot already see.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import (
    Compare,
    Decompose,
    Filter,
    Forecast,
    MetricQuery,
    Retrieve,
    TableQuery,
)
from insightflow.semantic.lint import ResolvedModel

_OPS = {
    "eq": "is",
    "ne": "is not",
    "in": "is one of",
    "not_in": "is not one of",
    "gt": "is more than",
    "gte": "is at least",
    "lt": "is less than",
    "lte": "is at most",
    "between": "is between",
    "starts_with": "starts with",
    "is_null": "is empty",
    "not_null": "is not empty",
}
_MODES = {"abs": "the difference", "pct": "the percentage change", "share_point": "the share"}


def _label(model: ResolvedModel, kind: str, any_id: str) -> str:
    if kind == "metric":
        m = model.model.metric(any_id)
        return m.label if m else any_id
    if kind == "dimension":
        d = model.model.dimension(any_id)
        return (d.label or d.id) if d else any_id
    return any_id


def _filter(model: ResolvedModel, f: Filter) -> str:
    values = [str(v.value) for v in f.values]
    joined = " and ".join(values) if f.op == "between" else ", ".join(values)
    op = _OPS.get(f.op, f.op)
    return f"{_label(model, f.field.kind, f.field.id)} {op}{' ' + joined if joined else ''}"


def _query(model: ResolvedModel, n: MetricQuery, window: str | None) -> str:
    text = " and ".join(_label(model, "metric", m) for m in n.metrics)
    if n.dimensions:
        text += " by " + ", ".join(_label(model, "dimension", d).lower() for d in n.dimensions)
    if n.time is not None and n.time.grain != "none":
        text += f", per {n.time.grain}"
    if window:
        text += f", for {window}"
    if n.filters:
        text += ", where " + " and ".join(_filter(model, f) for f in n.filters)
    if n.order and n.limit:
        o = n.order[0]
        which = "highest" if o.dir == "desc" else "lowest"
        text += f", keeping the {n.limit} {which} by {_label(model, o.field.kind, o.field.id)}"
    elif n.limit:
        text += f", at most {n.limit} rows"
    if n.scope == "company":
        text += ", as a published company-wide figure"
    return text


def describe(
    doc: IRDocument,
    model: ResolvedModel,
    windows: Mapping[str, str] | None = None,
    *,
    show_expressions: bool = False,
) -> dict[str, Any]:
    """Return ``{"steps": [...], "metrics": [...]}`` for ``doc``.

    Steps are lettered (A, B, ...) in node-id order so that the text carries no counts.
    """
    windows = windows or {}
    letters: dict[str, str] = {}
    steps: list[str] = []
    metric_ids: list[str] = []
    for nid in sorted(doc.nodes):
        letter = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[len(letters) % 26]
        letters[nid] = letter
        n = doc.nodes[nid]
        if isinstance(n, MetricQuery):
            metric_ids.extend(n.metrics)
            steps.append(f"{letter}. Calculate {_query(model, n, windows.get(nid))}.")
        elif isinstance(n, Compare):
            steps.append(
                f"{letter}. Compare step {letters.get(n.base, n.base)} with step "
                f"{letters.get(n.other, n.other)} and show {_MODES.get(n.mode, n.mode)}."
            )
        elif isinstance(n, Decompose):
            metric_ids.append(n.metric)
            dims = ", ".join(_label(model, "dimension", d).lower() for d in n.candidate_dims)
            steps.append(
                f"{letter}. Split the change in {_label(model, 'metric', n.metric)} between "
                f"the two periods across {dims}."
            )
        elif isinstance(n, Forecast):
            metric_ids.append(n.metric)
            steps.append(
                f"{letter}. Project {_label(model, 'metric', n.metric)} forward with the "
                f"{n.method.replace('_', ' ')} method; the result is an estimate with a range."
            )
        elif isinstance(n, Retrieve):
            steps.append(f"{letter}. Search the permitted documents and quote the passages used.")
        elif isinstance(n, TableQuery):
            steps.append(
                f"{letter}. Read the permitted tables directly (an uncertified query, "
                "not a governed metric)."
            )
        else:
            steps.append(f"{letter}. {n.node} step.")
    metrics = []
    for mid in dict.fromkeys(metric_ids):
        m = model.model.metric(mid)
        if m is None:
            continue
        if show_expressions:
            what = m.expression or (
                f"{m.numerator} / {m.denominator}" if m.type == "ratio" else m.type
            )
            filt = f" where {' and '.join(m.filters)}" if m.filters else ""
            definition = f"{m.type} of {what}{filt}"
        else:
            definition = (m.description or "").strip() or f"a {m.type} metric"
        metrics.append(
            {
                "id": m.id,
                "label": m.label,
                "version": m.version,
                "definition": definition,
            }
        )
    return {"steps": steps, "metrics": metrics}
