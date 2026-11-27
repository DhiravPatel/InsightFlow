"""Seeded fixture generator for the retail pack (XVI.RTL "Fixture specification", FX-01/02).

Reference tables: transactions, transaction_lines, skus, brands, stores, promotions, returns,
loyalty_members, store_traffic, plus ``stock_counts`` for the shrinkage template (book vs
physical stock is not in the listed reference tables; ADR-026).

Distributions (FX-01): weekday/weekend seasonality, month-end and festival lifts, a growth
trend, promotions with date ranges, markdowns, voided transactions, test rows, 0.5-3% nulls on
optional columns, 0.2% late-arriving rows, 0.1% exact duplicates flagged by ``txn_no``.
Returns reference the original line (``returns.line_id``) and happen 1-20 days later.

Injected anomalies (FX-02): an 18-30% net-sales drop in one store for one week, and an ATV
spike in one week driven by one SKU.
"""

from __future__ import annotations

import bisect
import math
import random
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from insightflow.packs.framework import Dataset, Table

START = datetime(2025, 4, 1)
END = datetime(2026, 10, 15, 12)
SIZES = {"tiny": 900, "small": 100_000, "medium": 1_000_000}  # transactions

STORES = [
    (1, "Andheri", "West", 2400, date(2023, 6, 1)),
    (2, "Thane", "West", 1800, date(2024, 2, 1)),
    (3, "Whitefield", "South", 3000, date(2022, 11, 1)),
    (4, "Jayanagar", "South", 2000, date(2024, 8, 1)),
    (5, "Saket", "North", 2600, date(2023, 1, 1)),
    # Opened inside the fixture window: no activity before opened_on, and not like-for-like
    # comparable until 13 months later (XVI.RTL like_for_like_growth).
    (6, "Noida", "North", 1500, date(2025, 12, 1)),
]
OPENED = {s[0]: s[4] for s in STORES}
STORE_WEIGHT = {1: 1.2, 2: 0.9, 3: 1.25, 4: 1.0, 5: 1.1, 6: 0.7}
BRANDS = [
    (1, "Everyday"),
    (2, "PureLeaf"),
    (3, "HomeCraft"),
    (4, "Urban Thread"),
    (5, "VoltOne"),
    (6, "FreshFarm"),
    (7, "GlowCare"),
    (8, "KidZone"),
]
DEPARTMENTS = ["Grocery", "Personal Care", "Home", "Apparel", "Electronics"]
PROMOS = [
    (1, "Monsoon Sale", date(2025, 7, 1), date(2025, 7, 31), 15),
    (2, "Diwali Dhamaka", date(2025, 10, 10), date(2025, 10, 25), 20),
    (3, "Year End Clearance", date(2025, 12, 20), date(2026, 1, 5), 25),
    (4, "Holi Offer", date(2026, 2, 25), date(2026, 3, 6), 10),
    (5, "Summer Savers", date(2026, 5, 1), date(2026, 5, 31), 12),
    (6, "Independence Day Deals", date(2026, 8, 10), date(2026, 8, 17), 18),
]
FESTIVALS = {
    date(2025, 10, 20): 1.9,
    date(2025, 10, 21): 1.4,
    date(2025, 12, 31): 1.3,
    date(2026, 3, 4): 1.3,
    date(2026, 8, 15): 1.5,
}
SPIKE_SKU = "VoltOne 55in 4K TV"
DROP_KEY = 3  # Bandra / Whitefield
DROP_WEEK = date(2026, 9, 14)  # a Monday inside September 2026
ANOMALY_SPIKE_WEEK = date(2026, 8, 3)

