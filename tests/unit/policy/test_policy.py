"""Policy engine and org hierarchy (IF-SYS-109, OH-01..06, P-00, U-04)."""

from __future__ import annotations

import copy
import random
from datetime import UTC, datetime
from typing import Any

import pytest

from insightflow.context import UserContext
from insightflow.ir.nodes import FieldRef, Filter, MetricQuery, TypedLiteral
from insightflow.policy import (
    Hierarchy,
    HierarchyError,
    PolicyDeniedError,
    PolicyEngine,
    PolicyError,
)
from insightflow.policy.model import OrgModel
from tests.fixtures.policy import policy_doc

NOW = datetime(2026, 10, 15, tzinfo=UTC)


def ctx(user: str, *roles: str, **kw: Any) -> UserContext:
    return UserContext(tenant_id="acme", user_id=user, roles=roles, **kw)


@pytest.fixture
def engine() -> PolicyEngine:
    return PolicyEngine.from_mapping(policy_doc())


def org(**patch: Any) -> OrgModel:
    doc = copy.deepcopy(policy_doc()["policy"]["org"])
    doc.update(patch)
    return OrgModel.model_validate(doc)


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda u: u.append({"id": "acme", "type": "company"}), "duplicate unit ids"),
        (lambda u: u.append({"id": "x", "parent": "ghost", "type": "store"}), "unknown parent"),
        (lambda u: u.append({"id": "x", "type": "planet"}), "undeclared type"),
        (
            lambda u: u.append({"id": "x", "type": "store", "keys": {"sku": [1]}}),
            "unbound dimension",
        ),
        (lambda u: u.__setitem__(0, {"id": "acme", "parent": "south", "type": "company"}), "cycle"),
    ],
)
def test_invalid_hierarchy_blocks_activation(mutate: Any, needle: str) -> None:
    units = copy.deepcopy(policy_doc()["policy"]["org"]["units"])
    mutate(units)
    with pytest.raises(HierarchyError, match=needle):
        Hierarchy(org(units=units))


def test_subtree_and_member_scope() -> None:
    h = Hierarchy(org())
    south = h.scope_for("south.mgr", now=NOW)
    assert south.keys["outlet"] == {1, 2}
    assert h.scope_for("powai.mgr", now=NOW).keys["outlet"] == {4}  # member: own unit only
    assert h.scope_for("stranger", now=NOW).keys["outlet"] == frozenset()
    assert h.scope_for("expired.mgr", now=NOW).keys["outlet"] == frozenset()  # OH-06
    assert h.scope_for("stranger", now=NOW, extra_units=["store_5", "nope"]).keys["outlet"] == {5}


def test_scope_matches_reference_for_random_principals() -> None:
    """IF-SYS-109-V02: scope equals an independent reference for 1,000 random principals."""
    rng = random.Random(7)
    units = [{"id": "u0", "type": "node"}]
    for i in range(1, 300):
        units.append({"id": f"u{i}", "parent": f"u{rng.randrange(i)}", "type": "node",
                      "keys": {"outlet": [i]}})  # fmt: skip
    members = []
    for p in range(1000):
        for _ in range(rng.randint(0, 3)):
            members.append({"user": f"p{p}", "unit": f"u{rng.randrange(300)}",
                            "role": rng.choice(["manager", "member"])})  # fmt: skip
    model = OrgModel.model_validate({"bindings": [{"unit_type": "node", "dimension": "outlet"}],
                                     "units": units, "memberships": members})  # fmt: skip
    h = Hierarchy(model)
    parent = {u["id"]: u.get("parent") for u in units}

    def under(u: str, root: str) -> bool:
        while u is not None:
            if u == root:
                return True
            u = parent[u]  # type: ignore[assignment]
        return False

    for p in range(1000):
        mine = [m for m in members if m["user"] == f"p{p}"]
        expected = set()
        for m in mine:
            scoped = (
                [u["id"] for u in units if under(u["id"], m["unit"])]
                if m["role"] == "manager"
                else [m["unit"]]
            )
            expected |= {int(u[1:]) for u in scoped if u != "u0"}
        assert set(h.scope_for(f"p{p}", now=NOW).keys["outlet"]) == expected


def test_reorg_changes_version_and_fingerprint(engine: PolicyEngine, rst_resolved: Any) -> None:
    before = engine.decide(ctx("powai.mgr", "store_manager"), rst_resolved, now=NOW)
    doc = policy_doc()
    doc["policy"]["org"]["memberships"][1]["unit"] = "store_5"  # OH-03 / PT-04 reorg
    after = PolicyEngine.from_mapping(doc).decide(
        ctx("powai.mgr", "store_manager"), rst_resolved, now=NOW
    )
    assert before.hierarchy_version != after.hierarchy_version
    assert before.fingerprint != after.fingerprint
    assert after.row_filters[0].values == (5,)


