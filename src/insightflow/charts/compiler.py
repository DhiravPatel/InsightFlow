"""Deterministic chart compiler (Part XII, CH-01..05, CHF-01..07, IF-SYS-042/043).

Result shape + IR intent -> shape code (XII.2) -> chart (XII.3) -> Vega-Lite v5 spec. No model
is involved. Data is embedded by value (bounded, already scoped by policy, CH-04). Every spec
carries ``usermeta`` with metric ids, window, filters, certified flag, freshness and shape
(CH-03). When no chart beats a number or a table, no chart is produced (CH-05).

Implemented shapes: S1 KPI card, S2 KPI with delta / grouped bar, S3 and S4 horizontal bars
(top 15 + "Others" when additive), S5 line (partial last period dashed), S6 multi-line,
S7 top-8 series + "Others", S8 heatmap / grouped bar, S9 dual panel (never dual axis).
S10-S18 need engines or intents that do not exist yet.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from insightflow.execute.coordinator import CompareResult, TabularResult
from insightflow.semantic.lint import ResolvedModel

VEGA_LITE_SCHEMA = "https://vega.github.io/schema/vega-lite/v5.json"
#: Okabe-Ito: colour-blind safe, 8 categorical colours (CHF-05).
PALETTE = ("#0072B2", "#E69F00", "#009E73", "#CC79A7", "#56B4E9", "#D55E00", "#F0E442", "#000000")
HIGHLIGHT = "#D55E00"
MUTED = "#9AA5B1"
MAX_EMBED_ROWS = 500
TOP_N_BARS = 15
TOP_N_SERIES = 8


@dataclass(slots=True)
class ChartContext:
    model: ResolvedModel
    locale: str = "en-IN"
    certified: bool = False
    freshness: str = "unknown"
    filters_text: str = ""
    highlight: set[str] = field(default_factory=set)
    title_window: str = ""
    partial_last_period: bool = False


def _json(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    return v


def label_expr(unit: str | None, currency: str | None, locale: str) -> str:
    """Axis labels: lakh/crore for en-IN/hi-IN (CHF-01), currency from the metric (CHF-02)."""
    sym = {"INR": "₹", "USD": "$"}.get(currency or "", "") if unit == "currency" else ""
    suffix = "%" if unit == "percent" else ""
    if locale in ("en-IN", "hi-IN"):
        body = (
            "abs(datum.value) >= 1e7 ? format(datum.value / 1e7, '.2~f') + ' Cr' : "
            "abs(datum.value) >= 1e5 ? format(datum.value / 1e5, '.2~f') + ' L' : "
            "format(datum.value, ',.4~')"
        )
    else:
        body = "format(datum.value, '~s')"
    return f"'{sym}' + ({body}) + '{suffix}'"


def _meta(ctx: ChartContext, shape: str, metrics: list[str], window: str) -> dict[str, Any]:
    return {
        "shape": shape,
        "metric_ids": metrics,
        "period": window,
        "filters": ctx.filters_text,
        "certified": ctx.certified,
        "freshness": ctx.freshness,
        "badge": None if ctx.certified else "uncertified",
    }


def _label(model: ResolvedModel, any_id: str) -> str:
    m = model.model.metric(any_id)
    if m:
        return m.label
    d = model.model.dimension(any_id)
    return (d.label or d.id) if d else any_id


def _title(ctx: ChartContext, metric: str, dim: str | None, window: str) -> str:
    """Factual title (CHF-06)."""
    base = _label(ctx.model, metric) + (f" by {_label(ctx.model, dim).lower()}" if dim else "")
    parts = [base, window] + ([ctx.filters_text] if ctx.filters_text else [])
    return ", ".join(p for p in parts if p)


def _unit(model: ResolvedModel, metric: str) -> tuple[str | None, str | None]:
    m = model.model.metric(metric)
    return (m.unit, m.currency) if m else (None, None)


def _axis(ctx: ChartContext, metric: str) -> dict[str, Any]:
    unit, cur = _unit(ctx.model, metric)
    return {"title": _label(ctx.model, metric), "labelExpr": label_expr(unit, cur, ctx.locale)}


def _base(
    ctx: ChartContext,
    shape: str,
    title: str,
    metrics: list[str],
    window: str,
    values: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "$schema": VEGA_LITE_SCHEMA,
        "title": title,
        "data": {"values": values[:MAX_EMBED_ROWS]},
        "usermeta": _meta(ctx, shape, metrics, window),
        "config": {"range": {"category": list(PALETTE)}, "view": {"stroke": None}},
    }


def _others(
    rows: list[dict[str, Any]], key: str, metric: str, keep: int, additive: bool
) -> list[dict[str, Any]]:
    rows = sorted(rows, key=lambda r: -(r.get(metric) or 0))
    if len(rows) <= keep or not additive:
        return rows[:keep] if not additive else rows
    head, tail = rows[:keep], rows[keep:]
    other = {key: "Others", metric: sum(r.get(metric) or 0 for r in tail), "__others": len(tail)}
    return [*head, other]


def classify(res: TabularResult | CompareResult) -> str | None:
    if isinstance(res, CompareResult):
        return "S2"
    dims = [c.name for c in res.output if c.role == "dimension"]
    period = any(c.role == "period" for c in res.output)
    metrics = res.metric_columns
    n = len(res.rows)
    if not dims and not period:
        return "S1" if n == 1 else None
    if period and not dims:
        return "S5" if n >= 3 else None
    if period and len(dims) == 1:
        series = len({r[dims[0]] for r in res.records()})
        return "S6" if series <= TOP_N_SERIES else "S7"
    if len(dims) == 1 and len(metrics) >= 2:
        return "S9"
    if len(dims) == 1:
        return "S3" if n <= 30 else "S4"
    if len(dims) == 2 and not period:
        return "S8"
    return None


def build(res: TabularResult | CompareResult, ctx: ChartContext) -> list[dict[str, Any]]:
    """Return zero or more visualizations: ``{shape, kind, spec, alt_text, data_table_ref}``."""
    shape = classify(res)
    if shape is None:
        return []
    if isinstance(res, CompareResult):
        return [_compare(res, ctx)]
    recs = [{k: _json(v) for k, v in r.items()} for r in res.records()]
    metrics = res.metric_columns
    dims = [c.name for c in res.output if c.role == "dimension"]
    window = ctx.title_window
    lead = metrics[0]
    metric_def = ctx.model.model.metric(lead)
    additive = bool(metric_def and metric_def.additive)
    if shape == "S1":
        return [_kpi(ctx, m, recs[0].get(m), window) for m in metrics[:4]]
    if shape in ("S3", "S4"):
        dim = dims[0]
        rows = _others(recs, dim, lead, TOP_N_BARS, additive) if len(recs) > TOP_N_BARS else recs
        spec = _base(ctx, shape, _title(ctx, lead, dim, window), metrics, window, rows)
        spec.update(
            {
                "mark": {"type": "bar", "tooltip": True},
                "encoding": {
                    "y": {
                        "field": dim,
                        "type": "nominal",
                        "sort": "-x",
                        "title": _label(ctx.model, dim),
                    },
                    "x": {
                        "field": lead,
                        "type": "quantitative",
                        "scale": {"zero": True},
                        "axis": _axis(ctx, lead),
                    },
                    "color": _highlight(dim, ctx),
                },
            }
        )
        return [{"shape": shape, "kind": "bar", "spec": spec, "data_table_ref": "data"}]
    if shape == "S5":
        rows = recs
        if ctx.partial_last_period and len(rows) >= 2:
            for r in rows[:-2]:
                r["__segment"] = "complete"
            rows[-2]["__segment"] = "both"
            rows[-1]["__segment"] = "partial"
        spec = _base(ctx, shape, _title(ctx, lead, None, window), metrics, window, rows)
        y = {
            "field": lead,
            "type": "quantitative",
            "scale": {"zero": False},
            "axis": {
                **_axis(ctx, lead),
                "title": _label(ctx.model, lead) + " (axis does not start at 0)",
            },
        }
        x = {"field": "period", "type": "temporal", "title": "Period"}
        layers: list[dict[str, Any]] = [
            {
                "mark": {"type": "line", "point": True, "tooltip": True},
                "encoding": {"x": x, "y": y},
                **(
                    {"transform": [{"filter": "datum.__segment != 'partial'"}]}
                    if ctx.partial_last_period
                    else {}
                ),
            },
        ]
        if ctx.partial_last_period and len(rows) >= 2:
            layers.append(
                {
                    "mark": {"type": "line", "strokeDash": [4, 4], "point": True},
                    "transform": [{"filter": "datum.__segment != 'complete'"}],
                    "encoding": {"x": x, "y": y},
                }
            )
        spec["layer"] = layers
        return [
            {
                "shape": shape,
                "kind": "line",
                "spec": spec,
                "data_table_ref": "data",
                "partial_last_period": ctx.partial_last_period,
            }
        ]
    if shape in ("S6", "S7"):
        dim = dims[0]
        rows = recs
        if shape == "S7":
            totals: dict[Any, float] = {}
            for r in recs:
                totals[r[dim]] = totals.get(r[dim], 0) + (r.get(lead) or 0)
            keep = {k for k, _ in sorted(totals.items(), key=lambda kv: -kv[1])[:TOP_N_SERIES]}
            rows = [r if r[dim] in keep else {**r, dim: "Others"} for r in recs]
        spec = _base(ctx, shape, _title(ctx, lead, dim, window), metrics, window, rows)
        spec.update(
            {
                "mark": {"type": "line", "point": True, "tooltip": True},
                "transform": [
                    {
                        "aggregate": [{"op": "sum", "field": lead, "as": lead}],
                        "groupby": ["period", dim],
                    }
                ]
                if shape == "S7"
                else [],
                "encoding": {
                    "x": {"field": "period", "type": "temporal", "title": "Period"},
                    "y": {
                        "field": lead,
                        "type": "quantitative",
                        "scale": {"zero": False},
                        "axis": _axis(ctx, lead),
                    },
                    "color": {"field": dim, "type": "nominal", "title": _label(ctx.model, dim)},
                },
            }
        )
        return [{"shape": shape, "kind": "multi_line", "spec": spec, "data_table_ref": "data"}]
    if shape == "S8":
        a, b = dims[0], dims[1]
        small = min(len({r[a] for r in recs}), len({r[b] for r in recs}))
        spec = _base(
            ctx,
            shape,
            _title(ctx, lead, a, window) + f" and {_label(ctx.model, b).lower()}",
            metrics,
            window,
            recs,
        )
        if small <= 4:
            group = a if len({r[a] for r in recs}) <= 4 else b
            other = b if group == a else a
            spec.update(
                {
                    "mark": {"type": "bar", "tooltip": True},
                    "encoding": {
                        "x": {"field": other, "type": "nominal"},
                        "xOffset": {"field": group},
                        "y": {
                            "field": lead,
                            "type": "quantitative",
                            "scale": {"zero": True},
                            "axis": _axis(ctx, lead),
                        },
                        "color": {"field": group, "type": "nominal"},
                    },
                }
            )
            kind = "grouped_bar"
        else:
            spec.update(
                {
                    "mark": {"type": "rect", "tooltip": True},
                    "encoding": {
                        "x": {"field": a, "type": "nominal"},
                        "y": {"field": b, "type": "nominal"},
                        "color": {
                            "field": lead,
                            "type": "quantitative",
                            "title": _label(ctx.model, lead),
                        },
                    },
                }
            )
            kind = "heatmap"
        return [{"shape": shape, "kind": kind, "spec": spec, "data_table_ref": "data"}]
    if shape == "S9":
        dim = dims[0]
        spec = _base(
            ctx,
            shape,
            ", ".join(_label(ctx.model, m) for m in metrics[:3])
            + f" by {_label(ctx.model, dim).lower()}, {window}",
            metrics,
            window,
            recs,
        )
        spec["hconcat"] = [
            {
                "mark": {"type": "bar", "tooltip": True},
                "title": _label(ctx.model, m),
                "encoding": {
                    "y": {
                        "field": dim,
                        "type": "nominal",
                        "sort": "-x",
                        "title": _label(ctx.model, dim),
                    },
                    "x": {
                        "field": m,
                        "type": "quantitative",
                        "scale": {"zero": True},
                        "axis": _axis(ctx, m),
                    },
                },
            }
            for m in metrics[:3]
        ]
        return [{"shape": shape, "kind": "dual_panel", "spec": spec, "data_table_ref": "data"}]
    return []


def _highlight(dim: str, ctx: ChartContext) -> dict[str, Any]:
    if not ctx.highlight:
        return {"value": PALETTE[0]}
    return {
        "condition": {
            "test": f"indexof({sorted(ctx.highlight)!r}, datum[{dim!r}]) >= 0",
            "value": HIGHLIGHT,
        },
        "value": PALETTE[0],
    }


def _kpi(ctx: ChartContext, metric: str, value: Any, window: str) -> dict[str, Any]:
    unit, cur = _unit(ctx.model, metric)
    spec = _base(
        ctx,
        "S1",
        _title(ctx, metric, None, window),
        [metric],
        window,
        [{"label": _label(ctx.model, metric), "value": _json(value)}],
    )
    spec.update(
        {
            "layer": [
                {
                    "mark": {"type": "text", "fontSize": 32, "fontWeight": "bold", "dy": -10},
                    "encoding": {
                        "text": {"field": "value", "type": "quantitative", "format": ",.2~f"}
                    },
                },
                {
                    "mark": {"type": "text", "fontSize": 13, "dy": 22},
                    "encoding": {"text": {"field": "label"}},
                },
            ]
        }
    )
    return {
        "shape": "S1",
        "kind": "kpi",
        "spec": spec,
        "data_table_ref": "data",
        "unit": unit,
        "currency": cur,
    }


def _compare(res: CompareResult, ctx: ChartContext) -> dict[str, Any]:
    lead = res.metrics[0]
    m = ctx.model.model.metric(lead)
    direction = m.direction if m else "neutral"
    window = ctx.title_window
    if not res.key_columns:
        e = res.rows[0].values[lead] if res.rows else {}
        delta = e.get("delta")
        good = (
            None
            if delta in (None, 0)
            else ((delta > 0) == (direction == "up_good"))
            if direction != "neutral"
            else None
        )
        colour = "#009E73" if good else ("#D55E00" if good is False else MUTED)
        spec = _base(
            ctx,
            "S2",
            _title(ctx, lead, None, window),
            [lead],
            window,
            [
                {
                    "label": _label(ctx.model, lead),
                    "value": _json(e.get("base")),
                    "other": _json(e.get("other")),
                    "delta_pct": _json(e.get("delta_pct")),
                }
            ],
        )
        spec.update(
            {
                "layer": [
                    {
                        "mark": {"type": "text", "fontSize": 32, "fontWeight": "bold", "dy": -12},
                        "encoding": {
                            "text": {"field": "value", "type": "quantitative", "format": ",.2~f"}
                        },
                    },
                    {
                        "mark": {"type": "text", "fontSize": 14, "dy": 18, "color": colour},
                        "encoding": {
                            "text": {"field": "delta_pct", "type": "quantitative", "format": "+.1f"}
                        },
                    },
                ]
            }
        )
        return {
            "shape": "S2",
            "kind": "kpi_delta",
            "spec": spec,
            "data_table_ref": "data",
            "delta_colour": colour,
            "direction": direction,
        }
    dim = res.key_columns[0]
    rows = []
    for r in res.rows:
        for which in ("base", "other"):
            rows.append(
                {
                    dim: _json(r.keys.get(dim)),
                    "series": "current" if which == "base" else "comparison",
                    lead: _json(r.values[lead].get(which)),
                }
            )
    spec = _base(ctx, "S2", _title(ctx, lead, dim, window), [lead], window, rows)
    spec.update(
        {
            "mark": {"type": "bar", "tooltip": True},
            "encoding": {
                "y": {"field": dim, "type": "nominal", "title": _label(ctx.model, dim)},
                "yOffset": {"field": "series"},
                "x": {
                    "field": lead,
                    "type": "quantitative",
                    "scale": {"zero": True},
                    "axis": _axis(ctx, lead),
                },
                "color": {"field": "series", "type": "nominal", "title": None},
            },
        }
    )
    return {"shape": "S2", "kind": "grouped_bar", "spec": spec, "data_table_ref": "data"}


def to_echarts(vis: dict[str, Any]) -> dict[str, Any] | None:
    """Minimal ECharts adapter for bar and line charts (CH-02, ``renderer_hint: echarts``)."""
    spec = vis["spec"]
    values = spec["data"]["values"]
    kind = vis["kind"]
    if kind == "bar":
        enc = spec["encoding"]
        cat, val = enc["y"]["field"], enc["x"]["field"]
        ordered = sorted(values, key=lambda r: r.get(val) or 0)
        return {
            "title": {"text": spec["title"]},
            "color": list(PALETTE),
            "xAxis": {"type": "value", "min": 0},
            "yAxis": {"type": "category", "data": [r[cat] for r in ordered]},
            "series": [{"type": "bar", "data": [r.get(val) for r in ordered]}],
        }
    if kind == "line":
        layer = spec["layer"][0]["encoding"]
        y = layer["y"]["field"]
        return {
            "title": {"text": spec["title"]},
            "color": list(PALETTE),
            "xAxis": {"type": "category", "data": [r["period"] for r in values]},
            "yAxis": {"type": "value", "scale": True},
            "series": [{"type": "line", "data": [r.get(y) for r in values]}],
        }
    return None
