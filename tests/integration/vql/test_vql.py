"""Verified query library (IF-SYS-100-V01..V07, SEC2-14)."""

from __future__ import annotations

import copy
from typing import Any

import pytest
import yaml

from insightflow.errors import AuthError
from insightflow.normalize import TimeContext
from insightflow.semantic import load_model_text
from insightflow.vql import VQLError

HASH = "a" * 64
ENTRY = {
    "id": "top_outlets_net_sales",
    "canonical": "top {limit} outlets by net sales {time}",
    "paraphrases": ["best {limit} stores by net sales {time}", "sabse zyada net sales wale {limit} outlet {time}"],
    "ir": {"root": "n1", "nodes": {"n1": {"node": "MetricQuery", "metrics": ["net_sales"],
           "dimensions": ["outlet"], "order": [{"field": {"kind": "metric", "id": "net_sales"}, "dir": "desc"}],
           "limit": "{{limit}}", "time": {"range": "{{time}}"}}}},
    "slots": {"limit": {"type": "integer", "default": 5}, "time": {"type": "time"}},
    "owner": "finance@example.invalid",
    "approved_at": "2026-11-01T00:00:00+00:00",
    "metric_versions": {"net_sales": 1},
    "test_result_hash": HASH,
}  # fmt: skip
CHANNEL = {
    "id": "orders_for_channel",
    "canonical": "orders from {channel} {time}",
    "paraphrases": ["{channel} orders {time}"],
    "ir": {"root": "n1", "nodes": {"n1": {"node": "MetricQuery", "metrics": ["orders"], "filters": [
        {"field": {"kind": "dimension", "id": "channel"}, "op": "eq", "values": ["{{channel}}"]}],
        "time": {"range": "{{time}}"}}}},
    "slots": {"channel": {"type": "value", "dimension": "channel"}, "time": {"type": "time"}},
    "owner": "ops@example.invalid", "approved_at": "2026-11-01T00:00:00+00:00",
    "metric_versions": {"orders": 1}, "test_result_hash": HASH,
}  # fmt: skip


def lib(app: Any) -> Any:
    return app.client._vql


def nq(app: Any, text: str) -> Any:
    model = app.client._model(app.ceo)
    return app.client._service._normalizer("acme", model).normalize(
        text, TimeContext(today=app.now.date())
    )


def load(app: Any, *entries: dict[str, Any]) -> list[str]:
    path = app.config_path.parent / "vql.yaml"
    path.write_text(yaml.safe_dump({"verified_queries": list(entries)}), encoding="utf-8")
    return app.client.load_verified_queries(app.gov, path)  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    "missing", ["owner", "metric_versions", "test_result_hash", "paraphrases", "ir"]
)
def test_entry_schema_requires_every_field(app: Any, missing: str) -> None:
    bad = {k: v for k, v in ENTRY.items() if k != missing}
    with pytest.raises(VQLError):
        load(app, bad)


def test_undeclared_slots_and_unknown_metrics_rejected(app: Any) -> None:
    bad = copy.deepcopy(ENTRY)
    bad["slots"] = {"time": {"type": "time"}}
    with pytest.raises(VQLError, match="undeclared slots"):
        load(app, bad)
    bad = copy.deepcopy(ENTRY)
    bad["metric_versions"] = {"ghost": 1}
    with pytest.raises(VQLError, match="unknown metric"):
        load(app, bad)


def test_match_and_slot_filling(app: Any) -> None:
    load(app, ENTRY, CHANNEL)
    model = app.client._model(app.ceo)
    m = lib(app).match(
        "acme", nq(app, "top 3 outlets by net sales last month"), model, values=app.client._values
    )[0]
    assert m.entry_id == "top_outlets_net_sales" and m.score >= 0.92 and m.unresolved == ()
    node = m.document.nodes["n1"]
    assert node.limit == 3 and node.time.range.offset == -1
    m2 = lib(app).match(
        "acme", nq(app, "swiggy orders last week"), model, values=app.client._values
    )[0]
    assert (
        m2.entry_id == "orders_for_channel"
        and m2.document.nodes["n1"].filters[0].values[0].value == "SWG"
    )
    m3 = lib(app).match(
        "acme", nq(app, "best stores by net sales"), model, values=app.client._values
    )[0]
    assert m3.unresolved == ("time",) and m3.document is None  # V02: refuse unresolved slots


def test_hard_negative_same_words_different_metric(app: Any) -> None:
    load(app, ENTRY)
    model = app.client._model(app.ceo)
    m = lib(app).match("acme", nq(app, "top 3 outlets by gross sales last month"), model)[0]
    assert m.score < 0.92  # V03: never used directly


def test_router_uses_verified_query_and_answer_matches_semantic(app: Any) -> None:
    load(app, ENTRY)
    via_vql = app.ask("best 3 stores by net sales last month")
    assert via_vql.route == "verified_query" and via_vql.status == "answered"
    plain = app.ask("top 3 outlets by net sales last month")
    assert plain.data.rows == via_vql.data.rows


def test_version_bump_quarantines(app: Any, rst_yaml: str) -> None:
    load(app, ENTRY)
    doc = yaml.safe_load(rst_yaml)
    for m in doc["metrics"]:
        if m["id"] == "net_sales":
            m["version"] = 2
    bumped = load_model_text(yaml.safe_dump(doc))
    assert lib(app).refresh_status("acme", bumped) == ["top_outlets_net_sales"]
    assert lib(app).match("acme", nq(app, "top 3 outlets by net sales last month"), bumped) == []


def test_tenant_scoping_and_shared_publish(app: Any) -> None:
    load(app, ENTRY)
    model = app.client._model(app.ceo)
    assert lib(app).match("globex", nq(app, "top 3 outlets by net sales last month"), model) == []
    lib(app).load_approved("acme", [CHANNEL], model, loaded_by="gov", shared=True)
    assert (
        lib(app).match("globex", nq(app, "swiggy orders last week"), model, values=None)[0].entry_id
        == "orders_for_channel"
    )


def test_promotion_needs_four_eyes(app: Any) -> None:
    model = app.client._model(app.ceo)
    proposal = {**ENTRY, "id": "proposed_one", "approved_at": None}
    app.client.propose_verified_query(app.gov, proposal)
    assert (
        lib(app).match("acme", nq(app, "top 3 outlets by net sales last month"), model) == []
    )  # not served
    with pytest.raises(VQLError, match="four-eyes"):
        app.client.approve_verified_query(app.gov, "proposed_one")
    with pytest.raises(AuthError):
        app.client.approve_verified_query(app.ceo, "proposed_one")
    reviewer = app.ctx("reviewer", "governance")
    app.client.approve_verified_query(reviewer, "proposed_one")
    assert (
        lib(app).match("acme", nq(app, "top 3 outlets by net sales last month"), model)[0].entry_id
        == "proposed_one"
    )


def test_exemplar_selection_respects_budget(app: Any) -> None:
    load(app, ENTRY, CHANNEL)
    model = app.client._model(app.ceo)
    matches = lib(app).match(
        "acme", nq(app, "top 3 outlets by net sales last month"), model, limit=5
    )
    chosen = lib(app).select_exemplars(matches, k=5, max_tokens=1500)
    assert 1 <= len(chosen) <= 5
    assert lib(app).select_exemplars(matches, max_tokens=10) == []