DDL = """
CREATE TABLE stores (store_id INTEGER PRIMARY KEY, store_name VARCHAR NOT NULL, region VARCHAR NOT NULL,
  area_sqft INTEGER NOT NULL, opened_on DATE NOT NULL);
CREATE TABLE brands (brand_id INTEGER PRIMARY KEY, brand_name VARCHAR NOT NULL);
CREATE TABLE skus (sku_id INTEGER PRIMARY KEY, sku_name VARCHAR NOT NULL,
  brand_id INTEGER NOT NULL REFERENCES brands (brand_id), department VARCHAR,
  list_price DECIMAL(10,2) NOT NULL, unit_cost DECIMAL(10,2) NOT NULL);
CREATE TABLE promotions (promo_id INTEGER PRIMARY KEY, promo_name VARCHAR NOT NULL, starts_on DATE NOT NULL,
  ends_on DATE NOT NULL, discount_pct INTEGER NOT NULL);
CREATE TABLE loyalty_members (member_id INTEGER PRIMARY KEY, member_name VARCHAR, enrolled_at TIMESTAMP NOT NULL,
  home_store_id INTEGER NOT NULL REFERENCES stores (store_id));
CREATE TABLE transactions (txn_id INTEGER PRIMARY KEY, txn_no VARCHAR NOT NULL,
  store_id INTEGER NOT NULL REFERENCES stores (store_id), txn_at TIMESTAMP NOT NULL, txn_type VARCHAR NOT NULL,
  cashier_name VARCHAR, member_id INTEGER REFERENCES loyalty_members (member_id), is_test BOOLEAN NOT NULL,
  is_duplicate BOOLEAN NOT NULL, loaded_at TIMESTAMP NOT NULL);
CREATE TABLE transaction_lines (line_id INTEGER PRIMARY KEY, txn_id INTEGER NOT NULL REFERENCES transactions (txn_id),
  sku_id INTEGER NOT NULL REFERENCES skus (sku_id), qty INTEGER NOT NULL, list_price DECIMAL(10,2) NOT NULL,
  sold_price DECIMAL(10,2) NOT NULL, net_amount DECIMAL(12,2) NOT NULL, cost_amount DECIMAL(12,2) NOT NULL,
  promo_id INTEGER REFERENCES promotions (promo_id), is_markdown BOOLEAN NOT NULL);
CREATE TABLE returns (return_id INTEGER PRIMARY KEY, line_id INTEGER NOT NULL REFERENCES transaction_lines (line_id),
  store_id INTEGER NOT NULL REFERENCES stores (store_id), sku_id INTEGER NOT NULL REFERENCES skus (sku_id),
  returned_at TIMESTAMP NOT NULL, qty INTEGER NOT NULL, amount DECIMAL(12,2) NOT NULL);
CREATE TABLE store_traffic (traffic_id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL REFERENCES stores (store_id),
  traffic_date TIMESTAMP NOT NULL, entries INTEGER NOT NULL);
CREATE TABLE stock_counts (count_id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL REFERENCES stores (store_id),
  sku_id INTEGER NOT NULL REFERENCES skus (sku_id), counted_at TIMESTAMP NOT NULL, book_qty INTEGER NOT NULL,
  physical_qty INTEGER NOT NULL, unit_cost DECIMAL(10,2) NOT NULL);
"""

COLUMNS = {
    "stores": ("store_id", "store_name", "region", "area_sqft", "opened_on"),
    "brands": ("brand_id", "brand_name"),
    "skus": ("sku_id", "sku_name", "brand_id", "department", "list_price", "unit_cost"),
    "promotions": ("promo_id", "promo_name", "starts_on", "ends_on", "discount_pct"),
    "loyalty_members": ("member_id", "member_name", "enrolled_at", "home_store_id"),
    "transactions": (
        "txn_id",
        "txn_no",
        "store_id",
        "txn_at",
        "txn_type",
        "cashier_name",
        "member_id",
        "is_test",
        "is_duplicate",
        "loaded_at",
    ),
    "transaction_lines": (
        "line_id",
        "txn_id",
        "sku_id",
        "qty",
        "list_price",
        "sold_price",
        "net_amount",
        "cost_amount",
        "promo_id",
        "is_markdown",
    ),
    "returns": ("return_id", "line_id", "store_id", "sku_id", "returned_at", "qty", "amount"),
    "store_traffic": ("traffic_id", "store_id", "traffic_date", "entries"),
    "stock_counts": (
        "count_id",
        "store_id",
        "sku_id",
        "counted_at",
        "book_qty",
        "physical_qty",
        "unit_cost",
    ),
}
_PRODUCTS = {
    "Grocery": [
        "Basmati Rice 5kg",
        "Toor Dal 1kg",
        "Sunflower Oil 1L",
        "Atta 10kg",
        "Green Tea 100",
    ],
    "Personal Care": ["Herbal Shampoo", "Neem Face Wash", "Aloe Body Lotion", "Mint Toothpaste"],
    "Home": ["Steel Tiffin Set", "Cotton Bedsheet", "Non-stick Tawa", "LED Bulb 9W"],
    "Apparel": ["Kurta Classic", "Denim Jeans", "Cotton Tee", "Kids Frock"],
    "Electronics": ["Bluetooth Earbuds", "Power Bank 10k", "Smart Band", "Mixer Grinder"],
}
_CASHIERS = [
    "Asha",
    "Babu",
    "Chetan",
    "Dimple",
    "Esha",
    "Faisal",
    "Gita",
    "Hari",
    "Isha",
    "Jatin",
    "Komal",
    "Lalit",
    "Mohan",
    "Nisha",
    "Om",
    "Priya",
    "Qasim",
    "Rekha",
]
CENT = Decimal("0.01")


