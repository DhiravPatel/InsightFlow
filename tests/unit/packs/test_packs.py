"""Domain packs: seeded generators (FX-01/02/04), pack lint (IF-SYS-113-V04), golden metric
tests and certification (IF-SYS-113-V02/V03), golden-case extraction from Part XVII."""

from __future__ import annotations

import copy
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow.catalog.connectors.base import IntrospectScope
from insightflow.catalog.connectors.sqlite import SQLiteConnector
from insightflow.catalog.discovery import discover
from insightflow.context.runtime import OperationScope
from insightflow.packs import Pack, available, lint_pack, load_pack

ROOT = Path(__file__).parents[3]


def test_registry() -> None:
    assert {"rst", "rtl"} <= set(available())
    with pytest.raises(ValueError, match="unknown pack"):
        load_pack("nope")


@pytest.mark.parametrize("pack_id", ["rst", "rtl"])
def test_generator_is_deterministic_and_tiny_is_about_10k_rows(pack_id: str) -> None:
    pack = load_pack(pack_id)
    a, b, c = pack.generate(42, "tiny"), pack.generate(42, "tiny"), pack.generate(7, "tiny")
    assert a.fingerprint() == b.fingerprint() != c.fingerprint()
    assert 8_000 <= sum(a.row_counts.values()) <= 12_000  # FX-04 tiny ~10k rows
    assert set(a.tables) == set(pack.meta["reference_tables"])
    with pytest.raises(ValueError, match="size must be one of"):
        pack.generate(42, "huge")


def test_rst_fixture_data_quality_cases_and_anomalies() -> None:
    ds = load_pack("rst").generate(42, "tiny")
    bills = ds.records("bills")
    gt = ds.ground_truth
    dupes = [b for b in bills if b["is_duplicate"]]
    assert len(dupes) == gt["duplicates"] >= 1  # FX-01 duplicates flagged by natural key
    originals = {b["bill_no"] for b in bills if not b["is_duplicate"]}
    assert all(d["bill_no"] in originals for d in dupes)
    late = [b for b in bills if (b["loaded_at"] - b["settled_at"]) > timedelta(days=1)]
    assert len(late) == gt["late_arriving_rows"] >= 1
    null_channel = sum(1 for b in bills if b["order_source"] is None) / len(bills)
    assert 0.002 < null_channel < 0.03  # optional-column nulls
    assert {b["status"] for b in bills} >= {"settled", "cancelled"}
    drop = gt["net_sales_drop"]
    week = date.fromisoformat(drop["week_start"])
    assert week.weekday() == 0 and 18 <= drop["injected_drop_pct"] <= 30  # FX-02 ground truth
    items = {i["item_id"]: i["item_name"] for i in ds.records("items")}
    spike = date.fromisoformat(gt["aov_spike"]["week_start"])
    platter_days = {
        b["settled_at"].date()
        for b in bills
        for li in ds.records("bill_items")
        if li["bill_id"] == b["bill_id"] and items[li["item_id"]] == gt["aov_spike"]["item"]
    }
    assert platter_days and all(spike <= d < spike + timedelta(days=7) for d in platter_days)


def test_rtl_fixture_returns_reference_lines_and_happen_later() -> None:
    ds = load_pack("rtl").generate(42, "tiny")
    lines = {li["line_id"]: li for li in ds.records("transaction_lines")}
    txns = {t["txn_id"]: t for t in ds.records("transactions")}
    rets = ds.records("returns")
    assert rets
    for r in rets:
        line = lines[r["line_id"]]
        assert r["sku_id"] == line["sku_id"] and r["amount"] == line["net_amount"]
        assert r["returned_at"] > txns[line["txn_id"]]["txn_at"]
    assert ds.ground_truth["duplicates"] >= 1 and ds.ground_truth["late_arriving_rows"] >= 1


@pytest.mark.parametrize("pack_id", ["rst", "rtl"])
def test_pack_lints_clean_against_its_fixture_catalog(pack_id: str, tmp_path: Path) -> None:
    pack = load_pack(pack_id)
    ds = pack.generate(42, "tiny")
    conn = SQLiteConnector("lint", ds.write_sqlite(tmp_path / "f.sqlite"))
    try:
        snap = discover(conn, IntrospectScope(), OperationScope())
    finally:
        conn.close()
    issues = lint_pack(pack, ds, snap)
    assert [i for i in issues if i.severity == "error"] == []
    assert len(pack.cases) >= 160


