"""Result verification (IF-SYS-040, ACC-M09 reconciliation, M10 sanity, M13 freshness, M14 coverage)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from insightflow.catalog.connectors.base import CompiledQuery, OutputColumn
from insightflow.execute.coordinator import Executor, TabularResult
from insightflow.ir.nodes import MetricQuery
from insightflow.verify import checks as vchecks
from tests.conftest import App


def checks_of(app: Any, question: str) -> tuple[Any, list[Any]]:
    r = app.ask(question)
    ev = app.client.evidence(r.request_id)
    return r, ev["checks"]


def by(checks: list[Any], name: str) -> list[tuple[str, str | None]]:
    return [(k.status, k.metric_id) for k in checks if k.name == name]


def test_reconciliation_passes_for_additive_breakdowns(app: Any) -> None:
    r, checks = checks_of(app, "net sales by outlet last month")
    assert by(checks, "reconciliation") == [("pass", "net_sales")]
    assert r.status == "answered" and r.cost.queries == 2  # main query + verification total
    _, checks = checks_of(app, "weekly orders trend last quarter")
    assert by(checks, "reconciliation") == [("pass", "orders")]


def test_reconciliation_skips_where_parts_cannot_add_up(app: Any) -> None:
    _, checks = checks_of(app, "top 3 outlets by net sales last month")
    assert [(k.status, k.detail) for k in checks if k.name == "reconciliation"] == [
        ("skip", "top-N cut")
    ]
    _, checks = checks_of(app, "aov by outlet last month")
    assert by(checks, "reconciliation") == [("skip", "aov")]
    _, checks = checks_of(app, "net sales last month")
    assert by(checks, "reconciliation") == []  # nothing to reconcile for a scalar


def test_failed_reconciliation_is_never_hidden(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    baseline = app.ask("orders by city last month")
    original = Executor.verification_query

    def skewed(self: Executor, *a: Any, **kw: Any) -> TabularResult:
        res = original(self, *a, **kw)
        rows = tuple(tuple(v + 1 if isinstance(v, int) else v for v in r) for r in res.rows)
        return TabularResult(res.node_id, res.output, rows, res.truncated, res.truncation_reason,
                             res.compiled, res.suppressed_cells, res.elapsed_ms)  # fmt: skip

    monkeypatch.setattr(Executor, "verification_query", skewed)
    app.client._service.cache.clear_tenant("acme")
    r = app.ask("orders by city last month")
    assert r.status == "partial"
    assert any(lim.startswith("check failed (reconciliation, orders)") for lim in r.limitations)
    assert r.confidence.score == pytest.approx(baseline.confidence.score * 0.5, abs=1e-3)


def test_empty_period_reports_missing_data_not_zero(app: Any) -> None:
    r, checks = checks_of(app, "net sales in 2020")
    assert by(checks, "coverage") == [("warn", None)]
    assert r.answer.startswith("No data is loaded for 2020-01-01 to 2021-01-01")
    assert "hidden" not in r.answer and r.kpis == () and r.visualizations == ()
    assert any("not a confirmed zero" in lim for lim in r.limitations)


def test_zero_with_loaded_data_is_confirmed(app: Any, rst: Any) -> None:
    def cover_with_rows(q: MetricQuery) -> int:
        return 42

    res = _tab([("orders", "metric", "count")], [(0,)])
    q = MetricQuery(node="MetricQuery", metrics=("orders",))
    [k] = vchecks.coverage(q, res, cover_with_rows)
    assert (k.status, "42 source rows") == ("pass", k.detail[:14])
    assert vchecks.coverage(q, _tab([("orders", "metric", "count")], [(5,)]), cover_with_rows) == []
    [k] = vchecks.coverage(q, res, lambda _q: None)
    assert k.status == "warn"


def test_year_and_quarter_labels_set_the_window(app: Any) -> None:
    r = app.ask("orders in 2026")
    assert "2026-01-01 to 2027-01-01" in r.answer and "read as calendar year 2026" in str(
        r.assumptions
    )
    r = app.ask("orders q3 2026")
    assert "2026-07-01 to 2026-10-01" in r.answer


# --- unit-level ---------------------------------------------------------------------------


def _tab(cols: list[tuple[str, str, str | None]], rows: list[tuple[Any, ...]]) -> TabularResult:
    output = tuple(OutputColumn(n, role, "decimal", ref=n, unit=u) for n, role, u in cols)  # type: ignore[arg-type]
    return TabularResult("n1", output, tuple(rows), False, None,
                         CompiledQuery("sqlite", "SELECT 1", {}, output, (), "s"), 0, 0.0)  # fmt: skip


def test_sanity_bounds(rst_resolved: Any) -> None:
    ok = _tab([("discount_pct", "metric", "percent")], [(Decimal("12.5"),)])
    assert [k.status for k in vchecks.sanity(ok, rst_resolved)] == ["pass"]
    bad = _tab([("discount_pct", "metric", "percent")], [(Decimal("140"),), (Decimal("-1"),)])
    [k] = vchecks.sanity(bad, rst_resolved)
    assert k.status == "fail" and k.detail.startswith(
        "2 value(s) outside plausible range 0.0..100.0"
    )
    no_range = _tab([("orders", "metric", "count")], [(-5,)])
    assert vchecks.sanity(no_range, rst_resolved) == []


def test_null_share_warns_above_20_percent() -> None:
    res = _tab([("channel", "dimension", None), ("orders", "metric", "count")],
               [("SWG", 70), (None, 30)])  # fmt: skip
    [k] = vchecks.null_share(res)
    assert k.status == "warn" and k.detail.startswith("30% of orders")
    fine = _tab([("channel", "dimension", None), ("orders", "metric", "count")],
                [("SWG", 90), (None, 10)])  # fmt: skip
    assert vchecks.null_share(fine) == []


@pytest.mark.parametrize(("sla", "status"), [("PT1H", "fail"), ("P3650D", "pass")])
def test_freshness_sla_against_watermark(
    tmp_path: Path, rst: Any, rst_yaml: str, sla: str, status: str
) -> None:
    yaml = rst_yaml.replace("- id: net_sales\n", f"- id: net_sales\n  freshness_sla: {sla}\n")
    assert f"freshness_sla: {sla}" in yaml
    connectors = [{"id": "pos", "kind": "sqlite", "dsn": str(rst.sqlite_path),
                   "watermarks": {"bills": "settled_at"}}]  # fmt: skip
    app = App(tmp_path, rst, yaml, connectors=connectors)
    try:
        # The fixture's latest bill is after app.now, so ask "as of" a later moment.
        later = datetime(2026, 11, 2, 12, tzinfo=ZoneInfo("Asia/Kolkata"))
        r = app.ask("net sales last month", now=later)
        checks = app.client.evidence(r.request_id)["checks"]
        [k] = [k for k in checks if k.name == "freshness"]
        assert k.status == status and "h old (SLA " + sla + ")" in k.detail
        assert r.status == ("partial" if status == "fail" else "answered")
        if status == "fail":
            assert any("freshness" in lim for lim in r.limitations)
    finally:
        app.client.close()


def test_freshness_skips_without_watermark(rst_resolved: Any) -> None:
    q = MetricQuery(node="MetricQuery", metrics=("net_sales",))
    now = datetime(2026, 10, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert vchecks.freshness(q, rst_resolved, {}, now) == []  # no SLA declared on the fixture
