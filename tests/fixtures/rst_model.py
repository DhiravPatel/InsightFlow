"""Semantic model for the RST fixture plus a pure-Python reference implementation."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

import yaml

from tests.fixtures.rst import OUTLETS, Fixture

MODEL_BASE = """
semantic_model: {id: rst_fixture, version: 1}
entities:
  - {id: bills, table: bills, key: bill_id, grain: one row per bill}
  - {id: bill_items, table: bill_items, key: bill_item_id, grain: one row per bill line}
  - {id: items, table: items, key: item_id}
  - {id: categories, table: categories, key: category_id}
  - {id: outlets, table: outlets, key: outlet_id}
  - {id: customers, table: customers, key: customer_id}
  - {id: payments, table: payments, key: payment_id}
joins:
  - {id: bills_outlets, left: bills.outlet_id, right: outlets.outlet_id, cardinality: many_to_one, status: approved}
  - {id: lines_bills, left: bill_items.bill_id, right: bills.bill_id, cardinality: many_to_one, status: approved}
  - {id: lines_items, left: bill_items.item_id, right: items.item_id, cardinality: many_to_one, status: approved}
  - {id: items_categories, left: items.category_id, right: categories.category_id, cardinality: many_to_one, status: approved}
  - {id: payments_bills, left: payments.bill_id, right: bills.bill_id, cardinality: many_to_one, status: approved}
  - {id: bills_customers, left: bills.customer_id, right: customers.customer_id, cardinality: many_to_one, status: unreviewed}
calendars:
  - {id: fiscal_in, fiscal_year_start: "04-01", week_start: monday, timezone: Asia/Kolkata}
metrics:
  - id: net_sales
    label: Net sales
    synonyms: [net revenue, sales, bikri]
    owner: finance@example.invalid
    type: sum
    expression: bills.sub_total - bills.discount_amount
    filters: ["bills.status = 'settled'", "bills.is_test = false"]
    time: {column: bills.settled_at, timezone: Asia/Kolkata}
    calendar: fiscal_in
    unit: currency
    currency: INR
    direction: up_good
    additive: true
    plausible_range: {min: 0}
    version: 1
  - id: gross_sales
    label: Gross sales
    owner: finance@example.invalid
    type: sum
    expression: bills.sub_total
    filters: ["bills.status = 'settled'", "bills.is_test = false"]
    time: {column: bills.settled_at, timezone: Asia/Kolkata}
    unit: currency
    currency: INR
    additive: true
  - id: discount_amount
    label: Discount amount
    owner: finance@example.invalid
    type: sum
    expression: bills.discount_amount
    filters: ["bills.status = 'settled'", "bills.is_test = false"]
    time: {column: bills.settled_at, timezone: Asia/Kolkata}
    unit: currency
    currency: INR
    additive: true
  - id: orders
    label: Orders
    synonyms: [bills, order count]
    owner: ops@example.invalid
    type: count
    entity: bills
    filters: ["bills.status = 'settled'", "bills.is_test = false"]
    time: {column: bills.settled_at, timezone: Asia/Kolkata}
    unit: count
    additive: true
  - id: cancelled_orders
    label: Cancelled orders
    type: count
    entity: bills
    filters: ["bills.status = 'cancelled'", "bills.is_test = false"]
    time: {column: bills.settled_at, timezone: Asia/Kolkata}
    unit: count
    additive: true
  - id: aov
    label: Average order value
    synonyms: [average bill value, abv]
    owner: finance@example.invalid
    type: ratio
    numerator: net_sales
    denominator: orders
    unit: currency
    currency: INR
    additive: false
  - id: discount_pct
    label: Discount percent
    owner: finance@example.invalid
    type: derived
    expression: discount_amount / gross_sales * 100
    unit: percent
    additive: false
    plausible_range: {min: 0, max: 100}
  - id: qty_sold
    label: Quantity sold
    owner: ops@example.invalid
    type: sum
    expression: bill_items.qty
    filters: ["bills.status = 'settled'", "bills.is_test = false"]
    time: {column: bills.settled_at, timezone: Asia/Kolkata}
    entity: bill_items
    unit: quantity
    additive: true
  - id: customers_served
    label: Customers served
    type: count_distinct
    distinct_key: bills.customer_id
    filters: ["bills.status = 'settled'", "bills.is_test = false"]
    time: {column: bills.settled_at, timezone: Asia/Kolkata}
    unit: count
    additive: false
