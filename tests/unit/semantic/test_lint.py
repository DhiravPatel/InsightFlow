"""Semantic model schema and lint (SM-01, SM-02, VI-01, ACC-M08, ACC-M11, ACC-M22, ACC-M23)."""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from insightflow.catalog.connectors.base import IntrospectScope
from insightflow.catalog.discovery import discover
from insightflow.context.runtime import OperationScope
from insightflow.errors import SemanticModelError
from insightflow.semantic import load_model_text
from tests.fixtures.rst_model import MODEL_BASE

# Spec XIII.5 example, completed with the entities/joins it references.
SPEC_XIII5 = """
semantic_model: {id: acme, version: 1}
entities:
  - {id: bills, table: bills, key: bill_id}
  - {id: outlets, table: outlets, key: outlet_id}
joins:
  - {id: bo, left: bills.outlet_id, right: outlets.outlet_id, cardinality: many_to_one, status: approved}
metrics:
  - id: net_sales
    label: Net sales
    synonyms: [net revenue, sales, revenue after discount, bikri]
    owner: finance@acme
    type: sum
    expression: bills.sub_total - bills.discount_amount
    filters: ["bills.status = 'settled'", "bills.is_test = false"]
    time: {column: bills.settled_at, timezone: Asia/Kolkata}
    unit: currency
    currency: INR
    direction: up_good
    additive: true
    plausible_range: {min: 0}
    persona_default: [frontline, team_lead, manager, vp, founder]
    certified: false
    version: 3
dimensions:
  - id: outlet
    column: outlets.outlet_name
    key: outlets.outlet_id
    synonyms: [store, branch, restaurant, location, dukaan]
    indexable: true
    org_binding: store
  - id: channel
    column: bills.order_source
    values_alias: {SWG: Swiggy, ZMT: Zomato, DIN: Dine-in, TKW: Takeaway}
    indexable: true
"""


def load(text: str, catalog: Any = None) -> Any:
    return load_model_text(text, catalog)


def mutate(fn: Any, base: str = MODEL_BASE) -> str:
    doc = yaml.safe_load(base)
    fn(doc)
    return yaml.safe_dump(doc)


def issues_of(text: str, catalog: Any = None) -> str:
    with pytest.raises(SemanticModelError) as e:
        load(text, catalog)
    return "\n".join(e.value.issues) or e.value.detail


def test_spec_example_loads() -> None:
    rm = load(SPEC_XIII5)
    assert rm.metrics["net_sales"].base_entity == "bills"
    assert rm.vocabulary["bikri"] == "net_sales"
    assert any("SM-01" in str(w) for w in rm.warnings)  # draft: fewer than 3 golden tests


def test_fixture_model_resolves_bases_and_components() -> None:
    rm = load(MODEL_BASE)
    assert rm.metrics["qty_sold"].base_entity == "bill_items"
    assert rm.metrics["aov"].components == ("net_sales", "orders")
    assert rm.metrics["discount_pct"].components == ("discount_amount", "gross_sales")


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        (lambda d: d["metrics"].append(dict(d["metrics"][0])), "duplicate metrics ids"),
        (lambda d: d["metrics"][0].update(currency=None), "must declare currency"),
        (lambda d: d["metrics"][0].update(expression="UPPER(bills.status)"), "Upper is not allowed"),
        (lambda d: d["metrics"][0].update(filters=["bills.sub_total"]), "boolean"),
        (lambda d: d["metrics"][0].update(calendar="nope"), "unknown calendar"),
        (lambda d: d["metrics"][0].update(time={"column": "ghosts.at"}), "unknown entity"),
        (lambda d: d["metrics"][5].update(additive=True), "ACC-M23"),
        (lambda d: d["metrics"][6].update(expression="discount_amount + orders"), "ACC-M11"),
        (lambda d: d["metrics"].append({"id": "x", "label": "x", "type": "ratio", "numerator": "net_sales",
                                        "denominator": "ghost", "unit": "ratio"}), "unknown component"),
        (lambda d: d["dimensions"][-1].update(indexable=True), "VI-01"),
        (lambda d: d["dimensions"].append({"id": "net_sales", "column": "bills.status"}), "both a metric and a dimension"),
        (lambda d: d["metrics"][0].update(synonyms=["platform"]), "SM-02"),
        (lambda d: d["metrics"][0].update(certified=True, owner=None), "SM-01"),
        (lambda d: d["metrics"][0].update(freshness_sla="2 hours"), "ISO-8601"),
        (lambda d: d["metrics"].append({"id": "y", "label": "y", "type": "sum", "expression": "bills.sub_total",
                                        "time": {"column": "bills.settled_at"}, "entity": "bill_items",
                                        "unit": "count"}), "ACC-M08"),
        (lambda d: d["metrics"].append({"id": "z", "label": "z", "type": "count_distinct", "unit": "count"}), "ACC-M22"),
        (lambda d: d["joins"].pop(1), "no join path from bill_items to bills"),
    ],
)  # fmt: skip
def test_lint_errors(change: Any, needle: str) -> None:
    assert needle in issues_of(mutate(change))


def test_ambiguous_terms_become_clarification_rules() -> None:
    def make_ambiguous(d: dict[str, Any]) -> None:
        d["metrics"][1]["synonyms"] = ["sales"]  # gross_sales also claims "sales"
        d["ambiguous_terms"] = ["sales"]

    rm = load(mutate(make_ambiguous))
    assert rm.clarification_rules["sales"] == ("gross_sales", "net_sales")
    assert "sales" not in rm.vocabulary


def test_lint_against_catalog(conn: Any) -> None:
    snap = discover(conn, IntrospectScope(), OperationScope())
    load(MODEL_BASE, snap)  # clean against the real schema

    def ghost_column(d: dict[str, Any]) -> None:
        d["metrics"][0]["expression"] = "bills.sub_totl - bills.discount_amount"

    assert "not found in table" in issues_of(mutate(ghost_column), snap)

    def index_pii(d: dict[str, Any]) -> None:
        d["dimensions"].append({"id": "email", "column": "customers.email", "indexable": True})

    assert "catalog classifies customers.email as email" in issues_of(mutate(index_pii), snap)


def test_all_errors_reported_at_once() -> None:
    def many(d: dict[str, Any]) -> None:
        d["metrics"][0]["expression"] = "UPPER(bills.x)"
        d["metrics"][2]["calendar"] = "nope"
        d["dimensions"][-1]["indexable"] = True

    text = issues_of(mutate(many))
    assert text.count("ERROR") >= 3


def test_schema_errors_are_listed() -> None:
    text = issues_of("semantic_model: {id: Bad Id, version: 0}\nmetrics: [{id: x}]\n")
    assert "semantic_model.id" in text and "SCHEMA" in text


def test_yaml_must_be_safe() -> None:
    with pytest.raises(SemanticModelError):
        load("!!python/object/apply:os.system ['echo pwned']")
