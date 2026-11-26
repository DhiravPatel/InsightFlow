"""Seeded restaurant (RST-shaped) fixture: identical data in SQLite and DuckDB plus the raw
Python rows, so tests can compute reference answers without SQL (independent oracle).

Shape follows spec XVI.RST reference tables (bills, bill_items, items, categories, outlets,
customers, payments). Distributions are deliberately simple; the full pack generator with
seasonality/anomalies is milestone M13.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

START = datetime(2026, 7, 1)  # fixture data covers 2026-07-01 .. 2026-10-28 (120 days)
DAYS = 120
OUTLETS = [(1, "Koramangala", "Bengaluru"), (2, "Indiranagar", "Bengaluru"),
           (3, "Bandra", "Mumbai"), (4, "Powai", "Mumbai"), (5, "Baner", "Pune")]  # fmt: skip
CATEGORIES = [(1, "Starters"), (2, "Mains"), (3, "Beverages"), (4, "Desserts")]
CHANNELS = ["DIN", "TKW", "SWG", "ZMT"]
DAYPARTS = ["breakfast", "lunch", "dinner"]
MODES = ["UPI", "card", "cash"]

DDL = """
CREATE TABLE outlets (outlet_id INTEGER PRIMARY KEY, outlet_name VARCHAR NOT NULL, city VARCHAR NOT NULL);
CREATE TABLE categories (category_id INTEGER PRIMARY KEY, category_name VARCHAR NOT NULL);
CREATE TABLE items (item_id INTEGER PRIMARY KEY, item_name VARCHAR NOT NULL,
  category_id INTEGER NOT NULL REFERENCES categories (category_id), price DECIMAL(10,2) NOT NULL);
CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, customer_name VARCHAR, phone VARCHAR, email VARCHAR);
CREATE TABLE bills (bill_id INTEGER PRIMARY KEY, outlet_id INTEGER NOT NULL REFERENCES outlets (outlet_id),
  customer_id INTEGER REFERENCES customers (customer_id), settled_at TIMESTAMP NOT NULL,
  order_source VARCHAR, daypart VARCHAR NOT NULL, status VARCHAR NOT NULL, is_test BOOLEAN NOT NULL,
  sub_total DECIMAL(12,2) NOT NULL, discount_amount DECIMAL(12,2) NOT NULL, covers INTEGER, remarks VARCHAR);
CREATE TABLE bill_items (bill_item_id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills (bill_id),
  item_id INTEGER NOT NULL REFERENCES items (item_id), qty INTEGER NOT NULL, amount DECIMAL(12,2) NOT NULL);
CREATE TABLE payments (payment_id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills (bill_id),
  mode VARCHAR NOT NULL, amount DECIMAL(12,2) NOT NULL);
"""


@dataclass
class Fixture:
    sqlite_path: Path
    duckdb_path: Path
    tables: dict[str, list[tuple[Any, ...]]] = field(default_factory=dict)

    def bills(self) -> list[dict[str, Any]]:
        cols = ["bill_id", "outlet_id", "customer_id", "settled_at", "order_source", "daypart",
                "status", "is_test", "sub_total", "discount_amount", "covers", "remarks"]  # fmt: skip
        return [dict(zip(cols, r, strict=True)) for r in self.tables["bills"]]


def _money(rng: random.Random, lo: int, hi: int) -> Decimal:
    return Decimal(rng.randint(lo * 100, hi * 100)) / 100


def generate(seed: int = 42, n_bills: int = 3000) -> dict[str, list[tuple[Any, ...]]]:
    rng = random.Random(seed)
    items = []
    for i in range(1, 21):
        cat = CATEGORIES[(i - 1) % len(CATEGORIES)][0]
        items.append((i, f"Item {i:02d}", cat, _money(rng, 80, 450)))
    customers = [(i, f"Guest {i}", f"+9198{rng.randint(10_000_000, 99_999_999)}",
                  f"guest{i}@example.invalid") for i in range(1, 301)]  # fmt: skip
    bills, lines, pays = [], [], []
    line_id = pay_id = 1
    for b in range(1, n_bills + 1):
        day = START + timedelta(days=rng.randrange(DAYS))
        ts = day.replace(
            hour=rng.randint(8, 23), minute=rng.randint(0, 59), second=rng.randint(0, 59)
        )
        outlet = rng.choice(OUTLETS)[0]
        status = "cancelled" if rng.random() < 0.04 else "settled"
        is_test = rng.random() < 0.01
        n_lines = rng.randint(1, 4)
        sub = Decimal("0.00")
        for _ in range(n_lines):
            item = rng.choice(items)
            qty = rng.randint(1, 3)
            amount = (item[3] * qty).quantize(Decimal("0.01"))
            sub += amount
            lines.append((line_id, b, item[0], qty, amount))
            line_id += 1
        discount = (sub * Decimal(rng.choice([0, 0, 0, 5, 10])) / 100).quantize(Decimal("0.01"))
        source = None if rng.random() < 0.01 else rng.choice(CHANNELS)
        cust = None if rng.random() < 0.3 else rng.randint(1, 300)
        covers = None if rng.random() < 0.02 else rng.randint(1, 6)
        bills.append((b, outlet, cust, ts, source, rng.choice(DAYPARTS), status, is_test, sub,
                      discount, covers, "great food" if rng.random() < 0.05 else None))  # fmt: skip
        pays.append((pay_id, b, rng.choice(MODES), sub - discount))
        pay_id += 1
    return {"outlets": OUTLETS, "categories": CATEGORIES, "items": items, "customers": customers,
            "bills": bills, "bill_items": lines, "payments": pays}  # fmt: skip


def _sqlite_value(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, bool):
        return int(v)
    return v


def _rows(rows: Iterable[tuple[Any, ...]], conv: Any) -> list[tuple[Any, ...]]:
    return [tuple(conv(v) for v in r) for r in rows]


def build(directory: Path, seed: int = 42, n_bills: int = 3000) -> Fixture:
    data = generate(seed, n_bills)
    directory.mkdir(parents=True, exist_ok=True)
    sp, dp = directory / "rst.sqlite", directory / "rst.duckdb"
    con = sqlite3.connect(sp)
    con.executescript(DDL.replace("VARCHAR", "TEXT").replace("BOOLEAN", "INTEGER"))
    for name, rows in data.items():
        if rows:
            marks = ",".join("?" * len(rows[0]))
            con.executemany(f"INSERT INTO {name} VALUES ({marks})", _rows(rows, _sqlite_value))
    con.commit()
    con.close()
    dcon = duckdb.connect(str(dp))
    for stmt in [s for s in DDL.split(";") if s.strip()]:
        dcon.execute(stmt)
    for name, rows in data.items():
        if rows:
            marks = ",".join("?" * len(rows[0]))
            dcon.executemany(f"INSERT INTO {name} VALUES ({marks})", [list(r) for r in rows])
    dcon.close()
    return Fixture(sp, dp, data)
