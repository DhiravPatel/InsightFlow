"""UI kit support on the client (M17, UI-01): suggestions, "how calculated", feedback."""

from __future__ import annotations

from typing import Any

import pytest

from insightflow import UserContext
from insightflow.errors import InsightFlowError, RequestError

PERSONAS = ("frontline", "team_lead", "manager", "vp", "founder", "finance", "analyst")
HASH = "b" * 64


def _entry(entry_id: str, dims: list[str], text: str) -> dict[str, Any]:
    return {
        "id": entry_id,
        "canonical": text,
        "paraphrases": [text + " please"],
        "ir": {
            "root": "n1",
            "nodes": {
                "n1": {
                    "node": "MetricQuery",
                    "metrics": ["net_sales"],
                    "dimensions": dims,
                    "time": {"range": "{{time}}"},
                }
            },
        },
        "slots": {"time": {"type": "time"}},
        "owner": "finance@example.invalid",
        "approved_at": "2026-11-01T00:00:00+00:00",
        "metric_versions": {"net_sales": 1},
        "test_result_hash": HASH,
    }


@pytest.fixture(scope="module")
def env(kit_env: Any) -> Any:
    gov = kit_env.certifier()
    model = kit_env.client._model(gov)
    kit_env.client._vql.load_approved(
        gov.tenant_id,
        [
            _entry("ui_net_sales_by_outlet", ["outlet"], "net sales by outlet {time}"),
            _entry("ui_net_sales_by_customer", ["customer_name"], "net sales by customer {time}"),
        ],
        model,
        loaded_by=gov.user_id,
    )
    return kit_env


def test_suggestions_are_policy_filtered_and_answerable(env: Any) -> None:
    client = env.client
    model = client._model(env.certifier())
    for persona in PERSONAS:
        ctx = env.principal(persona)
        decision = client._service.policy.decide(ctx, model, now=env.now)
        out = client.suggestions(ctx, now=env.now)
        assert out, persona
        for s in out:
            assert set(s["metric_ids"]) <= decision.metrics
            assert "{" not in s["text"]
        texts = [s["text"] for s in out]
        # customer_name is excluded for every persona except governance (RST policy).
        assert "Net sales by customer this month" not in texts
        assert "Net sales by outlet this month" in texts
        # Every KPI suggestion is a question the deterministic path actually answers.
        for s in out:
            r = client.ask(s["text"], ctx, now=env.now)
            assert r.status in ("answered", "partial"), (persona, s["text"], r.status, r.answer)


def test_governance_sees_entries_with_its_extra_dimension(env: Any) -> None:
    texts = [s["text"] for s in env.client.suggestions(env.certifier(), limit=20, now=env.now)]
    assert "Net sales by customer this month" in texts


def test_kpi_suggestions_follow_persona_defaults(env: Any) -> None:
    analyst = env.client.suggestions(env.principal("analyst"), limit=20, now=env.now)
    manager = env.client.suggestions(env.principal("manager"), limit=20, now=env.now)
    # net_sales lists every persona but analyst in persona_default (RST model).
    assert "Net sales this month" in [s["text"] for s in manager if s["kind"] == "kpi"]
    assert "Net sales this month" not in [s["text"] for s in analyst if s["kind"] == "kpi"]


def test_prefix_and_limits(env: Any) -> None:
    ctx = env.principal("manager")
    out = env.client.suggestions(ctx, prefix="outl", now=env.now)
    assert out and all("outl" in s["text"].lower() for s in out)
    assert env.client.suggestions(ctx, prefix="zzzz-nothing", now=env.now) == []
    assert len(env.client.suggestions(ctx, limit=1, now=env.now)) == 1
    with pytest.raises(RequestError):
        env.client.suggestions(ctx, prefix="x" * 201, now=env.now)
    with pytest.raises(RequestError):
        env.client.suggestions(ctx, limit=0, now=env.now)
    with pytest.raises(RequestError):
        env.client.suggestions(ctx, limit=21, now=env.now)


def test_no_grants_no_suggestions(env: Any) -> None:
    nobody = UserContext(tenant_id=env.certifier().tenant_id, user_id="intern", roles=("intern",))
    assert env.client.suggestions(nobody, now=env.now) == []


