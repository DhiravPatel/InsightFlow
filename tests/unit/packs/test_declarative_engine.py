"""Declarative pack engine (ADR-045): SQL-semantics evaluator, seeded generator, ledger."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

import pytest

from insightflow.packs import load_pack
from insightflow.packs.declarative.evaluate import evaluate, parse


@pytest.mark.parametrize(
    ("expr", "rec", "want"),
    [
        ("t.a + t.b", {"t.a": 1, "t.b": None}, None),  # NULL propagates
        ("t.a / t.b", {"t.a": 1, "t.b": 0}, None),  # x / 0 is NULL (NULLIF in SQL)
        ("t.a = 1 AND t.b = 2", {"t.a": 1, "t.b": None}, None),  # unknown
        ("t.a = 2 AND t.b = 2", {"t.a": 1, "t.b": None}, False),  # false wins over unknown
        ("t.a = 1 OR t.b = 2", {"t.a": 1, "t.b": None}, True),
        ("t.a IN (1, 2)", {"t.a": None}, None),
        ("t.a NOT IN (1, 2)", {"t.a": 3}, True),
        ("t.a IS NULL", {"t.a": None}, True),
        ("t.a BETWEEN 1 AND 3", {"t.a": 2}, True),
        ("CASE WHEN t.a > 1 THEN 'x' ELSE 'y' END", {"t.a": 2}, "x"),
        ("COALESCE(t.a, 5)", {"t.a": None}, Decimal(5)),
        ("t.s = 'settled'", {"t.s": "settled"}, True),
        ("t.f = false", {"t.f": False}, True),
        ("0 - t.a", {"t.a": Decimal("2.5")}, Decimal("-2.5")),
    ],
)
def test_sql_semantics(expr: str, rec: dict, want: object) -> None:
    assert evaluate(parse(expr), rec) == want


@pytest.mark.parametrize("pack_id", ["ecm", "sas"])
def test_generator_is_deterministic_with_quality_rows_and_anomalies(pack_id: str) -> None:
    pack = load_pack(pack_id)
    a, b = pack.generate(42, "tiny"), pack.generate(42, "tiny")
    assert a.fingerprint() == b.fingerprint()
    assert pack.generate(7, "tiny").fingerprint() != a.fingerprint()
    assert 5_000 < sum(a.row_counts.values()) < 20_000  # FX-04 tiny
    truth = a.ground_truth
    drops = [v for v in truth.values() if "injected_drop_pct" in v]
    assert drops and all(18 <= v["injected_drop_pct"] <= 30 for v in drops)  # FX-02
    assert any(k.endswith("_quality") and v["duplicates"] >= 1 and v["late_arriving_rows"] >= 1
               for k, v in truth.items())  # fmt: skip


def test_ledger_deltas_net_to_each_balance() -> None:
    """SAS: opening +base, closing -running balance; cancelled subscriptions net to zero."""
    ds = load_pack("sas").generate(42, "tiny")
    subs = {s["subscription_id"]: s for s in ds.records("subscriptions")}
    net: dict[int, Decimal] = defaultdict(Decimal)
    kinds: dict[int, list[str]] = defaultdict(list)
    for c in sorted(ds.records("subscription_changes"), key=lambda c: c["effective_at"]):
        net[c["subscription_id"]] += c["delta"]
        kinds[c["subscription_id"]].append(c["change_type"])
        assert net[c["subscription_id"]] >= 0  # the balance never goes negative
    for sid, k in kinds.items():
        assert k[0] == "new"
        if subs[sid]["ended_at"] is not None:
            assert k[-1] == "cancel" and net[sid] == 0
        else:
            assert "cancel" not in k and net[sid] > 0


def test_cards_lint_requires_the_cards_vocabulary(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from dataclasses import replace

    from insightflow.packs.framework import lint_pack

    pack = load_pack("ecm")
    broken = replace(pack, model_text=pack.model_text.replace("return to origin, RTO", "RTO"))
    codes = [i.message for i in lint_pack(broken) if i.code == "PACK-CARDS"]
    assert any("return to origin" in m for m in codes)


def test_yaml_null_key_and_null_quality_source() -> None:
    """`null: p` parses as a None key; it must still make the column optional. Rows whose
    source time has not happened get no loaded_at instead of crashing."""
    from insightflow.packs.declarative.generator import generate

    spec = {
        "start": "2026-01-01", "end": "2026-03-01", "events": {"tiny": 400},
        "tables": {"t": {"key": "id", "driver": True, "columns": {
            "at": {"event": True}, "x": {"int": [1, 5], None: 0.5},
            "later": {"after": "at", "days": [10, 90]}}}},
        "quality": [{"table": "t", "loaded_at": "loaded_at", "from": "later"}],
    }  # fmt: skip
    rows = generate("x", spec, 1, "tiny").records("t")
    nulls = sum(1 for r in rows if r["x"] is None)
    assert 0.3 < nulls / len(rows) < 0.7
    assert any(r["later"] is None and r["loaded_at"] is None for r in rows)


def test_forecast_of_changes_may_be_negative() -> None:
    from insightflow.agent.forecast import forecast_remaining

    hist, wd = [0, 0, 0, 0, 0, 0, -900] * 8, [i % 7 for i in range(56)]
    f = forecast_remaining(hist, wd, [i % 7 for i in range(14)], nonnegative=False)
    assert f.lo <= f.point <= f.hi and f.point < 0
    g = forecast_remaining(hist, wd, [i % 7 for i in range(14)])
    assert g.lo >= 0 and g.lo <= g.point <= g.hi
