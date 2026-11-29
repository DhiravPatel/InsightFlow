"""Part XIV.3 Indian tax and settlement semantics in the domain packs (TX-01..TX-04)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from insightflow.semantic import load_model_text


@pytest.fixture(scope="module")
def rst(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path_factory.mktemp("tx_rst") / "env")
    yield e
    e.close()


def value(env: Any, persona: str, q: str) -> float:
    r = env.client.ask(q, env.principal(persona), now=env.now)
    assert r.status == "answered" and r.kpis, (q, r.status, r.answer)
    return float(r.kpis[0].value)


def metric_of(env: Any, persona: str, q: str) -> list[str]:
    r = env.client.ask(q, env.principal(persona), now=env.now)
    meta = env.client._service.answer_meta(env.principal(persona), r.request_id)
    return list(meta["metric_ids"]) if meta else []


# -- TX-01 GST components and tax treatment ------------------------------------------------


def test_gst_components_are_separate_measures_that_add_up(rst: Any) -> None:
    parts = {m: value(rst, "finance", f"{m} last month") for m in ("cgst", "sgst", "igst")}
    total = value(rst, "finance", "tax collected last month")
    assert parts["cgst"] > 0 and parts["sgst"] > 0
    assert sum(parts.values()) == pytest.approx(total)
    assert metric_of(rst, "finance", "central GST last month") == ["cgst"]
    assert metric_of(rst, "finance", "GST last month") == ["tax_collected"]


def test_sales_metrics_declare_tax_treatment(rst: Any) -> None:
    from insightflow.packs import available, load_pack

    for pid in available():
        model = load_model_text(load_pack(pid).model_text)
        assert not [w for w in model.warnings if "TX-01" in str(w)], pid
    net = rst.client.semantic_model(rst.certifier()).model.metric("net_sales")
    assert net is not None and net.tax_treatment == "excluded"
    bare = """
semantic_model: {id: t, version: 1}
entities: [{id: s, table: s, key: id}]
metrics:
  - {id: net_sales, label: Net sales, owner: o, type: sum, entity: s, expression: s.amount, unit: currency, currency: INR}
"""
    assert any("TX-01" in str(w) for w in load_model_text(bare).warnings)


def test_new_field_does_not_change_existing_definition_hashes(rst: Any) -> None:
    rows = dict(rst.client.store().query("SELECT metric_id, definition_json FROM metric_versions WHERE tenant_id = ?",
                                         (rst.certifier().tenant_id,)))  # fmt: skip
    assert "tax_treatment" not in json.loads(rows["covers"])  # unset: left out, old hash kept
    assert json.loads(rows["net_sales"])["tax_treatment"] == "excluded"


# -- TX-02 aggregator settlement measures and per-persona revenue --------------------------


def test_aggregator_settlement_identity_and_persona_revenue(rst: Any) -> None:
    q = "{} last month"
    gov = value(rst, "finance", q.format("aggregator gross order value"))
    settle = value(rst, "finance", q.format("aggregator settlement"))
    merchant = value(rst, "finance", q.format("merchant discount"))
    packing = value(rst, "finance", q.format("packaging charges"))
    commission = value(rst, "finance", q.format("aggregator commission"))
    platform = value(rst, "finance", q.format("platform discount"))
    assert settle == pytest.approx(gov - merchant + packing - commission)  # the payout identity
    assert platform > 0 and settle < gov
    assert metric_of(rst, "finance", "aggregator revenue last month") == ["aggregator_settlement"]
    assert metric_of(rst, "manager", "aggregator revenue last month") == ["aggregator_gov"]
    r = rst.client.ask("aggregator revenue last month", rst.principal("analyst"), now=rst.now)
    assert r.status == "needs_clarification" and r.clarification.slot == "metric"


# -- TX-03 payment modes with an alias table ----------------------------------------------


def test_payment_mode_aliases(rst: Any) -> None:
    upi = rst.client.ask("net sales by payment mode last month", rst.principal("vp"), now=rst.now)
    modes = {row[0] for row in upi.data.rows}
    assert {"UPI", "card", "cash"} <= modes
    for alias, mode in (("GPay", "UPI"), ("PhonePe", "UPI"), ("RuPay", "card"), ("nakad", "cash")):
        a = rst.client.ask(
            f"net sales paid by {alias} last month", rst.principal("vp"), now=rst.now
        )
        b = rst.client.ask(f"net sales paid by {mode} last month", rst.principal("vp"), now=rst.now)
        assert a.status == b.status == "answered", (alias, a.answer)
        assert float(a.kpis[0].value) == pytest.approx(float(b.kpis[0].value)), alias


# -- TX-04 optional e-invoicing and TDS fields in the finance pack -------------------------


def test_finance_tds_and_einvoice_fields_are_optional(tmp_path: Path) -> None:
    from insightflow.catalog.connectors.base import IntrospectScope
    from insightflow.catalog.connectors.sqlite import SQLiteConnector
    from insightflow.context.runtime import OperationScope
    from insightflow.packs import load_pack
    from insightflow.packs.suggest import suggest

    pack = load_pack("fin")
    ds = pack.generate(seed=42, size="tiny")
    full = ds.write_sqlite(tmp_path / "full.sqlite")
    with_fields = SQLiteConnector("f", full).introspect(IntrospectScope(), OperationScope())
    rep = suggest(pack, with_fields)
    kept = {m.id for m in load_model_text(rep.model_text).model.metrics}
    assert {"tds_deducted", "einvoiced_amount"} <= kept
    # An adopter without TDS / IRN columns: the two metrics are dropped, labelled optional.
    con = sqlite3.connect(full)
    con.execute("ALTER TABLE ar_invoices DROP COLUMN tds_amount")
    con.execute("ALTER TABLE ar_invoices DROP COLUMN is_einvoiced")
    con.commit()
    con.close()
    without = SQLiteConnector("f", full).introspect(IntrospectScope(), OperationScope())
    rep2 = suggest(pack, without)
    kept2 = {m.id for m in load_model_text(rep2.model_text).model.metrics}
    assert not {"tds_deducted", "einvoiced_amount"} & kept2
    assert kept - kept2 == {"tds_deducted", "einvoiced_amount"}  # nothing else is lost
    reasons = rep2.dropped["metrics"] if hasattr(rep2, "dropped") else {}
    assert all(
        reasons[m].startswith("optional field absent") for m in ("tds_deducted", "einvoiced_amount")
    )
