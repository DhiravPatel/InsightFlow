"""Charts for agentic answers (XII.3 S11, S17, S18) as Vega-Lite v5.

* S11 waterfall: start total, one bar per top contributor, "Other members", the unexplained
  remainder as its own bar (XII.3 rule), end total.
* S17 target tracking: cumulative actual (solid), forecast band to period end (shaded), target
  as a rule; run-rate projection dashed.
* S18 table of breaching entities plus a bar chart with the threshold drawn as a rule.
"""

from __future__ import annotations

from typing import Any

from insightflow.charts.compiler import HIGHLIGHT, MUTED, PALETTE, VEGA_LITE_SCHEMA, label_expr

GOOD, BAD = "#009E73", "#D55E00"


def _base(title: str, values: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "$schema": VEGA_LITE_SCHEMA,
        "title": title,
        "data": {"values": values},
        "usermeta": meta,
        "config": {"range": {"category": list(PALETTE)}, "view": {"stroke": None}},
    }


def waterfall(
    title: str,
    label_before: str,
    label_after: str,
    total_before: float,
    total_after: float,
    steps: list[tuple[str, float]],
    remainder: float,
    meta: dict[str, Any],
    unit: str | None,
    currency: str | None,
    locale: str,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = [
        {"label": label_before, "start": 0.0, "end": total_before, "kind": "total"}
    ]
    level = total_before
    for name, value in [*steps, ("Unexplained remainder", remainder)]:
        rows.append(
            {
                "label": name,
                "start": level,
                "end": level + value,
                "kind": "remainder"
                if name == "Unexplained remainder"
                else ("up" if value >= 0 else "down"),
            }
        )
        level += value
    rows.append({"label": label_after, "start": 0.0, "end": total_after, "kind": "total"})
    spec = _base(title, rows, {**meta, "shape": "S11"})
    spec.update(
        {
            "mark": {"type": "bar", "tooltip": True},
            "encoding": {
                "x": {"field": "label", "type": "nominal", "sort": None, "title": None},
                "y": {
                    "field": "start",
                    "type": "quantitative",
                    "scale": {"zero": True},
                    "axis": {"labelExpr": label_expr(unit, currency, locale), "title": None},
                },
                "y2": {"field": "end"},
                "color": {
                    "field": "kind",
                    "type": "nominal",
                    "legend": None,
                    "scale": {
                        "domain": ["total", "up", "down", "remainder"],
                        "range": [PALETTE[0], GOOD, BAD, MUTED],
                    },
                },
            },
        }
    )
    return {"shape": "S11", "kind": "waterfall", "spec": spec, "data_table_ref": "drivers"}


def target_tracking(
    title: str,
    actual: list[dict[str, Any]],
    forecast: list[dict[str, Any]],
    target: float | None,
    meta: dict[str, Any],
    unit: str | None,
    currency: str | None,
    locale: str,
) -> dict[str, Any]:
    """``actual``: [{date, cumulative}]; ``forecast``: [{date, point, lo, hi}] (cumulative)."""
    values = [{"date": r["date"], "value": r["cumulative"], "series": "actual"} for r in actual]
    band = [
        {"date": r["date"], "value": r["point"], "lo": r["lo"], "hi": r["hi"], "series": "forecast"}
        for r in forecast
    ]
    y = {
        "field": "value",
        "type": "quantitative",
        "axis": {"labelExpr": label_expr(unit, currency, locale), "title": None},
    }
    x = {"field": "date", "type": "temporal", "title": None}
    layers: list[dict[str, Any]] = [
        {
            "data": {"values": band},
            "mark": {"type": "area", "opacity": 0.25, "color": MUTED},
            "encoding": {
                "x": x,
                "y": {"field": "lo", "type": "quantitative"},
                "y2": {"field": "hi"},
            },
        },
        {
            "data": {"values": band},
            "mark": {"type": "line", "strokeDash": [4, 4], "color": PALETTE[0]},
            "encoding": {"x": x, "y": y},
        },
        {
            "data": {"values": values},
            "mark": {"type": "line", "point": True, "color": PALETTE[0]},
            "encoding": {"x": x, "y": y},
        },
    ]
    if target is not None:
        layers.append(
            {
                "data": {"values": [{"target": target}]},
                "mark": {"type": "rule", "color": HIGHLIGHT, "strokeWidth": 2},
                "encoding": {"y": {"field": "target", "type": "quantitative"}},
            }
        )
    spec = _base(title, [], {**meta, "shape": "S17"})
    spec.pop("data")
    spec["layer"] = layers
    return {"shape": "S17", "kind": "target_tracking", "spec": spec, "data_table_ref": "forecast"}


def threshold_bar(
    title: str,
    dim: str,
    dim_label: str,
    metric: str,
    rows: list[dict[str, Any]],
    threshold: float,
    meta: dict[str, Any],
    unit: str | None,
    currency: str | None,
    locale: str,
) -> list[dict[str, Any]]:
    spec = _base(title, rows, {**meta, "shape": "S18"})
    spec["layer"] = [
        {
            "mark": {"type": "bar", "tooltip": True},
            "encoding": {
                "y": {"field": dim, "type": "nominal", "sort": "-x", "title": dim_label},
                "x": {
                    "field": metric,
                    "type": "quantitative",
                    "scale": {"zero": True},
                    "axis": {"labelExpr": label_expr(unit, currency, locale), "title": None},
                },
                "color": {"condition": {"test": "datum.breach", "value": BAD}, "value": PALETTE[0]},
            },
        },
        {
            "data": {"values": [{"threshold": threshold}]},
            "mark": {"type": "rule", "color": HIGHLIGHT, "strokeWidth": 2},
            "encoding": {"x": {"field": "threshold", "type": "quantitative"}},
        },
    ]
    return [
        {"shape": "S18", "kind": "table", "data_table_ref": "data", "spec": None},
        {"shape": "S18", "kind": "threshold_bar", "spec": spec, "data_table_ref": "data"},
    ]