def _money(paise: int) -> Decimal:
    return (Decimal(paise) / 100).quantize(CENT)


def _poisson(rng: random.Random, lam: float) -> int:
    if lam > 30:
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
    base = SIZES[size] / days / sum(STORE_WEIGHT.values())

    skus: list[tuple[Any, ...]] = []
    for dept, names in _PRODUCTS.items():
        for name in names:
            base_price = rng.randint(80, 900) if dept != "Electronics" else rng.randint(900, 4500)
            brand = rng.randint(1, len(BRANDS))
            department = dept if rng.random() > 0.02 else None  # optional column null
            skus.append(
                (
                    len(skus) + 1,
                    name,
                    brand,
                    department,
                    Decimal(base_price),
                    Decimal(base_price * rng.randint(55, 75) // 100),
                )
            )
    spike_id = len(skus) + 1
    skus.append((spike_id, SPIKE_SKU, 5, "Electronics", Decimal(42000), Decimal(33000)))
    price = {s[0]: int(s[4]) * 100 for s in skus}
    cost = {s[0]: int(s[5]) * 100 for s in skus}
    regular = [s[0] for s in skus if s[0] != spike_id]

    cashiers = {
        sid: [f"{_CASHIERS[(sid * 3 + k) % len(_CASHIERS)]} {sid}{k}" for k in range(3)]
        for sid, *_ in STORES
    }
    n_members = max(150, SIZES[size] // 4)
    members = []
    for mid in range(1, n_members + 1):
        joined = START + timedelta(days=rng.randrange(days - 1), hours=rng.randint(9, 20))
        members.append((mid, f"Member {mid}", joined, rng.randint(1, len(STORES))))
    members.sort(key=lambda m: m[2])
    members = [(i + 1, f"Member {i + 1}", m[2], m[3]) for i, m in enumerate(members)]
    enrolled: list[datetime] = [m[2] for m in members]

    txns: list[tuple[Any, ...]] = []
    lines: list[tuple[Any, ...]] = []
    returns: list[tuple[Any, ...]] = []
    traffic: list[tuple[Any, ...]] = []
    late = dupes = 0
    drop = rng.uniform(0.18, 0.30)
    drop_days = {DROP_WEEK + timedelta(days=d) for d in range(7)}
    spike_days = {ANOMALY_SPIKE_WEEK + timedelta(days=d) for d in range(7)}

    for d in range(days):
        day = START.date() + timedelta(days=d)
        lam_day = base * {5: 1.5, 6: 1.4}.get(day.weekday(), 1.0)
        lam_day *= 1.12 if day.day >= 28 else 1.0
        lam_day *= FESTIVALS.get(day, 1.0) * (1 + 0.12 * d / days)
        active = [p for p in PROMOS if p[2] <= day <= p[3]]
        for sid, *_ in STORES:
            lam = lam_day * STORE_WEIGHT[sid]
            if sid == DROP_KEY and day in drop_days:
                lam *= 1 - drop
            n_txn = _poisson(rng, lam)
            if datetime(day.year, day.month, day.day) < END:
                conv = rng.uniform(0.18, 0.32)
                traffic.append(
                    (
                        len(traffic) + 1,
                        sid,
                        datetime(day.year, day.month, day.day),
                        max(n_txn, round(n_txn / conv) + rng.randint(0, 6)),
                    )
                )
            for _n in range(n_txn):
                ts = datetime(
                    day.year,
                    day.month,
                    day.day,
                    rng.randint(9, 21),
                    rng.randint(0, 59),
                    rng.randint(0, 59),
                )
                if ts >= END:
                    continue
                tid = len(txns) + 1
                ttype = "void" if rng.random() < 0.03 else "sale"
                cashier = rng.choice(cashiers[sid]) if rng.random() > 0.01 else None
                member = None
                idx = bisect.bisect_right(enrolled, ts)  # members enrolled before this sale
                if idx and rng.random() < 0.4:
                    member = members[rng.randrange(max(0, idx - 200), idx)][0]
                is_test = rng.random() < 0.003
                loaded = ts + timedelta(minutes=rng.randint(1, 20))
                if rng.random() < 0.002:
                    loaded = ts + timedelta(days=rng.randint(2, 5))
                    late += 1
                row = (
                    tid,
                    f"T{sid}-{tid:07d}",
                    sid,
                    ts,
                    ttype,
                    cashier,
                    member,
                    is_test,
                    False,
                    loaded,
                )
                txns.append(row)
                n_lines = rng.choice([1, 1, 2, 2, 3, 3, 4, 5])
                chosen = [rng.choice(regular) for _ in range(n_lines)]
                if day in spike_days and rng.random() < 0.3:
                    chosen.append(spike_id)
                for sku in chosen:
                    qty = 1 if sku == spike_id else rng.choice([1, 1, 1, 2, 2, 3])
                    lp = price[sku]
                    promo = None
                    sold = lp
                    markdown = False
                    if active and rng.random() < 0.35:
                        p = rng.choice(active)
                        promo, sold = p[0], lp * (100 - p[4]) // 100
                    elif rng.random() < 0.08:
                        markdown, sold = True, lp * 70 // 100
                    lid = len(lines) + 1
                    net, cst = sold * qty, cost[sku] * qty
                    lines.append(
                        (
                            lid,
                            tid,
                            sku,
                            qty,
                            _money(lp),
                            _money(sold),
                            _money(net),
                            _money(cst),
                            promo,
                            markdown,
                        )
                    )
                    if ttype == "sale" and not is_test and rng.random() < 0.03:
                        when = ts + timedelta(days=rng.randint(1, 20), hours=rng.randint(0, 5))
                        if when < END:
                            returns.append(
                                (len(returns) + 1, lid, sid, sku, when, qty, _money(net))
                            )
                if rng.random() < 0.001:
                    dupes += 1
                    txns.append((tid + 10_000_000, *row[1:8], True, row[9]))
    if dupes == 0:  # FX-01 needs a duplicate even at the tiny size
        src = txns[len(txns) // 2]
        txns.append((src[0] + 10_000_000, *src[1:8], True, src[9]))
        dupes = 1
    if late == 0:
        i = len(txns) // 3
        t = txns[i]
        txns[i] = (*t[:9], t[3] + timedelta(days=3))
        late = 1

    counts: list[tuple[Any, ...]] = []
    month = date(START.year, START.month, 1)
    tracked = [s[0] for s in skus[:: max(1, len(skus) // 8)]]
    while datetime(month.year, month.month, 1) < END:
        nxt = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
        at = datetime(nxt.year, nxt.month, nxt.day) - timedelta(hours=2)
        if at < END:
            for sid, *_ in STORES:
                for sku in tracked:
                    book = rng.randint(20, 120)
                    counts.append(
                        (
                            len(counts) + 1,
                            sid,
                            sku,
                            at,
                            book,
                            book - rng.choice([0, 0, 0, 1, 2, 3]),
                            _money(cost[sku]),
                        )
                    )
        month = nxt

    # Stores have no activity before they opened. Applied after generation so the random
    # stream, and therefore every other store's rows, stays exactly as before.
    def is_open(sid: int, ts: datetime) -> bool:
        return ts.date() >= OPENED[sid]

    txns = [t for t in txns if is_open(t[2], t[3])]
    kept = {t[0] for t in txns}
    lines = [li for li in lines if li[1] in kept]
    kept_lines = {li[0] for li in lines}
    returns = [r for r in returns if r[1] in kept_lines]
    traffic = [t for t in traffic if is_open(t[1], t[2])]
    counts = [c for c in counts if is_open(c[1], c[3])]
    members = [
        (m[0], m[1], m[2], 5 if m[3] == 6 and m[2].date() < OPENED[6] else m[3]) for m in members
    ]  # enrolled before Noida opened: home store Saket (same region)
    dupes = sum(1 for t in txns if t[8])
    late = sum(1 for t in txns if t[9] - t[3] > timedelta(days=1))

    tables: dict[str, list[tuple[Any, ...]]] = {
        "stores": list(STORES),
        "brands": list(BRANDS),
        "skus": skus,
        "promotions": list(PROMOS),
        "loyalty_members": members,
        "transactions": txns,
        "transaction_lines": lines,
        "returns": returns,
        "store_traffic": traffic,
        "stock_counts": counts,
    }
    ground_truth = {
        "net_sales_drop": {
            "store": "Whitefield",
            "week_start": DROP_WEEK.isoformat(),
            "injected_drop_pct": round(drop * 100, 2),
        },
        "atv_spike": {"sku": SPIKE_SKU, "week_start": ANOMALY_SPIKE_WEEK.isoformat()},
        "late_arriving_rows": late,
        "duplicates": dupes,
    }
    return Dataset(
        pack="rtl",
        seed=seed,
        size=size,
        ddl=DDL,
        tables={n: Table(COLUMNS[n], r) for n, r in tables.items()},
        ground_truth=ground_truth,
        now=END,
    )
