"""Seeded fixture generator for the restaurant pack (XVI.RST "Fixture specification", FX-01/02).

Reference tables: bills, bill_items, items, categories, outlets, kots, customers,
aggregator_orders, payments, staff, inventory_consumption.

Distributions (FX-01): weekday/weekend seasonality, month-end lift, festival spikes from a
configurable calendar, a slow growth trend, cancellations, refunds, test bills, 0.5-3% nulls
on optional columns, 0.2% late-arriving rows (``loaded_at`` days after ``settled_at``) and 0.1%
exact duplicates flagged by the natural key ``bill_no`` (``is_duplicate``).

Injected anomalies with ground truth (FX-02):

* a net-sales drop of 18-30% concentrated in one outlet for one week;
* an AOV spike in one week driven by one item (a high-priced platter added to many bills).

The generator is pure Python with one ``random.Random(seed)``; the same seed and size always
produce byte-identical tables (checked by ``Dataset.fingerprint``).
"""

from __future__ import annotations

import math
import random
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from insightflow.packs.framework import Dataset, Table

START = datetime(2025, 4, 1)  # start of FY 2025-26: covers FYTD, same-quarter-last-year, 12 months
END = datetime(2026, 10, 15, 12)  # the evaluation "now" (Asia/Kolkata wall clock)
SIZES = {"tiny": 1_000, "small": 110_000, "medium": 1_100_000}  # bills; ~9 rows per bill overall

OUTLETS = [
    (1, "Koramangala", "Bengaluru", 18),
    (2, "Indiranagar", "Bengaluru", 22),
    (3, "Bandra", "Mumbai", 16),
    (4, "Powai", "Mumbai", 20),
    (5, "Baner", "Pune", 14),
]
OUTLET_WEIGHT = {1: 1.0, 2: 1.15, 3: 0.95, 4: 1.2, 5: 0.8}
CATEGORIES = [(1, "Starters"), (2, "Mains"), (3, "Breads"), (4, "Beverages"), (5, "Desserts")]
CHANNELS = [("DIN", 0.45), ("TKW", 0.15), ("SWG", 0.22), ("ZMT", 0.18)]
MODES = [("UPI", 0.5), ("card", 0.3), ("cash", 0.2)]
FESTIVALS = {
    date(2025, 10, 20): 1.8,
    date(2025, 10, 21): 1.5,
    date(2025, 12, 25): 1.4,
    date(2025, 12, 31): 1.7,
    date(2026, 3, 4): 1.4,
    date(2026, 8, 15): 1.3,
}
PLATTER = "Party Platter"
DROP_KEY = 3  # Bandra / Whitefield
DROP_WEEK = date(2026, 9, 14)  # a Monday inside September 2026
ANOMALY_SPIKE_WEEK = date(2026, 8, 10)