def test_how_calculated_is_owner_only_and_sql_free(env: Any) -> None:
    mgr = env.principal("manager")
    r = env.client.ask("net sales by outlet last month", mgr, now=env.now)
    assert r.status == "answered"
    how = env.client.how_calculated(mgr, r.request_id)
    assert how is not None and how["request_id"] == r.request_id
    assert how["steps"] and how["steps"][0].startswith("A. Calculate Net sales by outlet")
    assert [m["id"] for m in how["metrics"]] == ["net_sales"]
    text = " ".join(how["steps"]) + " ".join(m["definition"] for m in how["metrics"])
    assert "select" not in text.lower() and "." not in how["metrics"][0]["definition"]
    # Another principal of the same tenant cannot read it, and cannot tell it exists.
    assert env.client.how_calculated(env.principal("vp"), r.request_id) is None
    assert env.client.how_calculated(mgr, "0" * 32) is None


def test_how_calculated_after_cache_hit(env: Any) -> None:
    mgr = env.principal("manager")
    env.client.ask("orders last month", mgr, now=env.now)
    again = env.client.ask("orders last month", mgr, now=env.now)
    assert again.route == "cache"
    how = env.client.how_calculated(mgr, again.request_id)
    assert how is not None and "Orders" in how["steps"][0]


def test_rag_answer_how_calculated(env: Any) -> None:
    fl = env.principal("frontline")
    r = env.client.ask("How often should the cash drawer be counted?", fl, now=env.now)
    assert r.route == "rag" and r.status == "answered", (r.route, r.status, r.answer)
    how = env.client.how_calculated(fl, r.request_id)
    assert how is not None and "documents" in how["steps"][0] and how["metrics"] == []


def test_agentic_answer_how_calculated(env: Any) -> None:
    mgr = env.principal("manager")
    r = env.client.ask("What is the food cost limit in the kitchen SOP?", mgr, now=env.now)
    assert r.route == "agentic" and r.status == "answered", (r.route, r.status, r.answer)
    how = env.client.how_calculated(mgr, r.request_id)
    assert how is not None and "governed metric query" in how["steps"][0]


def test_feedback_recorded_without_comment_in_audit(env: Any) -> None:
    mgr = env.principal("manager")
    gov = env.certifier()
    r = env.client.ask("net sales last month", mgr, now=env.now)
    env.client.record_feedback(mgr, r.request_id, "down", reason="wrong_scope", comment=" mine ")
    env.client.record_feedback(mgr, r.request_id, "up")  # replaces the earlier rating
    rows = [f for f in env.client.feedback(gov) if f["request_id"] == r.request_id]
    assert len(rows) == 1 and rows[0]["rating"] == "up" and rows[0]["user_id"] == mgr.user_id
    events = [e for e in env.client.audit_events(gov, 50) if e["action"] == "feedback"]
    assert events and all("comment" not in e["payload"] for e in events)
    assert events[0]["request_id"] == r.request_id


def test_feedback_validation(env: Any) -> None:
    mgr = env.principal("manager")
    r = env.client.ask("net sales last month", mgr, now=env.now)
    with pytest.raises(RequestError):
        env.client.record_feedback(mgr, r.request_id, "meh")
    with pytest.raises(RequestError):
        env.client.record_feedback(mgr, r.request_id, "up", reason="because")
    with pytest.raises(RequestError):
        env.client.record_feedback(mgr, r.request_id, "up", comment="x" * 1001)
    with pytest.raises(RequestError):
        env.client.record_feedback(mgr, "not-an-id", "up")
    with pytest.raises(RequestError) as exc:
        env.client.record_feedback(env.principal("vp"), r.request_id, "up")
    assert exc.value.code == "IF-REQUEST-UNKNOWN"
    with pytest.raises(InsightFlowError):
        env.client.feedback(mgr)  # governance only


def test_feedback_erasure(env: Any) -> None:
    fl = env.principal("frontline")
    r = env.client.ask("net sales last month", fl, now=env.now)
    env.client.record_feedback(fl, r.request_id, "up", comment="great")
    store = env.client._require_open()
    assert store.erase_feedback(fl.tenant_id, fl.user_id) >= 1
    assert all(f["user_id"] != fl.user_id for f in env.client.feedback(env.certifier()))
