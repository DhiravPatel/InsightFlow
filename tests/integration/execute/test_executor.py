"""Execution coordinator: policy-scoped execution, small cells, Compare, admission (M6/M7)."""

from __future__ import annotations

import threading
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml

from insightflow.compile.compiler import CompileOptions
from insightflow.context import Limits, UserContext
from insightflow.errors import CompileError, ExecutionError
from insightflow.execute.coordinator import Admission, Executor
from insightflow.ir import parse_document
from insightflow.policy import PolicyDeniedError, PolicyEngine
from insightflow.semantic import load_model_text
from tests.fixtures.policy import policy_doc
from tests.fixtures.rst_model import OUTLET_NAME, settled

TZ = "Asia/Kolkata"
NOW = datetime(2026, 10, 15, 12, tzinfo=ZoneInfo(TZ))
AUG = {"range": {"kind": "absolute", "start": "2026-08-01", "end": "2026-09-01"}}


def mq(**kw: Any) -> dict[str, Any]:
    return {"node": "MetricQuery", "time": AUG, **kw}


def run(conn: Any, model: Any, user: str, roles: tuple[str, ...], nodes: dict[str, Any],
        executor: Executor | None = None, **opts: Any) -> Any:  # fmt: skip
    decision = PolicyEngine.from_mapping(policy_doc()).decide(
        UserContext(tenant_id="acme", user_id=user, roles=roles), model, now=datetime.now(UTC)
    )
    ex = executor or Executor(conn, Admission(4, 1000, 1.0), limits=Limits())
    doc = parse_document({"root": "n1", "nodes": nodes})
    return ex.run(doc, model, decision, CompileOptions(dialect=conn.capabilities().dialect,
                                                       timezone=TZ, now=NOW, **opts))  # fmt: skip


def aug_bills(rst: Any) -> list[dict[str, Any]]:
    return [
        b
        for b in rst.bills()
        if settled(b) and datetime(2026, 8, 1) <= b["settled_at"] < datetime(2026, 9, 1)
    ]


def test_row_scope_matches_reference(conn: Any, rst: Any, rst_resolved: Any) -> None:
    res = run(conn, rst_resolved, "south.mgr", ("area_manager",),
              {"n1": mq(metrics=["orders"], dimensions=["outlet"])})  # fmt: skip
    rows = {r["outlet"]: r["orders"] for r in res.nodes["n1"].records()}
    ref: dict[str, int] = defaultdict(int)
    for b in aug_bills(rst):
        if b["outlet_id"] in (1, 2):
            ref[OUTLET_NAME[b["outlet_id"]]] += 1
    assert rows == dict(ref)  # 0 unauthorized rows (ACC-T12 on this fixture)
    total = run(conn, rst_resolved, "south.mgr", ("area_manager",), {"n1": mq(metrics=["orders"])})
    assert total.nodes["n1"].records()[0]["orders"] == sum(ref.values())
    assert "results are limited to your organization scope" in total.assumptions


def test_scope_cannot_be_widened_by_filters(conn: Any, rst_resolved: Any) -> None:
    f = {
        "field": {"kind": "dimension", "id": "outlet"},
        "op": "eq",
        "values": [{"type": "string", "value": "Bandra"}],
    }
    res = run(
        conn,
        rst_resolved,
        "south.mgr",
        ("area_manager",),
        {"n1": mq(metrics=["orders"], filters=[f])},
    )
    assert res.nodes["n1"].records()[0]["orders"] == 0


def test_unscopable_metric_fails_closed(conn: Any, rst_yaml: str) -> None:
    doc = yaml.safe_load(rst_yaml)
    doc["metrics"].append({"id": "customer_count", "label": "Customers", "type": "count",
                           "entity": "customers", "unit": "count", "additive": True})  # fmt: skip
    model = load_model_text(yaml.safe_dump(doc))
    with pytest.raises(CompileError) as e:
        run(
            conn,
            model,
            "south.mgr",
            ("area_manager",),
            {"n1": {"node": "MetricQuery", "metrics": ["customer_count"]}},
        )
    assert e.value.code == "IF-POLICY-UNSCOPABLE"
    ok = run(
        conn, model, "ceo", ("ceo",), {"n1": {"node": "MetricQuery", "metrics": ["customer_count"]}}
    )
    assert ok.nodes["n1"].records()[0]["customer_count"] == 300


