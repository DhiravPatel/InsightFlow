"""Pure-Python reference for the restaurant pack metrics (golden metric tests, IF-SYS-113-V02)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from insightflow.packs.framework import Dataset
from insightflow.packs.refcalc import Atomic, Formula, Record, golden_set, ratio

TZ = "Asia/Kolkata"


def _ok(r: Record) -> bool:
    return not r["is_test"] and not r["is_duplicate"]


def _settled(r: Record) -> bool:
    return r["status"] == "settled" and _ok(r)


def _customer(r: Record) -> bool:
    return _settled(r) and r["customer_id"] is not None


def _net(r: Record) -> Any:
    return r["sub_total"] - r["discount_amount"]


# Allocation sources (ADR-040): non-void lines by line value; payments by amount paid.
ALLOC = ("lines_alloc", "payments_alloc")

ATOMICS = {
    "net_sales": Atomic("bills", "sum", _settled, _net, alloc=ALLOC),
    "gross_sales": Atomic("bills", "sum", _settled, lambda r: r["sub_total"], alloc=ALLOC),
    "orders": Atomic("bills", "count_distinct", _settled, lambda r: r["bill_id"], alloc=ALLOC),
    "covers": Atomic(
        "bills",
        "sum",
        lambda r: _settled(r) and r["order_source"] == "DIN",
        lambda r: r["pax"],
        alloc=ALLOC,
    ),
    "qty_sold": Atomic(
        "lines", "sum", lambda r: _settled(r) and not r["is_void"], lambda r: r["quantity"]
    ),
    "item_sales": Atomic(
        "lines", "sum", lambda r: _settled(r) and not r["is_void"], lambda r: r["net_amount"]
    ),
    "discount_amount": Atomic(
        "bills", "sum", _settled, lambda r: r["discount_amount"], alloc=ALLOC
    ),
    "cancelled_orders": Atomic(
        "bills",
        "count_distinct",
        lambda r: r["status"] == "cancelled" and _ok(r),
        lambda r: r["bill_id"],
    ),
    "all_orders": Atomic("bills", "count_distinct", _ok, lambda r: r["bill_id"]),
    "kot_void_count": Atomic("kots", "count", lambda r: r["kot_is_void"] and _ok(r)),
    "aggregator_net_sales": Atomic(
        "bills",
        "sum",
        lambda r: _settled(r) and r["order_source"] in ("SWG", "ZMT"),
        _net,
        alloc=ALLOC,
    ),
    "aggregator_commission": Atomic("aggs", "sum", _settled, lambda r: r["commission_amount"]),
    "tax_collected": Atomic(
        "bills", "sum", _settled, lambda r: (r["cgst"] or 0) + (r["sgst"] or 0) + (r["igst"] or 0)
    ),
    # TX-01 GST components and TX-02 aggregator settlement measures.
    "cgst": Atomic("bills", "sum", _settled, lambda r: r["cgst"]),
    "sgst": Atomic("bills", "sum", _settled, lambda r: r["sgst"]),
    "igst": Atomic("bills", "sum", _settled, lambda r: r["igst"]),
    "aggregator_gov": Atomic("aggs", "sum", _settled, lambda r: r["gross_order_value"]),
    "aggregator_discount": Atomic("aggs", "sum", _settled, lambda r: r["aggregator_discount"]),
    "merchant_discount": Atomic("aggs", "sum", _settled, lambda r: r["merchant_discount"]),
    "packaging_charges": Atomic("aggs", "sum", _settled, lambda r: r["packaging_charge"]),
    "aggregator_settlement": Atomic("aggs", "sum", _settled, lambda r: r["settlement_amount"]),
    "food_item_sales": Atomic(
        "lines",
        "sum",
        lambda r: _settled(r) and not r["is_void"] and r["is_food"],
        lambda r: r["net_amount"],
    ),
    "food_consumption": Atomic(
        "consumption", "sum", lambda r: True, lambda r: r["consumption_value"]
    ),
    # Customers counted at the bill that was their first (so outlet scope applies, ADR-039).
    "new_customers": Atomic(
        "bills",
        "count_distinct",
        lambda r: _customer(r) and r["settled_at"] == r["first_bill_at"],
        lambda r: r["customer_id"],
    ),
    "active_customers": Atomic("bills", "count_distinct", _customer, lambda r: r["customer_id"]),
    "repeat_customers": Atomic(
        "bills",
        "entity_count",
        _customer,
        entity=lambda r: r["customer_id"],
        distinct=lambda r: r["bill_id"],
        min_distinct=2,
    ),
    "dine_in_orders": Atomic(
        "bills",
        "count_distinct",
        lambda r: _settled(r) and r["order_source"] == "DIN",
        lambda r: r["bill_id"],
    ),
    # Tables x open days: one value per outlet per calendar day with a settled bill.
    "table_days": Atomic(
        "bills",
        "entity_sum",
        _settled,
        value=lambda r: r["tables_count"],
        entity=lambda r: (r["outlet_id"], r["settled_at"].date()),
    ),
}
FORMULAS = {
    "aov": Formula(("net_sales", "orders"), ratio()),
    "discount_pct": Formula(("discount_amount", "gross_sales"), ratio(100), coalesce=True),
    "cancellation_rate": Formula(("cancelled_orders", "all_orders"), ratio(100), coalesce=True),
    "aggregator_share": Formula(("aggregator_net_sales", "net_sales"), ratio(100), coalesce=True),
    "food_cost_pct": Formula(("food_consumption", "food_item_sales"), ratio(100), coalesce=True),
    # Non-additive components: no COALESCE in the compiler, none here.
    "repeat_rate": Formula(("repeat_customers", "active_customers"), ratio(100)),
    "table_turnover": Formula(("dine_in_orders", "table_days"), ratio()),
}

AUG, SEP, JUL, OCT = (datetime(2026, m, 1) for m in (8, 9, 7, 10))


def sources(ds: Dataset) -> dict[str, list[Record]]:
    outlets = {o["outlet_id"]: o for o in ds.records("outlets")}
    staff = {s["staff_id"]: s for s in ds.records("staff")}
    items = {i["item_id"]: i for i in ds.records("items")}
    cats = {c["category_id"]: c["category_name"] for c in ds.records("categories")}
    first = {c["customer_id"]: c["first_bill_at"] for c in ds.records("customers")}
    bills = {}
    for b in ds.records("bills"):
        o = outlets[b["outlet_id"]]
        cap = staff.get(b["captain_id"]) if b["captain_id"] is not None else None
        bills[b["bill_id"]] = {
            **b,
            "__ts": b["settled_at"],
            "outlet": o["outlet_name"],
            "city": o["city"],
            "channel": b["order_source"],
            "captain": cap["staff_name"] if cap else None,
            "tables_count": o["tables_count"],
            "first_bill_at": first.get(b["customer_id"]),
        }

    def with_item(r: Record, item_id: int) -> Record:
        it = items[item_id]
        return {
            **r,
            "item": it["item_name"],
            "category": cats[it["category_id"]],
            "is_food": it["is_food"],
        }

    lines = [
        with_item({**bills[li["bill_id"]], **li}, li["item_id"]) for li in ds.records("bill_items")
    ]
    kots = [
        with_item({**bills[k["bill_id"]], "kot_is_void": k["is_void"]}, k["item_id"])
        for k in ds.records("kots")
    ]
    aggs = [{**bills[a["bill_id"]], **a} for a in ds.records("aggregator_orders")]
    consumption = [
        {
            **c,
            "__ts": c["consumed_at"],
            "outlet": outlets[c["outlet_id"]]["outlet_name"],
            "city": outlets[c["outlet_id"]]["city"],
        }
        for c in ds.records("inventory_consumption")
    ]
    customers = [{**c, "__ts": c["first_bill_at"]} for c in ds.records("customers")]
    line_total: dict[int, Decimal] = {}
    for li in ds.records("bill_items"):
        if not li["is_void"]:
            line_total[li["bill_id"]] = line_total.get(li["bill_id"], Decimal(0)) + Decimal(
                li["net_amount"]
            )
    lines_alloc = [
        {
            **r,
            "__share": Decimal(r["net_amount"]) / line_total[r["bill_id"]],
        }
        for r in lines
        if not r["is_void"] and line_total.get(r["bill_id"])
    ]
    pay_total: dict[int, Decimal] = {}
    for pm in ds.records("payments"):
        pay_total[pm["bill_id"]] = pay_total.get(pm["bill_id"], Decimal(0)) + Decimal(pm["amount"])
    payments_alloc = [
        {
            **bills[pm["bill_id"]],
            "payment_mode": pm["mode"],
            "__share": Decimal(pm["amount"]) / pay_total[pm["bill_id"]],
        }
        for pm in ds.records("payments")
        if pay_total.get(pm["bill_id"])
    ]
    return {
        "bills": list(bills.values()),
        "lines": lines,
        "kots": kots,
        "aggs": aggs,
        "consumption": consumption,
        "customers": customers,
        "lines_alloc": lines_alloc,
        "payments_alloc": payments_alloc,
    }


# breakdown dimension and edge (window, dimension) per metric
_PLAN: dict[str, tuple[str, tuple[datetime, datetime, str | None]]] = {
    "qty_sold": ("category", (JUL, AUG, "channel")),
    "item_sales": ("category", (JUL, AUG, "channel")),
    "food_item_sales": ("category", (JUL, AUG, "channel")),
    "kot_void_count": ("outlet", (JUL, AUG, "captain")),
    "food_consumption": ("outlet", (datetime(2026, 10, 15), datetime(2026, 10, 15, 12), "city")),
    "food_cost_pct": ("outlet", (JUL, AUG, "city")),
    "new_customers": ("outlet", (datetime(2025, 1, 1), datetime(2025, 4, 1), None)),
}


def golden_tests(ds: Dataset) -> list[dict[str, Any]]:
    src = sources(ds)
    tests: list[dict[str, Any]] = []
    for metric in [*ATOMICS, *FORMULAS]:
        dim, edge = _PLAN.get(metric, ("outlet", (JUL, AUG, "channel")))
        tests += golden_set(
            metric,
            ATOMICS,
            FORMULAS,
            src,
            scalar=(AUG, SEP),
            breakdown=(SEP, OCT, dim),
            edge=edge,
            timezone=TZ,
        )
    tests += _allocated_tests(src)
    return tests


def _allocated_tests(src: dict[str, list[Record]]) -> list[dict[str, Any]]:
    """ACC-M08 rewrite: allocated breakdowns, computed from shares built in Python."""
    from insightflow.packs.refcalc import as_float, compute

    out = []
    for metric, dim in (
        ("net_sales", "category"),
        ("net_sales", "payment_mode"),
        ("gross_sales", "item"),
        ("covers", "payment_mode"),
        ("discount_pct", "category"),
        ("aov", "payment_mode"),
    ):
        rows = compute(metric, ATOMICS, FORMULAS, src, SEP, OCT, (dim,))
        out.append(
            {
                "id": f"{metric}.allocated_by_{dim}",
                "metric": metric,
                "kind": "breakdown",
                "dimensions": [dim],
                "time": {"start": "2026-09-01 00:00:00", "end": "2026-10-01 00:00:00"},
                "timezone": TZ,
                "expected": {
                    "rows": [[g[0], as_float(v)] for g, v in sorted(rows.items(), key=str)]
                },
                "rel_tolerance": 1e-6,
            }
        )
    return out
