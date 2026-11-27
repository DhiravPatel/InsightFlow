"""Chart compiler (Part XII: CH-01..CH-03, XII.2-XII.4 CHF-01..CHF-07)."""

from __future__ import annotations

import json
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from insightflow.catalog.connectors.base import CompiledQuery, OutputColumn
from insightflow.charts.compiler import (
    HIGHLIGHT,
    PALETTE,
    TOP_N_BARS,
    ChartContext,
    build,
    classify,
    label_expr,
    to_echarts,
)
from insightflow.claims.checker import FALLBACK, check
from insightflow.execute.coordinator import CompareResult, CompareRow, TabularResult
from insightflow.semantic import load_model_text

SCHEMA = Path(__file__).parents[2] / "fixtures" / "vendor" / "vega-lite-v5.schema.json"
EVALUATIVE = ("great", "amazing", "terrible", "bad", "good", "!", "excellent", "poor")


@cache
def validator() -> jsonschema.Draft7Validator:
    return jsonschema.Draft7Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def assert_valid_vega_lite(spec: dict[str, Any]) -> None:
    errors = sorted(validator().iter_errors(spec), key=lambda e: list(e.path))
    assert not errors, [f"{list(e.path)}: {e.message[:200]}" for e in errors[:3]]


def tabular(cols: list[tuple[str, str, str | None]], rows: list[tuple[Any, ...]]) -> TabularResult:
    output = tuple(OutputColumn(n, role, "decimal", ref=n, unit=u) for n, role, u in cols)  # type: ignore[arg-type]
    cq = CompiledQuery("sqlite", "SELECT 1", {}, output, (), "seal")
    return TabularResult("n1", output, tuple(rows), False, None, cq, 0, 0.0)


# --- shapes on real answers -------------------------------------------------------------

CASES = {
    "net sales last month": ("S1", "kpi"),
    "net sales this month vs last month": ("S2", "kpi_delta"),
    "net sales by outlet this month vs last month": ("S2", "grouped_bar"),
    "top 3 outlets by net sales last month": ("S3", "bar"),
    "weekly orders trend last quarter": ("S5", "line"),
    "daily net sales by outlet last month": ("S6", "multi_line"),
    "orders by city and daypart last month": ("S8", "grouped_bar"),
    "net sales and orders by outlet last month": ("S9", "dual_panel"),
}


@pytest.mark.parametrize("question", sorted(CASES))
def test_real_answers_pick_shape_and_valid_vega_lite(app: Any, question: str) -> None:
    r = app.ask(question)
    assert r.status == "answered", r.answer
    shapes = [(v["shape"], v["kind"]) for v in r.visualizations]
    assert shapes and shapes[0] == CASES[question]
    ev = app.client.evidence(r.request_id)
    for vis in r.visualizations:
        spec = vis["spec"]
        assert_valid_vega_lite(spec)
        assert spec["$schema"].startswith("https://vega.github.io/schema/vega-lite/v5")
        meta = spec["usermeta"]  # CH-03: provenance travels with the spec
        assert meta["shape"] == vis["shape"] and meta["metric_ids"] and "period" in meta
        assert meta["badge"] == ("uncertified" if not meta["certified"] else None)
        assert spec["config"]["range"]["category"] == list(PALETTE)  # CHF-05
        title = spec["title"].lower()
        assert not any(w in title.split() or w in title for w in EVALUATIVE), title  # CHF-06
        assert vis["alt_text"] and vis["alt_text"] != FALLBACK  # CHF-07
        assert check(vis["alt_text"], ev["evidence"]).unverified == []
        assert len(spec["data"]["values"]) <= 500
        json.dumps(spec)  # serializable without custom encoders


def test_bar_axes_start_at_zero_and_line_axes_say_so(app: Any) -> None:
    bar = app.ask("top 3 outlets by net sales last month").visualizations[0]["spec"]
    assert bar["encoding"]["x"]["scale"]["zero"] is True  # CHF-04
    line = app.ask("weekly orders trend last quarter").visualizations[0]["spec"]
    y = line["layer"][0]["encoding"]["y"]
    assert y["scale"]["zero"] is False and "does not start at 0" in y["axis"]["title"]


def test_partial_last_period_drawn_dashed(app: Any) -> None:
    vis = app.ask("weekly orders this month").visualizations[0]
    assert vis["kind"] == "line" and vis["partial_last_period"] is True
    dashed = [layer for layer in vis["spec"]["layer"] if layer["mark"].get("strokeDash")]
    assert len(dashed) == 1
    assert vis["spec"]["data"]["values"][-1]["__segment"] == "partial"
    assert "incomplete" in vis["alt_text"]
    assert_valid_vega_lite(vis["spec"])
    done = app.ask("weekly orders trend last quarter").visualizations[0]
    assert done["partial_last_period"] is False


def test_filtered_entity_is_highlighted(app: Any) -> None:
    r = app.ask("net sales by outlet last month for Powai and Bandra")
    enc = r.visualizations[0]["spec"]["encoding"]["color"]
    assert enc["condition"]["value"] == HIGHLIGHT and "Powai" in enc["condition"]["test"]