def test_denied_before_any_query(conn: Any, rst_resolved: Any) -> None:
    with pytest.raises(PolicyDeniedError):
        run(conn, rst_resolved, "cashier.1", ("cashier",), {"n1": mq(metrics=["net_sales"])})


def test_small_cell_suppression(conn: Any, rst: Any, rst_yaml: str) -> None:
    doc = yaml.safe_load(rst_yaml)
    doc["metrics"].append({"id": "guest_orders", "label": "Guest orders", "type": "count", "entity": "bills",
                           "filters": ["bills.status = 'settled'", "bills.is_test = false"],
                           "time": {"column": "bills.settled_at", "timezone": TZ}, "unit": "count",
                           "additive": True, "privacy_key": "bills.customer_id"})  # fmt: skip
    model = load_model_text(yaml.safe_dump(doc))
    day = {"range": {"kind": "absolute", "start": "2026-08-03", "end": "2026-08-04"}}
    res = run(conn, model, "ceo", ("ceo",),
              {"n1": {"node": "MetricQuery", "metrics": ["guest_orders"], "dimensions": ["outlet"], "time": day}})  # fmt: skip
    node = res.nodes["n1"]
    assert all(c.role != "cell_count" for c in node.output)  # people counts never leave
    people: dict[str, set[int]] = defaultdict(set)
    counts: dict[str, int] = defaultdict(int)
    for b in rst.bills():
        if settled(b) and datetime(2026, 8, 3) <= b["settled_at"] < datetime(2026, 8, 4):
            counts[OUTLET_NAME[b["outlet_id"]]] += 1
            if b["customer_id"] is not None:
                people[OUTLET_NAME[b["outlet_id"]]].add(b["customer_id"])
    for r in node.records():
        expected = counts[r["outlet"]] if len(people[r["outlet"]]) >= 5 else None
        assert r["guest_orders"] == expected, r["outlet"]
    assert node.suppressed_cells == sum(1 for o in counts if len(people[o]) < 5) > 0
    # M29: the withheld cells are named, so a hidden value is never read as a real NULL / zero
    recs = node.records()
    assert {recs[i]["outlet"] for i, m in node.hidden if m == "guest_orders"} == {
        o for o in counts if len(people[o]) < 5
    }
    assert len(node.hidden) == node.suppressed_cells


def test_compare_modes_and_alignment(conn: Any, rst_resolved: Any) -> None:
    sep = {"range": {"kind": "absolute", "start": "2026-09-01", "end": "2026-10-01"}}
    nodes = {"n1": {"node": "Compare", "base": "n2", "other": "n3", "mode": "pct"},
             "n2": {"node": "MetricQuery", "metrics": ["orders", "net_sales"], "dimensions": ["city"], "time": sep},
             "n3": mq(metrics=["orders", "net_sales"], dimensions=["city"])}  # fmt: skip
    res = run(conn, rst_resolved, "ceo", ("ceo",), nodes)
    cmp_ = res.nodes["n1"]
    base = {r["city"]: r for r in res.nodes["n2"].records()}
    other = {r["city"]: r for r in res.nodes["n3"].records()}
    for row in cmp_.rows:
        city = row.keys["city"]
        e = row.values["orders"]
        assert e["delta"] == base[city]["orders"] - other[city]["orders"]
        assert e["delta_pct"] == pytest.approx(
            (base[city]["orders"] - other[city]["orders"]) / other[city]["orders"] * 100
        )
    share = run(
        conn, rst_resolved, "ceo", ("ceo",), {**nodes, "n1": {**nodes["n1"], "mode": "share_point"}}
    )
    assert sum(r.values["orders"]["share_point"] for r in share.nodes["n1"].rows) == pytest.approx(
        0, abs=1e-9
    )
    weekly = {"range": AUG["range"], "grain": "week"}
    sept_weekly = {"range": sep["range"], "grain": "week"}
    aligned = run(conn, rst_resolved, "ceo", ("ceo",), {
        "n1": {"node": "Compare", "base": "n2", "other": "n3"},
        "n2": {"node": "MetricQuery", "metrics": ["orders"], "time": sept_weekly},
        "n3": {"node": "MetricQuery", "metrics": ["orders"], "time": weekly}})  # fmt: skip
    first = aligned.nodes["n1"].rows[0]
    assert (
        first.keys["period"].isoformat() == "2026-08-31"
        and first.keys["other_period"].isoformat() == "2026-07-27"
    )
    assert "aligned by position" in aligned.nodes["n1"].notes[0]


