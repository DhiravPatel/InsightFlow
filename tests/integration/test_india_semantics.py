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


def test_gst_total_counts_a_null_component_as_zero(tmp_path: Path) -> None:
    """Real schemas leave IGST NULL on intra-state bills and fill it on inter-state ones; the
    total must still equal the separately measured components (TX-01, tax_collected v2)."""
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("rst"), tmp_path / "env")
    try:
        con = sqlite3.connect(env.sqlite_path)
        cols = {r[1]: r for r in con.execute("PRAGMA table_info(bills)")}
        assert cols["igst"][3] == 1  # NOT NULL in the fixture: rebuild the column nullable
        con.execute("ALTER TABLE bills RENAME COLUMN igst TO igst_old")
        con.execute("ALTER TABLE bills ADD COLUMN igst DECIMAL(12,2)")
        con.execute("UPDATE bills SET igst = CASE WHEN bill_id % 5 = 0 THEN ROUND(cgst + sgst, 2) "
                    "WHEN bill_id % 5 = 1 THEN 0 ELSE NULL END")  # fmt: skip
        con.commit()
        nulls, inter = con.execute("SELECT sum(igst IS NULL), sum(igst > 0) FROM bills").fetchone()
        con.close()
        assert nulls > 0 and inter > 0
        env.client.reload()
        parts = {m: value(env, "finance", f"{m} last month") for m in ("cgst", "sgst", "igst")}
        assert parts["igst"] > 0
        total = value(env, "finance", "tax collected last month")
        assert total == pytest.approx(sum(parts.values()))
    finally:
        env.close()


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


def test_annotations_never_change_definition_hashes(rst: Any) -> None:
    """tax_treatment is an annotation and preferred_by a field added after release: neither
    is in the versioned definition, on the client path or the record_outcomes path, so stores
    recorded before them load without IF-STORE-VERSION-CONFLICT."""
    from insightflow.semantic.model import versioned_definition
    from insightflow.verify.metric_tests import record_outcomes

    store = rst.client.store()
    tenant = rst.certifier().tenant_id
    rows = dict(store.query("SELECT metric_id, definition_json FROM metric_versions WHERE tenant_id = ?",
                            (tenant,)))  # fmt: skip
    resolved = rst.client.semantic_model(rst.certifier())
    for m in resolved.model.metrics:
        stored = json.loads(rows[m.id])
        assert "tax_treatment" not in stored, m.id
        assert ("preferred_by" in stored) == bool(m.preferred_by), m.id
        pre = m.model_dump(mode="json")  # the shape recorded before these fields existed
        pre.pop("tax_treatment")
        pre.pop("preferred_by")
        if not m.preferred_by:
            assert stored == pre, m.id
    net = resolved.model.metric("net_sales")
    assert net is not None and net.tax_treatment == "excluded"
    relabelled = net.model_copy(update={"tax_treatment": "included"})
    assert versioned_definition(relabelled) == versioned_definition(net)
    record_outcomes(store, tenant, resolved, [])  # same hashes: no version conflict


# -- TX-02 aggregator settlement measures and per-persona revenue --------------------------


def test_term_preferences_are_not_headline_kpis(rst: Any) -> None:
    from insightflow.api.dashboards import kpi_set

    svc = rst.client._service
    for persona in ("manager", "vp", "founder", "finance"):
        kpis = kpi_set(svc, rst.principal(persona), persona)
        assert not {"aggregator_gov", "aggregator_settlement"} & set(kpis), (persona, kpis)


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


def net_sales_paid_by(env: Any, mode: str) -> Any:
    return env.client.ask(f"net sales paid by {mode} last month", env.principal("vp"), now=env.now)


def test_payment_mode_aliases(rst: Any) -> None:
    by_mode = rst.client.ask(
        "net sales by payment mode last month", rst.principal("vp"), now=rst.now
    )
    per_mode = {row[0]: float(row[1]) for row in by_mode.data.rows}
    assert {"UPI", "card", "cash"} <= set(per_mode)
    total = value(rst, "vp", "net sales last month")
    for alias, mode in (("GPay", "UPI"), ("PhonePe", "UPI"), ("RuPay", "card"), ("nakad", "cash")):
        a, b = net_sales_paid_by(rst, alias), net_sales_paid_by(rst, mode)
        assert a.status == b.status == "answered", (alias, a.answer)
        got = float(a.kpis[0].value)
        assert got == pytest.approx(float(b.kpis[0].value)), alias
        # The filter was applied: the alias returns that mode's share, not all modes.
        assert got == pytest.approx(per_mode[mode]) and got < total, (alias, got, total)


def test_a_declared_mode_with_no_payments_is_not_the_total(rst: Any) -> None:
    total = value(rst, "vp", "net sales last month")
    for word in ("wallet", "Amazon Pay"):  # declared (TX-03) but absent from the fixture
        r = net_sales_paid_by(rst, word)
        shown = float(r.kpis[0].value) if r.status == "answered" and r.kpis else 0.0
        assert shown != pytest.approx(total), (word, r.status, r.answer)
        assert shown == 0.0, (word, r.status, r.answer)


def test_owner_alias_fixes_survive_value_index_rebuilds(rst: Any) -> None:
    gov = rst.certifier()
    first = net_sales_paid_by(rst, "MobiKwik")  # a wallet: no wallet payments in the fixture
    before = float(first.kpis[0].value) if first.kpis else 0.0
    assert before == 0.0
    rst.client.set_value_alias(gov, "payment_mode", "MobiKwik", "UPI")  # the owner's fix
    rst.client.build_value_index(gov, "pos")  # the model says MobiKwik is a wallet
    upi = float(net_sales_paid_by(rst, "UPI").kpis[0].value)
    after = float(net_sales_paid_by(rst, "MobiKwik").kpis[0].value)
    assert after == pytest.approx(upi) and after != pytest.approx(before)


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


def test_a_missing_core_column_is_not_reported_as_an_optional_field(tmp_path: Path) -> None:
    from insightflow.catalog.connectors.base import IntrospectScope
    from insightflow.catalog.connectors.sqlite import SQLiteConnector
    from insightflow.context.runtime import OperationScope
    from insightflow.packs import load_pack
    from insightflow.packs.suggest import suggest

    pack = load_pack("fin")
    path = pack.generate(seed=42, size="tiny").write_sqlite(tmp_path / "f.sqlite")
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE ar_invoices DROP COLUMN tds_amount")  # optional: expected
    con.execute("ALTER TABLE ar_invoices DROP COLUMN issued_at")  # core: a real problem
    con.commit()
    con.close()
    rep = suggest(pack, SQLiteConnector("f", path).introspect(IntrospectScope(), OperationScope()))
    why = rep.dropped["metrics"]
    assert "tds_deducted" in why and not why["tds_deducted"].startswith("optional field absent")
    assert "issued_at" in why["tds_deducted"]


def test_currency_averages_of_taxed_amounts_declare_tax_treatment() -> None:
    """Independent of the lint's wording rule: a currency ratio whose numerator declares a
    GST treatment must declare one too (RTL atv, CRM avg_deal_size, RST/ECM aov)."""
    from insightflow.packs import available, load_pack

    for pid in available():
        model = load_model_text(load_pack(pid).model_text).model
        for m in model.metrics:
            num = model.metric(m.numerator) if m.numerator else None
            if (
                m.unit == "currency"
                and num is not None
                and num.tax_treatment in ("included", "excluded")
            ):
                assert m.tax_treatment is not None, (pid, m.id)
