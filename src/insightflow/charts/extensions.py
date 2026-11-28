"""Custom chart types: a shape matcher and a spec builder (EX-03, IF-SYS-008).

A plugin chart is offered for a result when ``matches(result)`` is true; ``build`` returns a
Vega-Lite v5 spec (start from :func:`base_spec`, which carries the palette, provenance and the
row cap), and ``describe`` returns the alt text in plain words.

Every spec a plugin builds is checked by :func:`accessibility_problems` *at run time*, the
same rules the built-in charts are tested against (Part XII): Okabe-Ito categorical palette
(CHF-05), a factual title without evaluative words (CHF-06), a description, alt text whose
every number traces to the result (CHF-07, via the claim checker in the API layer), at most
``MAX_EMBED_ROWS`` embedded rows, provenance in ``usermeta`` and a JSON-serializable spec. A
spec that fails any rule is dropped and logged; the answer keeps its built-in chart and its
data table (UI-04 table toggle), so a broken plugin can never ship an inaccessible chart.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from insightflow.charts.compiler import MAX_EMBED_ROWS, PALETTE, ChartContext, _base
from insightflow.errors import InsightFlowError
from insightflow.execute.coordinator import CompareResult, TabularResult

Result = TabularResult | CompareResult
EVALUATIVE = ("great", "amazing", "terrible", "awful", "bad", "good", "excellent", "poor", "!")
_NAME = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_META_KEYS = ("shape", "metric_ids", "period", "certified", "badge")


class ChartPluginError(InsightFlowError):
    code = "IF-PLUGIN-INVALID"


@dataclass(frozen=True, slots=True)
class ChartSpec:
    name: str
    matches: Callable[[Result], bool]
    build: Callable[[Result, ChartContext], dict[str, Any]]
    describe: Callable[[Result, ChartContext], str]
    #: Put the plugin chart first (True) or after the built-in charts (False).
    prefer: bool = False

    def validate(self) -> None:
        if not _NAME.match(self.name):
            raise ChartPluginError(f"invalid chart name {self.name!r}")


def base_spec(
    ctx: ChartContext, name: str, title: str, metrics: list[str], values: list[dict[str, Any]]
) -> dict[str, Any]:
    """The skeleton every plugin spec should start from (palette, provenance, row cap)."""
    spec = _base(ctx, f"plugin:{name}", title, metrics, ctx.title_window, values)
    return spec


def accessibility_problems(vis: dict[str, Any]) -> list[str]:
    """Empty when ``vis`` meets the Part XII accessibility rules (alt text checked later)."""
    out: list[str] = []
    spec = vis.get("spec")
    if not isinstance(spec, dict):
        return ["spec must be a Vega-Lite object"]
    if not str(spec.get("$schema", "")).startswith("https://vega.github.io/schema/vega-lite/v5"):
        out.append("$schema must be Vega-Lite v5")
    if not any(
        k in spec for k in ("mark", "layer", "concat", "hconcat", "vconcat", "facet", "repeat")
    ):
        out.append("spec has no mark or composition")
    title = spec.get("title")
    text = title.get("text") if isinstance(title, dict) else title
    if not isinstance(text, str) or not text.strip() or len(text) > 160:
        out.append("a factual title of at most 160 characters is required (CHF-06)")
    elif any(w in text.lower() for w in EVALUATIVE):
        out.append("title uses evaluative words (CHF-06)")
    if not isinstance(spec.get("description"), str) or not spec["description"].strip():
        out.append("description (screen-reader summary) is required")
    rng = (spec.get("config") or {}).get("range") or {}
    if rng.get("category") != list(PALETTE):
        out.append("config.range.category must be the Okabe-Ito palette (CHF-05)")
    values = (spec.get("data") or {}).get("values")
    if not isinstance(values, list) or len(values) > MAX_EMBED_ROWS:
        out.append(f"data.values must be a list of at most {MAX_EMBED_ROWS} rows")
    meta = spec.get("usermeta") or {}
    if not all(k in meta for k in _META_KEYS):
        out.append("usermeta provenance (shape, metric_ids, period, certified, badge) is required")
    if "url" in (spec.get("data") or {}):
        out.append("data must be embedded; external data URLs are not allowed")
    try:
        json.dumps(spec)
    except (TypeError, ValueError):
        out.append("spec must be JSON-serializable")
    return out


def build_plugin_charts(
    specs: list[ChartSpec], res: Result, ctx: ChartContext
) -> list[tuple[ChartSpec, dict[str, Any], str]]:
    """(spec, visualization, raw alt text) for every matching plugin that builds cleanly."""
    out = []
    for c in specs:
        try:
            if not c.matches(res):
                continue
            spec = c.build(res, ctx)
            alt = c.describe(res, ctx)
        except Exception:  # noqa: S112 - a broken plugin is skipped; built-in charts remain
            continue
        if not isinstance(spec, dict) or not isinstance(alt, str):
            continue
        spec.setdefault("description", alt)
        vis = {
            "shape": f"plugin:{c.name}",
            "kind": c.name,
            "spec": spec,
            "alt_text": alt,
            "data_table_ref": "data",
        }
        if not accessibility_problems(vis):
            out.append((c, vis, alt))
    return out
