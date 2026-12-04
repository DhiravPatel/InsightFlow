"""Decomposition (§105), forecasting (§106) and threshold extraction (§107) as pure functions."""

from __future__ import annotations

import math
import random
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from insightflow.agent.decompose import additive, gini, mix_rate, rank
from insightflow.agent.forecast import forecast_remaining, likelihood
from insightflow.agent.threshold import extract_target, extract_thresholds, units_compatible

money = st.floats(0, 1e6, allow_nan=False, allow_infinity=False)


@given(st.dictionaries(st.sampled_from("abcdefgh"), money, max_size=8),
       st.dictionaries(st.sampled_from("abcdefgh"), money, max_size=8))  # fmt: skip
def test_additive_contributions_sum_to_the_change(
    before: dict[str, float], after: dict[str, float]
) -> None:
    d = additive("x", before, after, sum(before.values()), sum(after.values()))
    assert math.isclose(sum(c.contribution for c in d.contributions), d.delta, abs_tol=1e-6)
    assert abs(d.remainder) < 1e-6


@given(st.dictionaries(st.sampled_from("abcdefg"), st.tuples(money, st.floats(0.5, 1e4)), min_size=1, max_size=7),
       st.dictionaries(st.sampled_from("abcdefg"), st.tuples(money, st.floats(0.5, 1e4)), min_size=1, max_size=7),
       st.sampled_from([1.0, 100.0]))  # fmt: skip
def test_mix_plus_rate_equals_delta(before: dict, after: dict, scale: float) -> None:
    """IF-SYS-105-V02: mix + rate = ΔR per member and in total (within 1e-9 relative)."""
    d = mix_rate("x", before, after, scale=scale)
    total = sum(c.contribution for c in d.contributions)
    assert math.isclose(total, d.delta, rel_tol=1e-9, abs_tol=1e-9)
    for c in d.contributions:
        assert c.mix is not None and c.rate is not None
        assert math.isclose(c.mix + c.rate, c.contribution, rel_tol=1e-12, abs_tol=1e-12)


def test_mix_rate_identifies_pure_mix_and_pure_rate() -> None:
    # Same rates, more weight on the high-rate member -> the change is all mix.
    d = mix_rate("x", {"a": (10, 10), "b": (50, 10)}, {"a": (10, 10), "b": (150, 30)})
    assert sum(c.rate for c in d.contributions) == pytest.approx(0)
    # Same weights, one rate changes -> the change is all rate.
    d = mix_rate("x", {"a": (10, 10), "b": (50, 10)}, {"a": (20, 10), "b": (50, 10)})
    assert sum(c.mix for c in d.contributions) == pytest.approx(0)


def test_small_base_and_ranking() -> None:
    d = additive("outlet", {"a": 1.0, "b": 100.0}, {"a": 10.0, "b": 80.0}, 101, 90)
    small = {c.member: c.small_base for c in d.contributions}
    assert (
        small == {"a": True, "b": False}
        and next(c for c in d.contributions if c.member == "a").pct_change is None
    )
    concentrated = additive(
        "x", {"a": 100, "b": 100, "c": 100}, {"a": 10, "b": 100, "c": 100}, 300, 210
    )
    spread = additive("y", {"a": 100, "b": 100, "c": 100}, {"a": 70, "b": 70, "c": 70}, 300, 210)
    assert concentrated.gini > spread.gini and rank([spread, concentrated])[0].dimension == "x"
    assert concentrated.explained_share() == pytest.approx(1.0)
    assert gini([1, 1, 1]) == pytest.approx(0) and gini([0, 0, 9]) > 0.6


def _series(n: int, seed: int = 1) -> tuple[list[float], list[int]]:
    rng = random.Random(seed)
    vals = [100 + (40 if i % 7 in (5, 6) else 0) + rng.uniform(-10, 10) for i in range(n)]
    return vals, [i % 7 for i in range(n)]


@pytest.mark.parametrize("n", [3, 15, 56])
def test_forecast_always_has_an_interval_and_method(n: int) -> None:
    hist, wd = _series(n)
    f = forecast_remaining(hist, wd, [(n + i) % 7 for i in range(10)])
    assert f.lo <= f.point <= f.hi and f.interval == 0.8 and f.method
    assert f.hi > f.lo or f.sigma_daily == 0  # IF-SYS-106-V02: never a bare point
    if n < 14:
        assert f.method == "run_rate"


def test_method_ladder_prefers_lower_backtest_error() -> None:
    hist, wd = _series(56)
    f = forecast_remaining(hist, wd, [(56 + i) % 7 for i in range(14)])
    errors = {k: v for k, v in f.candidates.items() if v is not None}
    assert f.method in errors and f.backtest_mape == min(errors.values())
    assert {"run_rate", "linear", "seasonal_naive"} <= set(f.candidates)


def test_likelihood_mapping() -> None:
    assert likelihood(110, 130, 100, "gte") == "likely"
    assert likelihood(80, 95, 100, "gte") == "unlikely"
    assert likelihood(90, 120, 100, "gte") == "uncertain"
    assert likelihood(20, 30, 33.9, "lte") == "likely"
    assert likelihood(34, 40, 33.9, "lte") == "unlikely"