def test_grants_scope_and_deny_by_default(engine: PolicyEngine, rst_resolved: Any) -> None:
    ceo = engine.decide(ctx("ceo", "ceo"), rst_resolved, now=NOW)
    assert ceo.unscoped and ceo.can_view_sql and "customer_name" in ceo.dimensions
    mgr = engine.decide(ctx("south.mgr", "area_manager"), rst_resolved, now=NOW)
    assert not mgr.unscoped and "customer_name" not in mgr.dimensions and not mgr.can_view_sql
    cashier = engine.decide(ctx("cashier.1", "cashier"), rst_resolved, now=NOW)
    assert cashier.metrics == {"orders"} and cashier.dimensions == {"channel", "daypart"}
    intern = engine.decide(ctx("x", "intern"), rst_resolved, now=NOW)
    assert not intern.sees_anything
    stranger_mgr = engine.decide(ctx("nobody", "area_manager"), rst_resolved, now=NOW)
    assert not stranger_mgr.sees_anything  # grant but empty org scope -> nothing visible
    assert not PolicyEngine.deny_all().decide(ctx("ceo", "ceo"), rst_resolved).sees_anything
    # Personas never widen access (P-00): the decision ignores the requested persona.
    persona = engine.decide(ctx("cashier.1", "cashier", persona=None), rst_resolved, now=NOW)
    assert persona.fingerprint == cashier.fingerprint


def test_authorize(engine: PolicyEngine, rst_resolved: Any) -> None:
    mgr = engine.decide(ctx("south.mgr", "area_manager"), rst_resolved, now=NOW)
    assert mgr.authorize(MetricQuery(metrics=("net_sales",)), rst_resolved)[0].values == (1, 2)
    with pytest.raises(PolicyDeniedError) as e:
        mgr.authorize(MetricQuery(metrics=("orders",), dimensions=("customer_name",)), rst_resolved)
    assert e.value.detail == "That information is not available to you."  # R1: no leak
    cashier = engine.decide(ctx("cashier.1", "cashier"), rst_resolved, now=NOW)
    with pytest.raises(PolicyDeniedError):
        cashier.authorize(MetricQuery(metrics=("net_sales",)), rst_resolved)
    f = Filter(field=FieldRef(kind="dimension", id="outlet"), op="eq",
               values=(TypedLiteral(type="string", value="Powai"),))  # fmt: skip
    with pytest.raises(PolicyDeniedError):
        cashier.authorize(MetricQuery(metrics=("orders",), filters=(f,)), rst_resolved)


def test_company_aggregates_only_when_published(engine: PolicyEngine, rst_yaml: str) -> None:
    import yaml

    from insightflow.semantic import load_model_text

    doc = yaml.safe_load(rst_yaml)
    for m in doc["metrics"]:
        if m["id"] == "orders":
            m["visibility"] = "company_aggregate_allowed"
    model = load_model_text(yaml.safe_dump(doc))
    mgr = engine.decide(ctx("south.mgr", "area_manager"), model, now=NOW)
    assert mgr.authorize(MetricQuery(metrics=("orders",), scope="company"), model) == ()
    with pytest.raises(PolicyDeniedError):  # OH-04: never a breakdown
        mgr.authorize(
            MetricQuery(metrics=("orders",), dimensions=("outlet",), scope="company"), model
        )
    f = Filter(
        field=FieldRef(kind="dimension", id="city"),
        op="eq",
        values=(TypedLiteral(type="string", value="Pune"),),
    )
    with pytest.raises(PolicyDeniedError):  # SEC2-06: no differencing through filters
        mgr.authorize(MetricQuery(metrics=("orders",), filters=(f,), scope="company"), model)
    with pytest.raises(PolicyDeniedError):
        mgr.authorize(MetricQuery(metrics=("net_sales",), scope="company"), model)


def test_policy_file_errors(tmp_path: Any) -> None:
    with pytest.raises(PolicyError):
        PolicyEngine.from_mapping({"grants": []})
    with pytest.raises(PolicyError):
        PolicyEngine.from_mapping({"policy": {"version": 0}})
    with pytest.raises(PolicyError):
        PolicyEngine.from_file(tmp_path / "missing.yaml")
    with pytest.raises(PolicyError):
        PolicyEngine.from_mapping(
            {
                "policy": {
                    "version": 1,
                    "org": {
                        "memberships": [
                            {
                                "user": "a",
                                "unit": "b",
                                "role": "m",
                                "valid_until": "2026-01-01T00:00:00",
                            }
                        ]
                    },
                }
            }
        )  # naive