dimensions:
  - {id: outlet, label: Outlet, column: outlets.outlet_name, key: outlets.outlet_id, synonyms: [store, branch, dukaan], indexable: true, org_binding: store}
  - {id: city, label: City, column: outlets.city, synonyms: [shehar], indexable: true}
  - {id: channel, label: Order channel, column: bills.order_source, synonyms: [platform], indexable: true,
     values_alias: {SWG: Swiggy, ZMT: Zomato, DIN: Dine-in, TKW: Takeaway}}
  - {id: daypart, label: Daypart, column: bills.daypart, indexable: true}
  - {id: item, label: Item, column: items.item_name, key: items.item_id, synonyms: [dish], indexable: true, high_cardinality: true}
  - {id: category, label: Category, column: categories.category_name, indexable: true}
  - {id: payment_mode, label: Payment mode, column: payments.mode, synonyms: [tender], indexable: true}
  - {id: customer_name, label: Customer, column: customers.customer_name, pii: true}
glossary:
  - {term: revenue, maps_to: {metric: net_sales}}
ambiguous_terms: []
"""

TZ = "Asia/Kolkata"


def settled(b: dict[str, Any]) -> bool:
    return b["status"] == "settled" and not b["is_test"]


def in_range(ts: datetime, start: datetime, end: datetime) -> bool:
    return start <= ts < end


def ref_net_sales(fx: Fixture, start: datetime, end: datetime,
                  key: Callable[[dict[str, Any]], Any] | None = None) -> dict[Any, Decimal]:  # fmt: skip
    out: dict[Any, Decimal] = defaultdict(lambda: Decimal(0))
    for b in fx.bills():
        if settled(b) and in_range(b["settled_at"], start, end):
            out[key(b) if key else None] += b["sub_total"] - b["discount_amount"]
    return dict(out)


def ref_orders(fx: Fixture, start: datetime, end: datetime,
               key: Callable[[dict[str, Any]], Any] | None = None) -> dict[Any, int]:  # fmt: skip
    out: dict[Any, int] = defaultdict(int)
    for b in fx.bills():
        if settled(b) and in_range(b["settled_at"], start, end):
            out[key(b) if key else None] += 1
    return dict(out)


OUTLET_NAME = {o[0]: o[1] for o in OUTLETS}


def model_yaml(fx: Fixture, *, certified_request: bool = False) -> str:
    """Base model + golden tests whose expectations come from the Python reference."""
    jul, aug, sep, octo = (datetime(2026, m, 1) for m in (7, 8, 9, 10))
    by_outlet = lambda b: OUTLET_NAME[b["outlet_id"]]  # noqa: E731
    by_channel = lambda b: b["order_source"]  # noqa: E731
    ns_jul = ref_net_sales(fx, jul, aug)[None]
    ns_aug = ref_net_sales(fx, aug, sep, by_outlet)
    ns_sep_ch = ref_net_sales(fx, sep, octo, by_channel)
    or_jul = ref_orders(fx, jul, aug)[None]
    or_aug = ref_orders(fx, aug, sep, by_outlet)
    or_sep_ch = ref_orders(fx, sep, octo, by_channel)
    aov_aug = {k: float(ns_aug[k]) / or_aug[k] for k in or_aug}
    tests: list[dict[str, Any]] = []

    def window(a: datetime, b: datetime) -> dict[str, str]:
        return {"start": a.date().isoformat(), "end": b.date().isoformat()}

    for metric, scalar, outlet_rows, channel_rows in (
        ("net_sales", float(ns_jul), {k: float(v) for k, v in ns_aug.items()},
         {k: float(v) for k, v in ns_sep_ch.items()}),
        ("orders", or_jul, or_aug, or_sep_ch),
        ("aov", float(ns_jul) / or_jul, aov_aug,
         {k: float(ns_sep_ch[k]) / or_sep_ch[k] for k in or_sep_ch}),
    ):  # fmt: skip
        tests.append({"id": f"{metric}.scalar.jul", "metric": metric, "kind": "scalar",
                      "time": window(jul, aug), "timezone": TZ, "expected": {"value": scalar}})  # fmt: skip
        tests.append({"id": f"{metric}.by_outlet.aug", "metric": metric, "kind": "breakdown",
                      "dimensions": ["outlet"], "time": window(aug, sep), "timezone": TZ,
                      "expected": {"rows": [[k, v] for k, v in sorted(outlet_rows.items())]}})  # fmt: skip
        tests.append({"id": f"{metric}.by_channel_nulls.sep", "metric": metric, "kind": "edge",
                      "dimensions": ["channel"], "time": window(sep, octo), "timezone": TZ,
                      "expected": {"rows": [[k, v] for k, v in channel_rows.items()]}})  # fmt: skip
    doc = yaml.safe_load(MODEL_BASE)
    doc["golden_tests"] = tests
    for m in doc["metrics"]:
        m["golden_tests"] = [t["id"] for t in tests if t["metric"] == m["id"]]
        if certified_request and m["id"] in ("net_sales", "orders", "aov"):
            m["certified"] = True
    return yaml.safe_dump(doc, sort_keys=False)