THRESHOLD_CORPUS = [
    (
        "Discount must not exceed 9.4% of gross sales per outlet per month.",
        ("9.4", "percent", "lte", "month"),
    ),
    (
        "The cancellation rate of an outlet must not exceed 8.3% of all orders in any week.",
        ("8.3", "percent", "lte", "week"),
    ),
    (
        "A captain must not void more than 2 KOT items in a single day.",
        ("2", "count", "lte", "day"),
    ),
    (
        "Markdown value per department must not exceed ₹1,234 in any week.",
        ("1234", "currency", "lte", "week"),
    ),
    (
        "Shrinkage per store must not exceed ₹5,000 per quarter.",
        ("5000", "currency", "lte", "quarter"),
    ),
    (
        "Gross margin of every brand must be at least 22.5% of net sales each month.",
        ("22.5", "percent", "gte", None),
    ),
    (
        "Refund rate shall not exceed 4 percent per store per month.",
        ("4", "percent", "lte", "month"),
    ),
    (
        "Each outlet keeps a cash float of no more than Rs. 2,000 per day.",
        ("2000", "currency", "lte", "day"),
    ),
    ("Food cost should not exceed 32% of food sales monthly.", ("32", "percent", "lte", "month")),
    ("Every store must hold a minimum of 3 fire drills per year.", ("3", "count", "gte", "year")),
]
DISTRACTORS = [
    "Discounts above the cap need written approval from the area manager within 2 days.",
    "Review this SOP every 6 months.",
    "Open the outlet 30 minutes before service.",
    "Version 2 replaces the 2025 policy.",
]


@pytest.mark.parametrize(("sentence", "want"), THRESHOLD_CORPUS)
def test_threshold_corpus(sentence: str, want: tuple[str, str, str, str | None]) -> None:
    [t] = extract_thresholds(sentence)
    assert (str(t.value), t.unit, t.comparator) == want[:3]
    if want[3]:
        assert t.period == want[3]
    assert t.quote == sentence  # cited verbatim


@pytest.mark.parametrize("sentence", DISTRACTORS)
def test_distractor_numbers_are_not_thresholds(sentence: str) -> None:
    assert extract_thresholds(sentence) == []


def test_targets_and_units() -> None:
    t = extract_target("Food cost % target for October 2026: at most 33.9%.")
    assert t is not None and (t.value, t.unit, t.comparator, t.period) == (
        Decimal("33.9"),
        "percent",
        "lte",
        "month",
    )
    t = extract_target("Average order value target for FY 2026-27: ₹788.")
    assert t is not None and (t.value, t.unit, t.period) == (
        Decimal("788"),
        "currency",
        "fiscal_year",
    )
    assert extract_target("Owner: finance.") is None
    assert units_compatible("percent", "percent") and not units_compatible("percent", "currency")
    assert units_compatible("count", "quantity") and not units_compatible("currency", "count")


def test_hidden_members_are_not_zeros_and_stay_in_the_remainder() -> None:
    """OH-07 / M29: a value withheld by small-cell suppression gets no contribution."""
    before = {"a": 1.0, "b": None, "c": None}  # b and c hidden in the earlier period
    after = {"a": None, "b": 5.0, "c": 1.0}  # a hidden in the later period
    d = additive("dept", before, after, 7, 6, hidden={"a", "b", "c"})
    assert d.contributions == [] and d.hidden == ["a", "b", "c"]
    assert d.remainder == pytest.approx(-1.0)  # the whole measured change is unexplained
    naive = additive("dept", before, after, 7, 6)  # what the agent used to do
    assert next(c for c in naive.contributions if c.member == "b").contribution == 5.0
    part = additive("dept", {"a": 3.0, "b": 2.0}, {"a": 1.0, "b": None}, 5, 4, hidden={"b"})
    assert [c.member for c in part.contributions] == ["a"] and part.hidden == ["b"]
    m = mix_rate("dept", {"a": (1, 10), "b": (None, None)}, {"a": (2, 10), "b": (3, 10)},
                 hidden={"b"})  # fmt: skip
    assert [c.member for c in m.contributions] == ["a"] and m.hidden == ["b"]


def test_ranking_prefers_a_breakdown_that_reconciles() -> None:
    from insightflow.agent.decompose import RECONCILE_TOL, unreconciled

    assert unreconciled(-1.0, -1.0, 7, 6) == 0.0
    assert unreconciled(5.0, -1.0, 7, 6) == pytest.approx(6.0)  # parts +5 vs total -1
    assert unreconciled(0.97, 1.0, 100, 101) == pytest.approx(0.03)
    assert unreconciled(0.97, 1.0, 100, 101) <= RECONCILE_TOL
    assert unreconciled(1.0, 0.0, 5, 5) == float("inf")
    # a suppressed breakdown looks concentrated (one visible member): it must not win
    fake = additive("dept", {"x": 0.0, "y": 0.0}, {"x": 5.0, "y": 0.0}, 7, 6)
    fake.unreconciled = unreconciled(5.0, -1.0, 7, 6)
    real = additive("type", {"p": 4.0, "q": 3.0}, {"p": 3.5, "q": 2.5}, 7, 6)
    assert fake.gini > real.gini  # concentration alone would pick the suppressed breakdown
    assert not fake.reconciles and real.reconciles
    assert [d.dimension for d in rank([fake, real])] == ["type", "dept"]