DDL = """
CREATE TABLE outlets (outlet_id INTEGER PRIMARY KEY, outlet_name VARCHAR NOT NULL,
  city VARCHAR NOT NULL, tables_count INTEGER NOT NULL);
CREATE TABLE categories (category_id INTEGER PRIMARY KEY, category_name VARCHAR NOT NULL);
CREATE TABLE items (item_id INTEGER PRIMARY KEY, item_name VARCHAR NOT NULL,
  category_id INTEGER NOT NULL REFERENCES categories (category_id), price DECIMAL(10,2) NOT NULL,
  is_food BOOLEAN NOT NULL);
CREATE TABLE staff (staff_id INTEGER PRIMARY KEY, staff_name VARCHAR NOT NULL,
  outlet_id INTEGER NOT NULL REFERENCES outlets (outlet_id), role VARCHAR NOT NULL);
CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, customer_name VARCHAR, phone VARCHAR,
  first_bill_at TIMESTAMP);
CREATE TABLE bills (bill_id INTEGER PRIMARY KEY, bill_no VARCHAR NOT NULL,
  outlet_id INTEGER NOT NULL REFERENCES outlets (outlet_id),
  customer_id INTEGER REFERENCES customers (customer_id), captain_id INTEGER REFERENCES staff (staff_id),
  settled_at TIMESTAMP NOT NULL, order_source VARCHAR, daypart VARCHAR NOT NULL, status VARCHAR NOT NULL,
  is_test BOOLEAN NOT NULL, is_duplicate BOOLEAN NOT NULL, sub_total DECIMAL(12,2) NOT NULL,
  discount_amount DECIMAL(12,2) NOT NULL, cgst DECIMAL(12,2) NOT NULL, sgst DECIMAL(12,2) NOT NULL,
  igst DECIMAL(12,2) NOT NULL, pax INTEGER, loaded_at TIMESTAMP NOT NULL);
CREATE TABLE bill_items (bill_item_id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills (bill_id),
  item_id INTEGER NOT NULL REFERENCES items (item_id), quantity INTEGER NOT NULL,
  net_amount DECIMAL(12,2) NOT NULL, is_void BOOLEAN NOT NULL);
CREATE TABLE kots (kot_id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills (bill_id),
  item_id INTEGER NOT NULL REFERENCES items (item_id), quantity INTEGER NOT NULL, is_void BOOLEAN NOT NULL,
  created_at TIMESTAMP NOT NULL);
CREATE TABLE aggregator_orders (agg_order_id INTEGER PRIMARY KEY,
  bill_id INTEGER NOT NULL REFERENCES bills (bill_id), aggregator VARCHAR NOT NULL,
  commission_amount DECIMAL(12,2) NOT NULL, gross_order_value DECIMAL(12,2) NOT NULL,
  aggregator_discount DECIMAL(12,2) NOT NULL, merchant_discount DECIMAL(12,2) NOT NULL,
  packaging_charge DECIMAL(12,2) NOT NULL, settlement_amount DECIMAL(12,2) NOT NULL);
CREATE TABLE payments (payment_id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills (bill_id),
  mode VARCHAR NOT NULL, amount DECIMAL(12,2) NOT NULL);
CREATE TABLE inventory_consumption (consumption_id INTEGER PRIMARY KEY,
  outlet_id INTEGER NOT NULL REFERENCES outlets (outlet_id), consumed_at TIMESTAMP NOT NULL,
  consumption_value DECIMAL(12,2) NOT NULL);
"""

COLUMNS = {
    "outlets": ("outlet_id", "outlet_name", "city", "tables_count"),
    "categories": ("category_id", "category_name"),
    "items": ("item_id", "item_name", "category_id", "price", "is_food"),
    "staff": ("staff_id", "staff_name", "outlet_id", "role"),
    "customers": ("customer_id", "customer_name", "phone", "first_bill_at"),
    "bills": (
        "bill_id",
        "bill_no",
        "outlet_id",
        "customer_id",
        "captain_id",
        "settled_at",
        "order_source",
        "daypart",
        "status",
        "is_test",
        "is_duplicate",
        "sub_total",
        "discount_amount",
        "cgst",
        "sgst",
        "igst",
        "pax",
        "loaded_at",
    ),
    "bill_items": ("bill_item_id", "bill_id", "item_id", "quantity", "net_amount", "is_void"),
    "kots": ("kot_id", "bill_id", "item_id", "quantity", "is_void", "created_at"),
    "aggregator_orders": (
        "agg_order_id",
        "bill_id",
        "aggregator",
        "commission_amount",
        "gross_order_value",
        "aggregator_discount",
        "merchant_discount",
        "packaging_charge",
        "settlement_amount",
    ),
    "payments": ("payment_id", "bill_id", "mode", "amount"),
    "inventory_consumption": ("consumption_id", "outlet_id", "consumed_at", "consumption_value"),
}

