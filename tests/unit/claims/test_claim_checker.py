"""Claim checker (IF-SYS-110-V01..V03, ACC-M15, ACC-T11)."""

from __future__ import annotations

import random
import re
from decimal import Decimal
from typing import Any

import pytest

from insightflow.claims.checker import FALLBACK, check, extract
from insightflow.evidence.bundle import EvidenceBundle


def bundle(
    *values: Any, entities: tuple[str, ...] = (), dates: tuple[str, ...] = ()
) -> EvidenceBundle:
    b = EvidenceBundle()
    for i, v in enumerate(values):
        b.add("n1", f"c{i}", v, None, "cell")
    b.entities |= set(entities)
    b.dates |= set(dates)
    return b


@pytest.mark.parametrize(
    ("text", "value"),
    [("₹1,72,570.57", "172570.57"), ("1,234,567.89", "1234567.89"), ("-5.7%", "-5.7"),
     ("+12.5 pts", "12.5"), ("2.5 lakh", "250000"), ("1.2 crore", "12000000"), ("50k", "50000"),
     ("$3,000", "3000"), ("\u22124.2%", "-4.2"), ("186", "186")],
)  # fmt: skip
def test_extraction_formats(text: str, value: str) -> None:
    claims = [c for c in extract(f"Value: {text} today.") if c.kind == "number"]
    assert len(claims) == 1 and claims[0].value == Decimal(value)


def test_dates_and_entities_are_claims() -> None:
    claims = extract("Powai led on 2026-09-28; Bandra was second.", ["Powai", "Bandra", "card"])
    kinds = sorted((c.kind, str(c.value)) for c in claims)
    assert kinds == [("date", "2026-09-28"), ("entity", "Bandra"), ("entity", "Powai")]


def test_member_names_with_digits_are_entities_not_figures() -> None:
    """'Chicken 65' is an item: its 65 is not a figure (the table row used to be removed)."""
    b = bundle(Decimal("2041.02"), entities=("Chicken 65", "Komal 31"))
    r = check("| Chicken 65 | ₹2,041.02 |", b)
    assert r.removed_sentences == [] and [c.kind for c in r.claims] == ["number", "entity"]
    assert check("Chicken 65 sold ₹2,099.", b).removed_sentences  # its figure is still checked
    r = check("Chicken 66 sold ₹2,041.02.", b, known_entities=["Chicken 65"])
    assert r.removed_sentences  # an unknown name's digits are still a number claim


def test_display_rounding_tolerance() -> None:
    b = bundle(Decimal("171879.83000000002"), Decimal("1153.5559060402686"))
    assert check("Total ₹1,71,879.83 and average ₹1,153.56.", b).unverified == []
    assert check("Average ₹1,153.6.", b).unverified == []
    assert check("Average ₹1,154.", b).unverified == []  # 0 decimals: ±0.5
    assert len(check("Average ₹1,155.", b).unverified) == 1
    assert check("About ₹1.72 lakh.", b).unverified == []  # 2 decimals in lakh = ±500


def test_unmatched_sentences_are_removed_and_fallback_used() -> None:
    b = bundle(100, entities=("Powai",))
    r = check("Orders: 100. Powai had 999 orders.", b)
    assert r.text == "Orders: 100." and r.removed_sentences == ["Powai had 999 orders."]
    r = check("Bandra had 100 orders.", b, known_entities=["Bandra", "Powai"])
    assert r.text == FALLBACK and r.unverified[0].kind == "entity"  # entity not in evidence
    assert check("2026-01-01 was busy.", bundle(1, dates=("2026-02-01",))).text == FALLBACK
    assert check("No numbers here.", bundle()).coverage == 1.0


def test_shipped_text_is_fully_verified(app: Any) -> None:
    """ACC-T11 on real answers: every claim in shipped text maps to evidence."""
    questions = ["net sales last month", "top 3 outlets by net sales last month", "orders by city last month",
                 "weekly orders trend last quarter", "net sales this month vs last month",
                 "aov by outlet last month", "orders by city and daypart last month"]  # fmt: skip
    total = 0
    for q in questions:
        r = app.ask(q)
        ev = app.client.evidence(r.request_id)
        for key in ("claims_short", "claims_full"):
            rep = ev[key]
            total += len(rep.claims)
            assert rep.coverage == 1.0 and rep.unverified == [], (
                q,
                [c.raw for c in rep.unverified],
            )
    assert total > 50


@pytest.mark.security
def test_mutation_wrong_numbers_never_ship(app: Any) -> None:
    """IF-SYS-110-V03 mutation test: corrupt each number by ~1% and the sentence is removed."""
    rng = random.Random(3)
    caught = tried = 0
    for q in ("net sales last month", "top 3 outlets by net sales last month", "net sales this month vs last month",
              "weekly orders trend last quarter", "orders by city last month"):  # fmt: skip
        r = app.ask(q)
        ev = app.client.evidence(r.request_id)
        for m in re.finditer(r"\d[\d,]*\.?\d*", r.answer):
            raw = m.group(0).rstrip(".,")
            value = Decimal(raw.replace(",", ""))
            if value < 20:
                continue  # tiny integers can collide with other legitimate cells
            bumped = value * Decimal("1.01") + Decimal(rng.randint(1, 9))
            text = r.answer[: m.start()] + f"{bumped:.2f}" + r.answer[m.start() + len(raw) :]
            tried += 1
            rep = check(text, ev["evidence"])
            caught += int(rep.removed_sentences != [])
    assert tried > 15 and caught == tried
