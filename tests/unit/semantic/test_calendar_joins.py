"""Calendar arithmetic (IF-SYS-026) and join graph (IF-SYS-025, ACC-M08)."""

from __future__ import annotations

from datetime import datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from insightflow.semantic import load_model_text
from insightflow.semantic.calendar import (
    PERIOD_UNITS,
    add_months,
    fiscal_year_label,
    period_start,
    shift,
)
from insightflow.semantic.model import Calendar
from tests.fixtures.rst_model import MODEL_BASE

IN = Calendar(id="in", fiscal_year_start="04-01", week_start="monday")
US = Calendar(id="us", fiscal_year_start="10-01", week_start="sunday")
DT = datetime(2026, 2, 18, 15, 42)  # a Wednesday


@pytest.mark.parametrize(
    ("unit", "cal", "expected"),
    [
        ("hour", IN, datetime(2026, 2, 18, 15)),
        ("day", IN, datetime(2026, 2, 18)),
        ("week", IN, datetime(2026, 2, 16)),
        ("week", US, datetime(2026, 2, 15)),
        ("month", IN, datetime(2026, 2, 1)),
        ("quarter", IN, datetime(2026, 1, 1)),
        ("year", IN, datetime(2026, 1, 1)),
        ("fiscal_quarter", IN, datetime(2026, 1, 1)),
        ("fiscal_year", IN, datetime(2025, 4, 1)),
        ("fiscal_quarter", US, datetime(2026, 1, 1)),
        ("fiscal_year", US, datetime(2025, 10, 1)),
    ],
)
def test_period_start(unit: str, cal: Calendar, expected: datetime) -> None:
    assert period_start(DT, unit, cal) == expected  # type: ignore[arg-type]


def test_month_arithmetic_clamps() -> None:
    assert add_months(datetime(2026, 1, 31), 1) == datetime(2026, 2, 28)
    assert add_months(datetime(2024, 3, 31), -1) == datetime(2024, 2, 29)
    assert shift(datetime(2026, 1, 1), "fiscal_year", -1) == datetime(2025, 1, 1)
    assert fiscal_year_label(datetime(2026, 5, 1), IN) == "FY2026-27"
    assert fiscal_year_label(datetime(2026, 2, 1), IN) == "FY2025-26"


@given(
    st.datetimes(min_value=datetime(1990, 1, 1), max_value=datetime(2090, 12, 31)),
    st.sampled_from(PERIOD_UNITS),
    st.sampled_from([IN, US, Calendar(id="c")]),
)
def test_period_start_properties(dt: datetime, unit: str, cal: Calendar) -> None:
    s = period_start(dt, unit, cal)  # type: ignore[arg-type]
    assert s <= dt < shift(s, unit, 1)  # type: ignore[arg-type]
    assert period_start(s, unit, cal) == s  # type: ignore[arg-type]
    assert shift(shift(s, unit, 3), unit, -3) == s  # type: ignore[arg-type]


def test_join_paths_and_fanout() -> None:
    g = load_model_text(MODEL_BASE).graph
    p = g.path("bill_items", "categories")
    assert p is not None and [s.join_id for s in p.steps] == ["lines_items", "items_categories"]
    assert not p.fanout
    back = g.path("bills", "bill_items")
    assert back is not None and back.fanout
    assert g.path("bills", "customers").unreviewed == ("bills_customers",)  # type: ignore[union-attr]
    assert g.path("outlets", "outlets") is not None
    assert g.path("bills", "nowhere") is None


def test_rejected_joins_are_never_used() -> None:
    text = MODEL_BASE.replace("cardinality: many_to_one, status: unreviewed}",
                              "cardinality: many_to_one, status: rejected}")  # fmt: skip
    assert load_model_text(text).graph.path("bills", "customers") is None
