"""Owner-expression allow-list (ADR-004)."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlglot import exp

from insightflow.errors import SemanticModelError
from insightflow.semantic.expressions import _ALLOWED, parse_expression, parse_formula


@pytest.mark.parametrize(
    "text",
    [
        "bills.sub_total - bills.discount_amount",
        "COALESCE(bills.sub_total, 0) * 1.18",
        "CASE WHEN bills.status = 'settled' THEN bills.sub_total ELSE 0 END",
        "NULLIF(bills.covers, 0)",
        "ROUND(ABS(bills.sub_total), 2)",
        "CAST(bills.qty AS DECIMAL(10, 2))",
    ],
)
def test_allowed_expressions(text: str) -> None:
    p = parse_expression(text)
    assert p.entities == {"bills"}


@pytest.mark.parametrize(
    "text",
    [
        "bills.status = 'settled'",
        "bills.is_test = false",
        "bills.order_source IN ('SWG', 'ZMT')",
        "bills.customer_id IS NOT NULL",
        "bills.sub_total BETWEEN 0 AND 100000",
        "NOT (bills.status = 'cancelled') AND bills.covers > 0",
    ],
)
def test_allowed_predicates(text: str) -> None:
    parse_expression(text, predicate=True)


@pytest.mark.security
@pytest.mark.parametrize(
    "text",
    [
        "(SELECT MAX(sub_total) FROM bills)",
        "bills.id IN (SELECT id FROM other)",
        "UPPER(bills.status)",
        "load_extension('x')",
        "bills.sub_total; DROP TABLE bills",
        "bills.sub_total -- comment",
        "bills.sub_total /* c */",
        "sub_total",
        "main.bills.sub_total",
        "CAST(bills.x AS TEXT)",
        "SUM(bills.sub_total)",
        "bills.sub_total OVER ()",
        "",
        "   ",
        "x" * 2001,
    ],
)
def test_disallowed_expressions(text: str) -> None:
    with pytest.raises(SemanticModelError):
        parse_expression(text)


def test_filter_must_be_boolean() -> None:
    with pytest.raises(SemanticModelError, match="boolean"):
        parse_expression("bills.sub_total + 1", predicate=True)


def test_formula_over_metric_ids() -> None:
    f = parse_formula("discount_amount / gross_sales * 100", where="m")
    assert f.metrics == {"discount_amount", "gross_sales"}
    for bad in ("bills.discount / gross_sales", "UPPER(a)", "a; b", "(SELECT 1)"):
        with pytest.raises(SemanticModelError):
            parse_formula(bad, where="m")


_TOKENS = ["bills.a", "bills.b", "x", "1", "'s'", "+", "-", "*", "/", "=", "AND", "OR", "NOT",
           "(", ")", ",", "SELECT", "FROM", "CASE", "WHEN", "THEN", "END", "IN", "IS", "NULL",
           "COALESCE", "UPPER", "SUM", "OVER", "CAST", "AS", "TEXT", "INT", "LIKE", "EXISTS"]  # fmt: skip


@settings(max_examples=400, deadline=None)
@given(st.lists(st.sampled_from(_TOKENS), min_size=1, max_size=12))
def test_accepted_expressions_contain_only_allowed_nodes(tokens: list[str]) -> None:
    """Invariant: whatever random token soup is accepted, its AST is inside the allow-list."""
    try:
        p = parse_expression(" ".join(tokens))
    except SemanticModelError:
        return
    assert all(isinstance(n, _ALLOWED) for n in p.ast.walk())
    assert not any(isinstance(n, exp.Select | exp.Subquery | exp.Anonymous) for n in p.ast.walk())