_DISHES = {
    1: ["Paneer Tikka", "Chicken 65", "Veg Spring Roll", "Hara Bhara Kebab", "Fish Fingers"],
    2: ["Butter Chicken", "Dal Makhani", "Veg Biryani", "Chicken Biryani", "Paneer Butter Masala"],
    3: ["Butter Naan", "Garlic Naan", "Tandoori Roti", "Laccha Paratha"],
    4: ["Masala Chai", "Cold Coffee", "Fresh Lime Soda", "Mango Lassi", "Filter Coffee"],
    5: ["Gulab Jamun", "Rasmalai", "Brownie Sundae", "Kulfi"],
}
_CAPTAINS = [
    "Ravi",
    "Anita",
    "Suresh",
    "Meena",
    "Arjun",
    "Kavya",
    "Imran",
    "Pooja",
    "Vikram",
    "Neha",
    "Rahul",
    "Divya",
    "Karan",
    "Sneha",
    "Manoj",
    "Ritu",
    "Ajay",
    "Farah",
    "Deepak",
    "Lata",
]
CENT = Decimal("0.01")


def _settlement_columns(
    aggs: list[tuple[Any, ...]], bills: list[tuple[Any, ...]], seed: int
) -> list[tuple[Any, ...]]:
    """TX-02 aggregator settlement measures, from a *separate* random stream so every value
    the main stream produced (and every existing golden expectation) is unchanged.

    gross order value = the bill's item total; merchant discount = the outlet-funded discount
    already on the bill; aggregator discount = platform-funded (not deducted from the payout);
    settlement = gross - merchant discount + packaging - commission."""
    xr = random.Random(seed * 1_000_003 + 17)  # fixture data, not security
    by_bill = {b[0]: b for b in bills}
    out = []
    for agg_id, bill_id, aggregator, commission in aggs:
        bill = by_bill[bill_id]
        gross, merchant = bill[11], bill[12]
        platform = (gross * xr.randint(0, 12) / 100).quantize(CENT)
        packaging = Decimal(xr.choice([0, 0, 10, 20, 30])).quantize(CENT)
        settlement = (gross - merchant + packaging - commission).quantize(CENT)
        out.append(
            (
                agg_id,
                bill_id,
                aggregator,
                commission,
                gross,
                platform,
                merchant,
                packaging,
                settlement,
            )
        )
    return out


def _money(paise: int) -> Decimal:
    return (Decimal(paise) / 100).quantize(CENT)


def _pick(rng: random.Random, weighted: list[tuple[str, float]]) -> str:
    x, acc = rng.random(), 0.0
    for value, w in weighted:
        acc += w
        if x < acc:
            return value
    return weighted[-1][0]


