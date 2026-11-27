"""Phase 5 metric semantics on the pack fixtures (ADR-039, ADR-040): per-entity aggregation,
like-for-like cohorts, allocation of bill amounts (ACC-M08 rewrite), ambiguous terms."""

from __future__ import annotations

from typing import Any

import pytest


def ask(env: Any, q: str, persona: str = "founder") -> Any:
    return env.client.ask(q, env.principal(persona), now=env.now)


def _metric_col(r: Any, mid: str) -> int:
    return list(r.data.columns).index(mid)


@pytest.mark.parametrize("metric", ["net sales", "gross sales", "discount amount", "covers"])
@pytest.mark.parametrize("dim", ["category", "item", "payment mode"])
def test_allocated_breakdowns_reconcile_to_the_total(
    rst_pack_env: Any, metric: str, dim: str
) -> None:
    total = ask(rst_pack_env, f"{metric} last month")
    r = ask(rst_pack_env, f"{metric} by {dim} last month")
    mid = total.kpis[0].metric_id
    parts = sum(float(row[_metric_col(r, mid)] or 0) for row in r.data.rows)
    assert r.status == "answered" and parts == pytest.approx(float(total.kpis[0].value), rel=1e-9)
    assert any("is split across" in a and "add up to the total" in a for a in r.assumptions)


def test_two_allocations_and_unattributable_breakdowns_are_refused(rst_pack_env: Any) -> None:
    r = ask(rst_pack_env, "net sales by category and payment mode last month")
    assert r.status == "unsupported" and "two different allocations" in r.answer
    r = ask(rst_pack_env, "Show food cost % by daypart for last 30 days")
    assert r.status == "unsupported" and r.data is None  # consumption has no daypart (ADR-040)


def test_repeat_rate_and_table_turnover(rst_pack_env: Any) -> None:
    r = ask(rst_pack_env, "repeat customer rate by outlet last month")
    vals = {row[0]: row[_metric_col(r, "repeat_rate")] for row in r.data.rows}
    assert r.status == "answered" and all(v is None or 0 <= v <= 100 for v in vals.values())
    r = ask(rst_pack_env, "table turnover last month")
    assert r.status == "answered" and 0 < float(r.kpis[0].value) < 50


def test_new_customers_are_scoped_through_their_first_bill(rst_pack_env: Any) -> None:
    r = ask(rst_pack_env, "new customers by outlet last month", persona="team_lead")
    assert r.status == "answered"  # was denied: customers had no path to the outlet scope
    assert {row[0] for row in r.data.rows} <= {"Powai"}


def test_like_for_like_excludes_stores_open_under_13_months(rtl_pack_env: Any) -> None:
    r = ask(rtl_pack_env, "like-for-like sales growth by store last month", persona="vp")
    stores = {row[0] for row in r.data.rows if row[_metric_col(r, "like_for_like_growth")]}
    assert r.status == "answered" and stores and "Noida" not in stores  # opened 2025-12-01
    assert any("on or before" in a for a in r.assumptions)
    assert any("364 days earlier" in a for a in r.assumptions)


def test_sales_per_sqft_and_ambiguous_terms(rtl_pack_env: Any, rst_pack_env: Any) -> None:
    r = ask(rtl_pack_env, "What is the sales per sq ft last month?", persona="vp")
    assert r.status == "answered" and r.kpis[0].metric_id == "sales_per_sqft"
    r = ask(rtl_pack_env, "What were growth last month?", persona="analyst")
    assert r.status == "needs_clarification"
    r = ask(rst_pack_env, "What were customers last month?", persona="analyst")
    assert r.status == "needs_clarification"
    r = ask(rtl_pack_env, "net sales per employee last month", persona="vp")
    assert r.status == "abstained" and "net sales per employee" in r.answer