def test_admission_budget_rate_and_busy(conn: Any, rst_resolved: Any) -> None:
    nodes = {"n1": {"node": "Compare", "base": "n2", "other": "n3"},
             "n2": mq(metrics=["orders"]), "n3": mq(metrics=["orders"])}  # fmt: skip
    with pytest.raises(ExecutionError) as e:
        run(conn, rst_resolved, "ceo", ("ceo",), nodes,
            Executor(conn, Admission(4, 1000, 1.0), limits=Limits(), max_queries_per_request=1))  # fmt: skip
    assert e.value.code == "IF-EXEC-ADMISSION-BUDGET"
    limited = Executor(conn, Admission(4, 2, 1.0), limits=Limits())
    run(conn, rst_resolved, "ceo", ("ceo",), nodes, limited)
    with pytest.raises(ExecutionError) as e:
        run(conn, rst_resolved, "ceo", ("ceo",), {"n1": mq(metrics=["orders"])}, limited)
    assert e.value.code == "IF-EXEC-ADMISSION-RATE"
    run(
        conn, rst_resolved, "south.mgr", ("area_manager",), {"n1": mq(metrics=["orders"])}, limited
    )  # per principal
    busy = Admission(1, 1000, 0.05)
    hold = threading.Event()
    with busy.slot("someone"):
        with pytest.raises(ExecutionError) as e:
            run(conn, rst_resolved, "ceo", ("ceo",), {"n1": mq(metrics=["orders"])},
                Executor(conn, busy, limits=Limits()))  # fmt: skip
        hold.set()
    assert e.value.code == "IF-EXEC-ADMISSION-BUSY"


def test_cost_estimate_gate(conn: Any, rst: Any, rst_resolved: Any) -> None:
    from dataclasses import replace

    from insightflow.catalog.connectors.base import IntrospectScope
    from insightflow.catalog.discovery import discover
    from insightflow.context import OperationScope

    snap = discover(conn, IntrospectScope(), OperationScope())
    snap = replace(
        snap, tables=tuple(replace(t, row_count_estimate=10_000_000) for t in snap.tables)
    )
    ex = Executor(
        conn,
        Admission(4, 1000, 1.0),
        limits=Limits(),
        max_rows_scanned_estimate=15_000_000,
        catalog=snap,
    )
    single = run(conn, rst_resolved, "ceo", ("ceo",), {"n1": mq(metrics=["orders"])}, ex)
    assert single.rows_scanned_estimate == 10_000_000
    with pytest.raises(ExecutionError) as e:
        run(
            conn,
            rst_resolved,
            "ceo",
            ("ceo",),
            {"n1": mq(metrics=["orders"], dimensions=["outlet"])},
            ex,
        )
    assert e.value.code == "IF-EXEC-ADMISSION-COST"


def test_unsupported_nodes_are_explicit(conn: Any, rst_resolved: Any) -> None:
    with pytest.raises(ExecutionError) as e:
        run(conn, rst_resolved, "ceo", ("ceo",),
            {"n1": {"node": "Retrieve", "query_text": "discount cap", "collections": ["sop"]}})  # fmt: skip
    assert e.value.code == "IF-EXEC-UNSUPPORTED-NODE"
