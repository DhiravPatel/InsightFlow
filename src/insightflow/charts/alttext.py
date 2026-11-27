"""Alt text for charts (CHF-07, UI-04): the main pattern, using verified numbers only.

The text is composed from the same result cells as the chart and then passed through the
claim checker by the caller, so an unverifiable number can never reach a screen reader.
"""

from __future__ import annotations

from typing import Any

from insightflow.execute.coordinator import CompareResult, TabularResult
from insightflow.narrative.templates import fmt
from insightflow.semantic.lint import ResolvedModel


def _meta(model: ResolvedModel, mid: str) -> tuple[str, str | None, str | None]:
    m = model.model.metric(mid)
    return (m.label, m.unit, m.currency) if m else (mid, None, None)


def alt_text(
    vis: dict[str, Any], res: TabularResult | CompareResult, model: ResolvedModel, locale: str
) -> str:
    kind = vis["kind"]
    if isinstance(res, CompareResult):
        lead = res.metrics[0]
        label, unit, cur = _meta(model, lead)
        if not res.key_columns and res.rows:
            e = res.rows[0].values[lead]
            if unit == "percent":  # CHF-03
                pct = (
                    f", a change of {e['delta']:+.1f} points" if e.get("delta") is not None else ""
                )
            else:
                pct = (
                    f", a change of {e['delta_pct']:+.1f}%"
                    if e.get("delta_pct") is not None
                    else ""
                )
            base, other = fmt(e["base"], unit, cur, locale), fmt(e["other"], unit, cur, locale)
            return f"Headline number: {label} {base} against {other}{pct}."
        return (
            f"Grouped bar chart of {label} for {len(res.rows)} members, "
            "current period against the comparison period."
        )
    recs = res.records()
    lead = res.metric_columns[0]
    label, unit, cur = _meta(model, lead)
    dims = [c.name for c in res.output if c.role == "dimension"]
    valid = [r for r in recs if r.get(lead) is not None]

    def who(r: dict[str, Any]) -> str:
        return " / ".join("(blank)" if r[d] is None else str(r[d]) for d in dims)

    if kind == "kpi":
        return f"Headline number: {label} {fmt(recs[0].get(lead), unit, cur, locale)}."
    if kind in ("bar", "grouped_bar", "dual_panel", "heatmap") and dims and valid:
        hi = max(valid, key=lambda r: r[lead])
        lo = min(valid, key=lambda r: r[lead])
        name = {
            "bar": "Bar chart",
            "grouped_bar": "Grouped bar chart",
            "dual_panel": "Side-by-side bar charts",
            "heatmap": "Heatmap",
        }[kind]
        return (
            f"{name} of {label} across {len(recs)} rows; highest {who(hi)} at "
            f"{fmt(hi[lead], unit, cur, locale)}, lowest {who(lo)} at "
            f"{fmt(lo[lead], unit, cur, locale)}."
        )
    if kind == "multi_line" and valid and dims:
        periods = sorted({r["period"] for r in recs if r.get("period") is not None})
        series = {r[dims[0]] for r in recs}
        latest = [r for r in valid if r.get("period") == periods[-1]] if periods else []
        text = f"Line chart of {label}, {len(series)} series over {len(periods)} periods"
        if latest:
            top = max(latest, key=lambda r: r[lead])
            text += (
                f"; in the latest period {periods[-1]} the highest is {who(top)} at "
                f"{fmt(top[lead], unit, cur, locale)}"
            )
        tail = " The last period is incomplete." if vis.get("partial_last_period") else ""
        return text + "." + tail
    if kind in ("line", "multi_line") and valid:
        last = recs[-1]
        hi = max(valid, key=lambda r: r[lead])
        tail = " The last period is incomplete." if vis.get("partial_last_period") else ""
        return (
            f"Line chart of {label} over {len(recs)} periods; "
            f"latest {fmt(last.get(lead), unit, cur, locale)}, "
            f"highest {fmt(hi[lead], unit, cur, locale)}.{tail}"
        )
    return f"Chart of {label}."
