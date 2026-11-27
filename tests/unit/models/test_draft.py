"""Schema slice for model drafting (IF-SYS-103-V01, ACC-M03)."""

from __future__ import annotations

from insightflow.models.draft import MAX_SLICE_COLUMNS, MAX_SLICE_TABLES, table_slice


def test_slice_is_bounded_and_relevance_first() -> None:
    catalog = {f"t{i:02d}": [f"c{i}_{j}" for j in range(10)] for i in range(20)}
    catalog["payments"] = ["payment_id", "mode", "amount"]
    out = table_slice("payments grouped by mode", catalog)
    assert next(iter(out)) == "payments"  # the table the question names comes first
    assert len(out) <= MAX_SLICE_TABLES == 12
    assert sum(len(c) for c in out.values()) <= MAX_SLICE_COLUMNS == 60
    assert table_slice("anything", {}) == {}