def _mutated(pack: Pack, **changes: Any) -> Pack:
    meta = copy.deepcopy(pack.meta)
    meta.update(changes)
    return Pack(pack.id, pack.path, meta, pack.model_text, pack.cases)


def test_pack_lint_catches_defects() -> None:
    pack = load_pack("rst")
    codes = {i.code for i in lint_pack(_mutated(pack, version="1.0"))}
    assert "PACK-SEMVER" in codes
    # A template that is neither modelled nor declared unsupported, used as a vp KPI.
    kpis = {**pack.meta["persona_kpis"], "vp": [*pack.meta["persona_kpis"]["vp"], "basket_depth"]}
    mutated = _mutated(
        pack, template_metrics=[*pack.meta["template_metrics"], "basket_depth"], persona_kpis=kpis
    )
    codes = {i.code for i in lint_pack(mutated)}
    assert "PACK-COVERAGE" in codes and "PACK-KPI" in codes
    broken = Pack(
        pack.id,
        pack.path,
        pack.meta,
        pack.model_text.replace("bills.sub_total", "bills.sub_totl"),
        pack.cases,
    )
    ds = pack.generate(42, "tiny")
    assert "PACK-MODEL" in {i.code for i in lint_pack(broken, ds, _catalog(ds))}


def _catalog(ds: Any) -> Any:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        conn = SQLiteConnector("lint", ds.write_sqlite(Path(tmp) / "f.sqlite"))
        try:
            return discover(conn, IntrospectScope(), OperationScope())
        finally:
            conn.close()


@pytest.mark.parametrize("env_name", ["rst_pack_env", "rtl_pack_env"])
def test_golden_metric_tests_pass_and_certify(
    env_name: str, request: pytest.FixtureRequest
) -> None:
    """Every supported template metric passes scalar, breakdown and edge tests computed by the
    pure-Python reference, and is certified only then (IF-SYS-113-V02/V03)."""
    env = request.getfixturevalue(env_name)
    assert env.golden and all(o.passed for o in env.golden), [o for o in env.golden if not o.passed]
    meta = env.pack.meta
    modelled = set(meta["template_metrics"]) - set(meta["unsupported_metrics"])
    assert modelled <= set(env.certified)
    assert env.certification_blocked == {}
    r = env.client.ask("net sales last month", env.principal("founder"), now=env.now)
    assert r.status == "answered" and r.certified is True


def test_golden_yaml_matches_the_spec() -> None:
    """The committed golden cases are exactly what the extractor reads from Part XVII."""
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "extract_golden.py"), "rst", "rtl", "--check"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    for pack_id, n in (("rst", 172), ("rtl", 165)):
        doc = yaml.safe_load((ROOT / "src/insightflow/packs" / pack_id / "golden.yaml").read_text())
        assert doc["source"]["cases"] == n == len(doc["cases"])


def test_extractor_parses_the_ir_notation() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import extract_golden as eg
    finally:
        sys.path.pop(0)
    mq = eg._expected("`{node: MetricQuery, metrics: [net_sales], dims: [item], time: last_week, "
                      "order: [net_sales desc, item_key asc], limit: 5}`")  # fmt: skip
    assert mq["metrics"] == ["net_sales"] and mq["dimensions"] == ["item"] and mq["limit"] == 5
    assert mq["order"][0] == {"field": "net_sales", "dir": "desc"} and mq["time"] == "last_week"
    trend = eg._expected("{node: MetricQuery, metrics: [orders], dims: [time.week], time: last_12_weeks, "
                         "grain: week, order: [time.week asc]}")  # fmt: skip
    assert trend["dimensions"] == [] and trend["grain"] == "week"
    cmp_ = eg._expected("{node: Compare, base: MetricQuery{metrics:[net_sales], time:month_to_date}, "
                        "other: MetricQuery{metrics:[net_sales], time:previous_month_same_elapsed_days}, "
                        "mode: [abs, pct], align_by: period}")  # fmt: skip
    assert cmp_["base"]["time"] == "month_to_date" and cmp_["mode"] == ["abs", "pct"]
    flt = eg._expected("{node: MetricQuery, metrics: [net_sales], dims: [category], "
                       "filters: [outlet != :v1], time: last_week}")  # fmt: skip
    assert flt["filters"] == [{"dimension": "outlet", "op": "ne", "param": "v1"}]
    assert eg._expected("{node: Clarify, slot: metric, options: [a, b], reason: x}")["options"] == [
        "a",
        "b",
    ]
    assert eg._route("semantic")["accept"] == ["semantic", "verified_query", "cache"]
    assert eg._status("answered (scope-limited) or denied") == ["answered", "denied"]