def _poisson(rng: random.Random, lam: float) -> int:
    if lam > 30:  # normal approximation keeps big sizes fast
        return max(0, round(rng.gauss(lam, math.sqrt(lam))))
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def generate(seed: int = 42, size: str = "tiny") -> Dataset:
    if size not in SIZES:
        raise ValueError(f"size must be one of {sorted(SIZES)}")
    rng = random.Random(seed)
    days = (END.date() - START.date()).days + 1
    base = SIZES[size] / days / sum(OUTLET_WEIGHT.values())

    items: list[tuple[Any, ...]] = []
    for cat, names in _DISHES.items():
        for name in names:
            base_price = rng.randint(60, 140) if cat in (3, 4) else rng.randint(150, 480)
            items.append((len(items) + 1, name, cat, Decimal(base_price), cat != 4))
    platter_id = len(items) + 1
    items.append((platter_id, PLATTER, 2, Decimal(2400), True))
    price = {i[0]: int(i[3]) * 100 for i in items}
    is_food = {i[0]: i[4] for i in items}
    regular_items = [i[0] for i in items if i[0] != platter_id]

    staff: list[tuple[Any, ...]] = []
    captains: dict[int, list[int]] = {}
    for oid, *_ in OUTLETS:
        for _k in range(4):
            sid = len(staff) + 1
            staff.append(
                (sid, f"{_CAPTAINS[(sid - 1) % len(_CAPTAINS)]} {oid}{sid:02d}", oid, "captain")
            )
            captains.setdefault(oid, []).append(sid)
        staff.append((len(staff) + 1, f"Cashier {oid}", oid, "cashier"))

    n_customers = max(200, SIZES[size] // 8)
    customer_weights = [1 / (k + 1) ** 0.6 for k in range(n_customers)]  # a few regulars

    bills: list[tuple[Any, ...]] = []
    lines: list[tuple[Any, ...]] = []
    kots: list[tuple[Any, ...]] = []
    aggs: list[tuple[Any, ...]] = []
    pays: list[tuple[Any, ...]] = []
    food_net: dict[tuple[int, date], int] = {}
    late = dupes = 0
    drop_factor = rng.uniform(0.18, 0.30)
    drop_week = {DROP_WEEK + timedelta(days=d) for d in range(7)}
    spike_week = {ANOMALY_SPIKE_WEEK + timedelta(days=d) for d in range(7)}

    for d in range(days):
        day = START.date() + timedelta(days=d)
        wd = day.weekday()
        lam_day = base * {4: 1.15, 5: 1.45, 6: 1.35}.get(wd, 1.0)
        lam_day *= 1.1 if day.day >= 28 else 1.0
        lam_day *= FESTIVALS.get(day, 1.0)
        lam_day *= 1 + 0.15 * d / days  # growth trend
        for oid, *_ in OUTLETS:
            lam = lam_day * OUTLET_WEIGHT[oid]
            if oid == DROP_KEY and day in drop_week:
                lam *= 1 - drop_factor
            for _n in range(_poisson(rng, lam)):
                hour = rng.choices(
                    range(8, 24), weights=[2, 3, 3, 2, 4, 6, 5, 3, 2, 2, 3, 5, 7, 7, 5, 2]
                )[0]
                ts = datetime(
                    day.year, day.month, day.day, hour, rng.randint(0, 59), rng.randint(0, 59)
                )
                if ts >= END:
                    continue
                bill_id = len(bills) + 1
                channel: str | None = _pick(rng, CHANNELS)
                if rng.random() < 0.01:
                    channel = None  # optional column null
                status = "settled"
                r = rng.random()
                if r < 0.04:
                    status = "cancelled"
                elif r < 0.045:
                    status = "refunded"
                is_test = rng.random() < 0.003
                daypart = "breakfast" if hour < 12 else ("lunch" if hour < 17 else "dinner")
                sub = 0
                for _l in range(rng.choice([1, 1, 2, 2, 2, 3, 3, 4])):
                    item = rng.choice(regular_items)
                    qty = rng.choice([1, 1, 1, 2, 2, 3])
                    amount = price[item] * qty
                    void = rng.random() < 0.02
                    line_id = len(lines) + 1
                    lines.append((line_id, bill_id, item, qty, _money(amount), void))
                    kots.append(
                        (
                            len(kots) + 1,
                            bill_id,
                            item,
                            qty,
                            void,
                            ts - timedelta(minutes=rng.randint(5, 40)),
                        )
                    )
                    if not void:
                        sub += amount
                        if is_food[item]:
                            food_net[(oid, day)] = food_net.get((oid, day), 0) + amount
                if day in spike_week and rng.random() < 0.35:
                    amount = price[platter_id]
                    lines.append((len(lines) + 1, bill_id, platter_id, 1, _money(amount), False))
                    kots.append(
                        (len(kots) + 1, bill_id, platter_id, 1, False, ts - timedelta(minutes=30))
                    )
                    sub += amount
                    food_net[(oid, day)] = food_net.get((oid, day), 0) + amount
                disc = 0
                if rng.random() < (0.5 if day in FESTIVALS else 0.3):
                    disc = sub * rng.randint(5, 20) // 100
                tax = (sub - disc) * 25 // 1000
                pax = rng.randint(1, 6) if channel == "DIN" else None
                captain = rng.choice(captains[oid]) if channel == "DIN" else None
                customer = (
                    rng.choices(range(1, n_customers + 1), weights=customer_weights)[0]
                    if rng.random() < 0.65
                    else None
                )
                loaded = ts + timedelta(minutes=rng.randint(1, 30))
                if rng.random() < 0.002:
                    loaded = ts + timedelta(days=rng.randint(2, 5))
                    late += 1
                row = (
                    bill_id,
                    f"B{oid}-{bill_id:07d}",
                    oid,
                    customer,
                    captain,
                    ts,
                    channel,
                    daypart,
                    status,
                    is_test,
                    False,
                    _money(sub),
                    _money(disc),
                    _money(tax),
                    _money(tax),
                    _money(0),
                    pax,
                    loaded,
                )
                bills.append(row)
                if status == "settled" and not is_test:
                    net = sub - disc
                    if channel in ("SWG", "ZMT"):
                        commission = net * rng.randint(18, 25) // 100
                        aggs.append(
                            (
                                len(aggs) + 1,
                                bill_id,
                                {"SWG": "Swiggy", "ZMT": "Zomato"}[channel],
                                _money(commission),
                            )
                        )
                    total = net + 2 * tax
                    if rng.random() < 0.05 and total > 100:
                        part = total // 2
                        pays.append((len(pays) + 1, bill_id, "cash", _money(part)))
                        pays.append(
                            (len(pays) + 1, bill_id, _pick(rng, MODES[:2]), _money(total - part))
                        )
                    else:
                        pays.append((len(pays) + 1, bill_id, _pick(rng, MODES), _money(total)))
                if rng.random() < 0.001:  # exact duplicate, flagged by natural key
                    dupes += 1
                    dup_id = bill_id + 10_000_000
                    bills.append((dup_id, *row[1:10], True, *row[11:]))

    # FX-01 needs at least one of each data-quality case even at the tiny size.
    if dupes == 0:
        src = bills[len(bills) // 2]
        bills.append((src[0] + 10_000_000, *src[1:10], True, *src[11:]))
        dupes = 1
    if late == 0:
        i = len(bills) // 3
        b = bills[i]
        bills[i] = (*b[:17], b[5] + timedelta(days=3))
        late = 1

    first_bill: dict[int, datetime] = {}
    for b in bills:
        if b[3] is not None and b[8] == "settled" and not b[9] and not b[10]:
            first_bill[b[3]] = min(first_bill.get(b[3], b[5]), b[5])
    customers = []
    for cid in range(1, n_customers + 1):
        phone = f"+9198{rng.randint(10_000_000, 99_999_999)}" if rng.random() > 0.03 else None
        customers.append((cid, f"Guest {cid}", phone, first_bill.get(cid)))

    consumption: list[tuple[Any, ...]] = []
    for (oid, day), net in sorted(food_net.items()):
        ratio = rng.uniform(0.29, 0.35)
        ts = datetime(day.year, day.month, day.day, 23, 30)
        if ts < END:
            consumption.append((len(consumption) + 1, oid, ts, _money(int(net * ratio))))

    tables: dict[str, list[tuple[Any, ...]]] = {
        "outlets": [o for o in OUTLETS],
        "categories": list(CATEGORIES),
        "items": items,
        "staff": staff,
        "customers": customers,
        "bills": bills,
        "bill_items": lines,
        "kots": kots,
        "aggregator_orders": _settlement_columns(aggs, bills, seed),
        "payments": pays,
        "inventory_consumption": consumption,
    }
    ground_truth = {
        "net_sales_drop": {
            "outlet": "Bandra",
            "week_start": DROP_WEEK.isoformat(),
            "injected_drop_pct": round(drop_factor * 100, 2),
        },
        "aov_spike": {"item": PLATTER, "week_start": ANOMALY_SPIKE_WEEK.isoformat()},
        "late_arriving_rows": late,
        "duplicates": dupes,
    }
    return Dataset(
        pack="rst",
        seed=seed,
        size=size,
        ddl=DDL,
        tables={name: Table(COLUMNS[name], rows) for name, rows in tables.items()},
        ground_truth=ground_truth,
        now=END,
    )
