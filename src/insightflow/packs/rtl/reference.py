"""Pure-Python reference for the retail pack metrics (golden metric tests, IF-SYS-113-V02)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from insightflow.packs.framework import Dataset
from insightflow.packs.refcalc import Atomic, Formula, Record, golden_set, ratio

TZ = "Asia/Kolkata"


def _sale(r: Record) -> bool:
    return r["txn_type"] == "sale" and not r["is_test"] and not r["is_duplicate"]


def _sub(a: Any, b: Any) -> Any:
    return a - b


def _months_before(d: date, months: int) -> date:
    import calendar

    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def _comparable(r: Record, start: datetime) -> bool:
    """Like-for-like: the store opened at least 13 months before the period starts."""
    return bool(r["opened_on"] <= _months_before(start.date(), 13))


def _growth(cur: Any, ly: Any) -> float:
    if float(ly) == 0:
        raise ZeroDivisionError
    return (float(cur) / float(ly) - 1) * 100


ATOMICS = {
    "gross_sales": Atomic("lines", "sum", _sale, lambda r: r["net_amount"]),
    "return_amount": Atomic("returns", "sum", lambda r: True, lambda r: r["amount"]),
    "transactions": Atomic("txns", "count_distinct", _sale, lambda r: r["txn_id"]),
    "units_sold": Atomic("lines", "sum", _sale, lambda r: r["qty"]),
    "gross_margin": Atomic("lines", "sum", _sale, lambda r: r["net_amount"] - r["cost_amount"]),
    "footfall": Atomic("traffic", "sum", lambda r: True, lambda r: r["entries"]),
    "promo_sales": Atomic(
        "lines", "sum", lambda r: _sale(r) and r["promo_id"] is not None, lambda r: r["net_amount"]
    ),
    "markdown_amount": Atomic(
        "lines",
        "sum",
        lambda r: _sale(r) and r["is_markdown"],
        lambda r: (r["list_price"] - r["sold_price"]) * r["qty"],
    ),
    "member_sales": Atomic(
        "lines", "sum", lambda r: _sale(r) and r["member_id"] is not None, lambda r: r["net_amount"]
    ),
    "new_members": Atomic("members", "count_distinct", lambda r: True, lambda r: r["member_id"]),
    # Selling area of the stores that sold in the period (one value per store).
    "store_area": Atomic(
        "lines", "entity_sum", _sale, value=lambda r: r["area_sqft"], entity=lambda r: r["store_id"]
    ),
    "lfl_gross_sales": Atomic("lines", "sum", _sale, lambda r: r["net_amount"], cohort=_comparable),
    "lfl_returns": Atomic(
        "returns", "sum", lambda r: True, lambda r: r["amount"], cohort=_comparable
    ),
    "lfl_gross_sales_ly": Atomic(
        "lines", "sum", _sale, lambda r: r["net_amount"], shift_days=364, cohort=_comparable
    ),
    "lfl_returns_ly": Atomic(
        "returns",
        "sum",
        lambda r: True,
        lambda r: r["amount"],
        shift_days=364,
        cohort=_comparable,
    ),
    "shrinkage_value": Atomic(
        "counts",
        "sum",
        lambda r: True,
        lambda r: (r["book_qty"] - r["physical_qty"]) * r["unit_cost"],
    ),
}
FORMULAS = {
    "net_sales": Formula(("gross_sales", "return_amount"), _sub, coalesce=True),
    "atv": Formula(("net_sales", "transactions"), ratio()),
    "upt": Formula(("units_sold", "transactions"), ratio()),
    "gross_margin_pct": Formula(("gross_margin", "net_sales"), ratio(100), coalesce=True),
    "return_rate": Formula(("return_amount", "gross_sales"), ratio(100), coalesce=True),
    "conversion_rate": Formula(("transactions", "footfall"), ratio(100), coalesce=True),
    "promo_sales_share": Formula(("promo_sales", "net_sales"), ratio(100), coalesce=True),
    "loyalty_sales_share": Formula(("member_sales", "net_sales"), ratio(100), coalesce=True),
    "sales_per_sqft": Formula(("net_sales", "store_area"), ratio()),
    "lfl_net_sales": Formula(("lfl_gross_sales", "lfl_returns"), _sub, coalesce=True),
    "lfl_net_sales_ly": Formula(("lfl_gross_sales_ly", "lfl_returns_ly"), _sub, coalesce=True),
    # (current / last year - 1) * 100; ``coalesce`` marks the x100 scale for the eval scorer.
    "like_for_like_growth": Formula(("lfl_net_sales", "lfl_net_sales_ly"), _growth, coalesce=True),
}

AUG, SEP, JUL, OCT = (datetime(2026, m, 1) for m in (8, 9, 7, 10))
BEFORE = (datetime(2025, 1, 1), datetime(2025, 4, 1))  # before the fixture starts


def sources(ds: Dataset) -> dict[str, list[Record]]:
    stores = {s["store_id"]: s for s in ds.records("stores")}
    brands = {b["brand_id"]: b["brand_name"] for b in ds.records("brands")}
    skus = {s["sku_id"]: s for s in ds.records("skus")}
    promos = {p["promo_id"]: p["promo_name"] for p in ds.records("promotions")}

    def store_dims(sid: int) -> Record:
        s = stores[sid]
        return {
            "store": s["store_name"],
            "region": s["region"],
            "area_sqft": s["area_sqft"],
            "opened_on": s["opened_on"],
        }

    def sku_dims(kid: int) -> Record:
        k = skus[kid]
        return {"sku": k["sku_name"], "brand": brands[k["brand_id"]], "department": k["department"]}

    txns = {
        t["txn_id"]: {
            **t,
            "__ts": t["txn_at"],
            "cashier": t["cashier_name"],
            **store_dims(t["store_id"]),
        }
        for t in ds.records("transactions")
    }
    lines = {}
    for li in ds.records("transaction_lines"):
        t = txns[li["txn_id"]]
        lines[li["line_id"]] = {
            **t,
            **li,
            **sku_dims(li["sku_id"]),
            "promotion": promos.get(li["promo_id"]) if li["promo_id"] else None,
        }
    returns = []
    for r in ds.records("returns"):
        line = lines[r["line_id"]]
        returns.append({**line, **r, "__ts": r["returned_at"]})
    traffic = [
        {**t, "__ts": t["traffic_date"], **store_dims(t["store_id"])}
        for t in ds.records("store_traffic")
    ]
    counts = [
        {**c, "__ts": c["counted_at"], **store_dims(c["store_id"]), **sku_dims(c["sku_id"])}
        for c in ds.records("stock_counts")
    ]
    members = [
        {
            **m,
            "__ts": m["enrolled_at"],
            "store_id": m["home_store_id"],
            **store_dims(m["home_store_id"]),
        }
        for m in ds.records("loyalty_members")
    ]
    return {
        "txns": list(txns.values()),
        "lines": list(lines.values()),
        "returns": returns,
        "traffic": traffic,
        "counts": counts,
        "members": members,
    }


# breakdown dimension and edge (window, dimension) per metric; default: store / promotion nulls
_PLAN: dict[str, tuple[str, tuple[datetime, datetime, str | None]]] = {
    "transactions": ("store", (JUL, AUG, "cashier")),
    "return_amount": ("store", (JUL, AUG, "promotion")),
    "footfall": ("store", (*BEFORE, "store")),
    "conversion_rate": ("store", (*BEFORE, "store")),
    "new_members": ("store", (*BEFORE, None)),
    "like_for_like_growth": ("region", (*BEFORE, None)),
    "shrinkage_value": ("store", (JUL, AUG, "department")),
    "atv": ("store", (JUL, AUG, "cashier")),
    "upt": ("store", (JUL, AUG, "cashier")),
}


def golden_tests(ds: Dataset) -> list[dict[str, Any]]:
    from insightflow.packs.refcalc import compute

    src = sources(ds)
    tests: list[dict[str, Any]] = []
    for metric in [*ATOMICS, *FORMULAS]:
        dim, edge = _PLAN.get(metric, ("store", (JUL, AUG, "promotion")))
        if dim == "__month":  # loyalty members have no dimension path; break down by month
            v = compute(metric, ATOMICS, FORMULAS, src, AUG, SEP, ())[()]
            tests.append(
                {
                    "id": f"{metric}.scalar",
                    "metric": metric,
                    "kind": "scalar",
                    "time": {"start": "2026-08-01 00:00:00", "end": "2026-09-01 00:00:00"},
                    "timezone": TZ,
                    "expected": {"value": v},
                }
            )
            rows = []
            for m in (7, 8, 9):
                a, b = datetime(2026, m, 1), datetime(2026, m + 1, 1)
                n = compute(metric, ATOMICS, FORMULAS, src, a, b, ())[()]
                if n:
                    rows.append([a.date().isoformat(), n])
            tests.append(
                {
                    "id": f"{metric}.by_month",
                    "metric": metric,
                    "kind": "breakdown",
                    "time": {
                        "start": "2026-07-01 00:00:00",
                        "end": "2026-10-01 00:00:00",
                        "grain": "month",
                    },
                    "timezone": TZ,
                    "expected": {"rows": rows},
                }
            )
            e = compute(metric, ATOMICS, FORMULAS, src, *BEFORE, ())[()]
            tests.append(
                {
                    "id": f"{metric}.edge",
                    "metric": metric,
                    "kind": "edge",
                    "time": {"start": "2025-01-01 00:00:00", "end": "2025-04-01 00:00:00"},
                    "timezone": TZ,
                    "expected": {"value": e},
                }
            )
            continue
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
    return tests
