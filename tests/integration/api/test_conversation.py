"""Follow-up questions (Part XIX P34, GC-*-0170..0172) and conversation-state isolation (v1 §31)."""

from __future__ import annotations

from typing import Any

import pytest

from insightflow.api.conversation import ConversationError, ConversationStore
from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import MetricQuery


def ask(env: Any, q: str, persona: str = "manager", cid: str | None = "c1") -> Any:
    return env.client.ask(q, env.principal(persona), now=env.now, conversation_id=cid)


def same(env: Any, a: Any, q: str, persona: str = "manager") -> None:
    ref = ask(env, q, persona, cid=None)
    assert a.kpis[0].value == ref.kpis[0].value if ref.kpis else a.data.rows == ref.data.rows


def test_time_slot_replacement(rst_pack_env: Any) -> None:
    ask(rst_pack_env, "Net sales this month", cid="t1")
    r = ask(rst_pack_env, "and last month?", cid="t1")
    assert (r.status, r.route) == ("answered", "semantic")
    assert any("follow-up" in a and "changed time" in a for a in r.assumptions)
    same(rst_pack_env, r, "Net sales last month")


def test_limit_and_metric_replacement(rst_pack_env: Any) -> None:
    ask(rst_pack_env, "Net sales by outlet last month", cid="t2")
    r = ask(rst_pack_env, "only the top 1", cid="t2")
    assert r.status == "answered" and len(r.data.rows) == 1
    same(rst_pack_env, r, "top 1 outlet by net sales last month")
    ask(rst_pack_env, "pichle mahine net revenue", cid="t3")
    r = ask(rst_pack_env, "aur bills?", cid="t3")
    assert r.kpis[0].metric_id == "orders"
    same(rst_pack_env, r, "orders last month")


def test_complete_questions_are_never_rewritten(rst_pack_env: Any) -> None:
    ask(rst_pack_env, "Net sales by outlet last month", cid="t4")
    r = ask(rst_pack_env, "orders by city last week", cid="t4")
    assert not any("follow-up" in a for a in r.assumptions)
    same(rst_pack_env, r, "orders by city last week")
    r = ask(rst_pack_env, "and last month?", cid="unknown")  # nothing to follow
    assert r.status == "abstained"


@pytest.mark.security
def test_state_is_scoped_to_tenant_user_and_policy(rst_pack_env: Any) -> None:
    ask(rst_pack_env, "Net sales this month", persona="vp", cid="shared")
    r = ask(rst_pack_env, "and last month?", persona="manager", cid="shared")
    assert r.status == "abstained"  # another user's conversation is invisible
    store = ConversationStore(max_conversations=2, ttl_s=60)
    doc = IRDocument(root="n1", nodes={"n1": MetricQuery(metrics=("net_sales",))})
    store.put("t", "u", "c", doc, "fp1")
    assert store.get("t", "u", "c", "fp1") is doc
    assert store.get("t", "u", "c", "fp2") is None  # permissions changed: start afresh
    assert store.get("t2", "u", "c", "fp1") is None and store.get("t", "u2", "c", "fp1") is None
    store.put("t", "u", "d", doc, "fp1")
    store.put("t", "u", "e", doc, "fp1")
    assert store.get("t", "u", "c", "fp1") is None  # bounded LRU
    for bad in ("", "x" * 129, "a b", "../etc"):
        with pytest.raises(ConversationError):
            store.check_id(bad)
    with pytest.raises(ConversationError):
        rst_pack_env.client.ask("orders", rst_pack_env.principal("vp"), conversation_id="a b")


def test_cache_hit_does_not_replay_another_questions_assumptions(rst_pack_env: Any) -> None:
    ask(rst_pack_env, "Net sales this week", cid="t5")
    ask(rst_pack_env, "and last month?", cid="t5")
    r = ask(rst_pack_env, "Net sales last month", cid=None)
    assert not any("follow-up" in a for a in r.assumptions)
