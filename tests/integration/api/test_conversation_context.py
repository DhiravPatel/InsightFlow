"""M27 conversation context (IF-SYS-030) and conversation state (IF-SYS-031).

* Follow-ups ("compare it with last month", "why?", "show it monthly", "same for X", Hinglish)
  give the same answer as the equivalent standalone question (`conversations.yaml`).
* State is local SQLite when `privacy.persist_conversations` is on: it survives a restart and
  is shared by two clients on one catalog (sidecar workers); it is bound to tenant, user,
  policy and semantic-model version, expires, is capped, and can be forgotten.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow import InsightFlow, UserContext
from insightflow.api.conversation import PersistentConversationStore
from insightflow.catalog.store import MetadataStore
from insightflow.cli.main import main
from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import MetricQuery, RelativeRange, TimeSpec


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path_factory.mktemp("conv") / "env")
    yield e
    e.close()


def ask(client: InsightFlow, env: Any, q: str, cid: str, persona: str = "vp") -> Any:
    return client.ask(q, env.principal(persona), now=env.now, conversation_id=cid)


def test_the_follow_up_corpus_matches_standalone_answers(env: Any) -> None:
    from insightflow.eval.runner import run_conversations

    res = run_conversations(env)
    assert len(res) == 28 and {r["language"] for r in res} == {"en", "hinglish"}
    assert [r for r in res if not r["ok"]] == []


def test_state_survives_a_restart_and_is_shared_by_two_clients(env: Any) -> None:
    cfg = env.workdir / "insightflow.yaml"
    a = InsightFlow.from_config(cfg).open()
    try:
        assert ask(a, env, "net sales by outlet last month", "restart").status == "answered"
    finally:
        a.close()
    b = InsightFlow.from_config(cfg).open()  # a new process would see the same catalog.db
    c = InsightFlow.from_config(cfg).open()  # a second sidecar worker at the same time
    try:
        r = ask(b, env, "only the top 2", "restart")
        assert r.status == "answered" and len(r.data.rows) == 2
        assert any("follow-up" in x for x in r.assumptions)
        r2 = ask(c, env, "and orders?", "restart")  # continues b's turn
        assert r2.status == "answered" and len(r2.data.rows) == 2
    finally:
        b.close()
        c.close()


def test_memory_only_when_persistence_is_off(env: Any, tmp_path: Path) -> None:
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    doc["insightflow"]["privacy"] = {
        **doc["insightflow"].get("privacy", {}),
        "persist_conversations": False,
    }
    doc["insightflow"]["metadata"]["path"] = str(tmp_path / "c.db")
    env.client.backup(tmp_path / "c.db")
    (tmp_path / "m.yaml").write_text(yaml.safe_dump(doc))
    a = InsightFlow.from_config(tmp_path / "m.yaml").open()
    try:
        ask(a, env, "net sales by outlet last month", "mem")
        assert ask(a, env, "only the top 2", "mem").status == "answered"
    finally:
        a.close()
    rows = (
        MetadataStore(tmp_path / "c.db")
        .open()
        .query("SELECT count(*) FROM conversation_turns WHERE conversation_id = 'mem'")
    )
    assert rows[0][0] == 0  # nothing written to disk
    b = InsightFlow.from_config(tmp_path / "m.yaml").open()
    try:  # memory state is gone after a restart: "only the top 2" alone is not a question
        assert ask(b, env, "only the top 2", "mem").status != "answered"
    finally:
        b.close()


def test_nothing_but_the_ir_is_stored(env: Any) -> None:
    ask(env.client, env, "net sales for Koramangala last month", "what-is-kept")
    rows = env.client.store().query(
        "SELECT * FROM conversation_turns WHERE conversation_id = 'what-is-kept'"
    )
    assert len(rows) == 1
    body = " ".join(str(x) for x in rows[0])
    assert "net sales for" not in body.lower()  # no question text
    assert "14890" not in body and "14,890" not in body  # no result values
    json.loads(rows[0][5])  # the IR, as JSON


def _doc() -> IRDocument:
    return IRDocument(root="n1", nodes={"n1": MetricQuery(
        metrics=("net_sales",), time=TimeSpec(range=RelativeRange(unit="month", offset=-1)))})  # fmt: skip


def _store(tmp_path: Path) -> MetadataStore:
    store = MetadataStore(tmp_path / "s.db").open()
    store.migrate()
    return store


def test_binding_expiry_caps_and_forgetting(tmp_path: Path) -> None:
    clock = [1_000_000.0]
    s = PersistentConversationStore(_store(tmp_path), ttl_s=60, max_per_user=3, max_total=5,
                                    clock=lambda: clock[0])  # fmt: skip
    s.put("t", "u", "c1", _doc(), "fp1", "m:1")
    assert s.get("t", "u", "c1", "fp1", "m:1") is not None
    assert s.get("t", "u", "c1", "fp2", "m:1") is None  # policy changed
    assert s.get("t", "u", "c1", "fp1", "m:2") is None  # model version changed
    assert s.get("t", "x", "c1", "fp1", "m:1") is None  # another user
    assert s.get("other", "u", "c1", "fp1", "m:1") is None  # another tenant
    clock[0] += 61
    assert s.get("t", "u", "c1", "fp1", "m:1") is None  # expired, and removed
    for i in range(5):
        clock[0] += 1
        s.put("t", "u", f"k{i}", _doc(), "fp1", "m:1")
    kept = [c for c in ("k0", "k1", "k2", "k3", "k4") if s.get("t", "u", c, "fp1", "m:1")]
    assert kept == ["k2", "k3", "k4"]  # max_per_user keeps the newest 3
    for i in range(4):
        clock[0] += 1
        s.put("t", "v", f"v{i}", _doc(), "fp1", "m:1")
    assert s.count("t") <= 5  # max_total
    assert s.forget("t", "v") >= 1 and s.count("t") <= 3
    clock[0] += 120
    assert s.purge() >= 1 and s.count("t") == 0


def test_a_tampered_row_is_dropped_not_used(tmp_path: Path) -> None:
    store = _store(tmp_path)
    s = PersistentConversationStore(store)
    s.put("t", "w", "bad", _doc(), "fp", "m:1")
    with store.transaction() as con:
        con.execute(
            "UPDATE conversation_turns SET ir_json = '{\"root\": \"x\"}' WHERE user_id = 'w'"
        )
    assert s.get("t", "w", "bad", "fp", "m:1") is None
    assert s.count("t") == 0


def test_users_forget_their_own_conversations_only(env: Any) -> None:
    vp, mgr = env.principal("vp"), env.principal("manager")
    env.client.ask("net sales last month", vp, now=env.now, conversation_id="mine")
    env.client.ask("net sales last month", mgr, now=env.now, conversation_id="mine")
    assert env.client.forget_conversations(vp, "mine") == 1
    # "only the top 2" stands only as a follow-up: forgotten for the VP, kept for the manager
    env.client.ask("net sales by outlet last month", mgr, now=env.now, conversation_id="mine")
    assert (
        env.client.ask("only the top 2", vp, now=env.now, conversation_id="mine").status
        != "answered"
    )
    assert (
        env.client.ask("only the top 2", mgr, now=env.now, conversation_id="mine").status
        == "answered"
    )
    events = env.client.audit_events(env.certifier())
    assert any(e["action"] == "conversation.forget" for e in events)


def test_purge_job_from_the_cli(env: Any, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(["run-job", "purge-conversations", "--config", str(env.workdir / "insightflow.yaml")])
        == 0
    )
    assert "expired conversations removed" in capsys.readouterr().out


def test_why_follow_up_never_swallows_a_question_of_its_own(env: Any) -> None:
    ask(env.client, env, "net sales last month", "why-guard")
    r = ask(env.client, env, "why do customers prefer blue?", "why-guard")
    assert r.status == "abstained" and r.route == "abstain"
    ask(env.client, env, "net sales last month", "why-guard")
    r = ask(env.client, env, "why did it drop?", "why-guard")
    assert r.route == "agentic" and r.status == "answered"


def test_a_complete_question_resets_the_thread(env: Any) -> None:
    ask(env.client, env, "net sales by outlet last month", "reset")
    r = ask(env.client, env, "orders by channel this week", "reset")
    assert r.status == "answered" and "channel" in r.data.columns[0].lower()
    assert not any("follow-up" in x for x in r.assumptions)


def test_another_principal_cannot_continue_a_conversation(env: Any) -> None:
    vp = env.principal("vp")
    other = UserContext(tenant_id=vp.tenant_id, user_id="someone.else", roles=vp.roles,
                        timezone=vp.timezone)  # fmt: skip
    env.client.ask("net sales by outlet last month", vp, now=env.now, conversation_id="shared-id")
    r = env.client.ask("only the top 2", other, now=env.now, conversation_id="shared-id")
    assert r.status != "answered"