# --- rules on synthetic results -----------------------------------------------------------


def test_classify_thresholds() -> None:
    one = tabular([("net_sales", "metric", "currency")], [(Decimal(1),)])
    assert classify(one) == "S1"
    two_periods = tabular(
        [("period", "period", None), ("orders", "metric", "count")], [(1, 2), (2, 3)]
    )
    assert classify(two_periods) is None  # a line needs at least 3 points
    many = tabular(
        [("outlet", "dimension", None), ("orders", "metric", "count")],
        [(f"o{i}", i) for i in range(31)],
    )
    assert classify(many) == "S4"
    series = tabular(
        [("period", "period", None), ("item", "dimension", None), ("orders", "metric", "count")],
        [(p, f"i{i}", i) for p in range(3) for i in range(9)],
    )
    assert classify(series) == "S7"


def test_top_15_plus_others_only_for_additive(rst_resolved: Any) -> None:
    rows = [(f"Store {i:02d}", Decimal(100 + i)) for i in range(20)]
    ctx = ChartContext(model=rst_resolved, title_window="previous month")
    additive = tabular([("outlet", "dimension", None), ("net_sales", "metric", "currency")], rows)
    values = build(additive, ctx)[0]["spec"]["data"]["values"]
    assert len(values) == TOP_N_BARS + 1 and values[-1]["outlet"] == "Others"
    assert values[-1]["net_sales"] == pytest.approx(sum(100 + i for i in range(5)))
    assert values[-1]["__others"] == 5
    ratio = tabular([("outlet", "dimension", None), ("aov", "metric", "currency")], rows)
    values = build(ratio, ctx)[0]["spec"]["data"]["values"]
    assert len(values) == TOP_N_BARS and all(v["outlet"] != "Others" for v in values)
    assert values[0]["aov"] == 119.0  # sorted descending


def _scalar_compare(metric: str, base: int, other: int) -> CompareResult:
    t = tabular([(metric, "metric", "count")], [(base,)])
    delta = base - other
    row = CompareRow({}, {metric: {"base": base, "other": other, "delta": delta,
                                   "delta_pct": 100.0 * delta / other}})  # fmt: skip
    return CompareResult("c", t, t, "previous_period", (), (metric,), (row,))


def test_delta_colour_follows_metric_direction(rst_yaml: str) -> None:
    yaml = rst_yaml.replace(
        "- id: cancelled_orders\n", "- id: cancelled_orders\n  direction: down_good\n"
    )
    model = load_model_text(yaml)
    assert model.model.metric("cancelled_orders").direction == "down_good"
    ctx = ChartContext(model=model, title_window="current month")
    up_good_drop = build(_scalar_compare("net_sales", 90, 100), ctx)[0]
    down_good_drop = build(_scalar_compare("cancelled_orders", 90, 100), ctx)[0]
    neutral_drop = build(_scalar_compare("orders", 90, 100), ctx)[0]
    assert up_good_drop["delta_colour"] == "#D55E00"  # vermillion: bad
    assert down_good_drop["delta_colour"] == "#009E73"  # bluish green: good
    assert neutral_drop["delta_colour"] not in ("#D55E00", "#009E73")
    for v in (up_good_drop, down_good_drop, neutral_drop):
        assert_valid_vega_lite(v["spec"])


def test_label_expr_follows_locale_and_metric_currency() -> None:
    indian = label_expr("currency", "INR", "en-IN")
    assert "'₹'" in indian and "' Cr'" in indian and "' L'" in indian  # CHF-01, CHF-02
    intl = label_expr("currency", "USD", "en-US")
    assert "'$'" in intl and "~s" in intl and "Cr" not in intl
    assert label_expr("percent", None, "en-IN").endswith("'%'")
    assert "'₹'" not in label_expr("count", "INR", "en-IN")


def test_palette_is_okabe_ito_and_at_most_8() -> None:
    assert len(PALETTE) <= 8
    assert PALETTE[0].upper() in {"#0072B2", "#E69F00", "#56B4E9", "#009E73", "#F0E442",
                                  "#D55E00", "#CC79A7", "#000000"}  # fmt: skip


def test_echarts_adapter(rst_resolved: Any) -> None:
    ctx = ChartContext(model=rst_resolved, title_window="previous month")
    bar = build(tabular([("outlet", "dimension", None), ("orders", "metric", "count")],
                        [("A", 3), ("B", 9), ("C", 5)]), ctx)[0]  # fmt: skip
    e = to_echarts(bar)
    assert e is not None and e["yAxis"]["data"] == ["A", "C", "B"] and e["xAxis"]["min"] == 0
    line = build(tabular([("period", "period", None), ("orders", "metric", "count")],
                         [("2026-09-01", 3), ("2026-09-08", 9), ("2026-09-15", 5)]), ctx)[0]  # fmt: skip
    e = to_echarts(line)
    assert e is not None and e["series"][0]["data"] == [3, 9, 5]
