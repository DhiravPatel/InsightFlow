"""Feedback-to-fix loop (IF-SYS-118-V01..V04, ACC-M18, SEC2-14)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from insightflow import UserContext
from insightflow.errors import AuthError, RequestError
from insightflow.improve import corpus, fixes


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Any]:
    """A fresh RST environment per test: fixes change the live model."""
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path / "env")
    yield e
    e.close()


def gov(env: Any, user: str = "governance") -> UserContext:
    return UserContext(
        tenant_id=env.certifier().tenant_id,
        user_id=user,
        roles=("governance",),
        timezone="Asia/Kolkata",
    )


def principal(env: Any, persona: str) -> dict[str, Any]:
    p = env.pack.meta["principals"][persona]
    return {
        "tenant_id": env.certifier().tenant_id,
        "user_id": p["user"],
        "roles": p["roles"],
        "timezone": "Asia/Kolkata",
    }


def case(env: Any, question: str, persona: str = "vp", **expect: Any) -> dict[str, Any]:
    return {"question": question, "principal": principal(env, persona), "expect": expect}


# -- V01 capture --------------------------------------------------------------------------------


def test_feedback_is_linked_to_the_answer_provenance(env: Any) -> None:
    vp = env.principal("vp")
    r = env.client.ask("net sales by outlet last month", vp, now=env.now)
    env.client.record_feedback(
        vp,
        r.request_id,
        "down",
        reason="wrong_scope",
        comment="only south",
        corrected="I meant south stores only",
    )
    row = next(f for f in env.client.feedback(gov(env)) if f["request_id"] == r.request_id)
    assert row["question"] == "net sales by outlet last month"
    assert row["route"] == "semantic" and row["metric_ids"] == ["net_sales"]
    assert row["ir_shape"] == "MetricQuery(m1,d1,f0)" and row["ir_hash"] == r.provenance.ir_hash
    assert row["corrected"] == "I meant south stores only"
    with pytest.raises(RequestError):
        env.client.record_feedback(vp, r.request_id, "up", corrected="x" * 501)


# -- V02 triage ---------------------------------------------------------------------------------


def test_triage_clusters_by_shape_metric_and_reason(env: Any) -> None:
    for persona in ("vp", "founder", "finance"):
        ctx = env.principal(persona)
        r = env.client.ask("net sales last month", ctx, now=env.now)
        env.client.record_feedback(ctx, r.request_id, "down", reason="wrong_metric")
    ctx = env.principal("vp")
    r = env.client.ask("orders by outlet last month", ctx, now=env.now)
    env.client.record_feedback(ctx, r.request_id, "down", reason="wrong_period")
    r = env.client.ask("covers last month", ctx, now=env.now)
    env.client.record_feedback(ctx, r.request_id, "up")
    clusters = env.client.feedback_triage(gov(env))
    assert [(c["metric_ids"], c["reason"], c["count"], c["users"]) for c in clusters] == [
        (["net_sales"], "wrong_metric", 3, 3),
        (["orders"], "wrong_period", 1, 1),
    ]
    assert clusters[0]["ir_shape"] == "MetricQuery(m1,d0,f0)" and len(clusters[0]["examples"]) == 3
    with pytest.raises(AuthError):
        env.client.feedback_triage(env.principal("vp"))  # governance only


# -- V03 fix types + SEC2-14 ----------------------------------------------------------------------


def test_proposals_are_validated_and_governed(env: Any) -> None:
    g = gov(env)
    good_case = case(env, "takings last month", metric_ids=["net_sales"])
    with pytest.raises(AuthError):
        fixes.propose(
            env.client,
            env.principal("vp"),
            "synonym",
            {"target_kind": "metric", "target_id": "net_sales", "term": "takings"},
            good_case,
        )
    with pytest.raises(RequestError, match="unknown metric"):
        fixes.propose(
            env.client,
            g,
            "synonym",
            {"target_kind": "metric", "target_id": "nope", "term": "takings"},
            good_case,
        )
    with pytest.raises(RequestError, match="clarification_rule"):
        fixes.propose(
            env.client,
            g,
            "synonym",
            {"target_kind": "metric", "target_id": "gross_sales", "term": "revenue"},
            good_case,
        )  # SM-02
    with pytest.raises(RequestError, match="changes must be"):
        fixes.propose(
            env.client,
            g,
            "metric_version",
            {"metric_id": "net_sales", "changes": {"owner": "me"}},
            good_case,
        )
    with pytest.raises(RequestError, match="kind must be"):
        fixes.propose(env.client, g, "delete_metric", {}, good_case)
    with pytest.raises(Exception, match="question"):
        fixes.propose(
            env.client,
            g,
            "clarification_rule",
            {"term": "x", "options": ["net_sales", "gross_sales"]},
            {"principal": principal(env, "vp")},
        )


def test_four_eyes(env: Any) -> None:
    fix = fixes.propose(
        env.client,
        gov(env),
        "synonym",
        {"target_kind": "metric", "target_id": "net_sales", "term": "takings"},
        case(env, "takings last month", metric_ids=["net_sales"]),
    )
    with pytest.raises(RequestError) as exc:
        fixes.approve(env.client, gov(env), fix["fix_id"], now=env.now)
    assert exc.value.code == "IF-REQUEST-FOUR-EYES"
    assert env.client.store().fixes(env.certifier().tenant_id)[0]["status"] == "proposed"


def test_synonym_fix_end_to_end(env: Any) -> None:
    vp = env.principal("vp")
    before = env.client.ask("takings last month", vp, now=env.now)
    assert before.status != "answered" or "net_sales" not in [k.metric_id for k in before.kpis]
    env.client.record_feedback(
        vp, before.request_id, "down", reason="wrong_metric", corrected="takings means net sales"
    )
    fix = fixes.propose(env.client, gov(env, "owner_a"), "synonym", {"target_kind": "metric", "target_id": "net_sales", "term": "takings"}, case(env, "takings last month", metric_ids=["net_sales"]), request_ids=(before.request_id,))  # fmt: skip
    done = fixes.approve(env.client, gov(env, "owner_b"), fix["fix_id"], now=env.now)
    assert (
        done["status"] == "active" and done["replay"]["ok"] and done["replay"]["regressions"] == []
    )
    assert done["replay"]["fix_case"]["passed"] is True
    after = env.client.ask("takings last month", vp, now=env.now)
    assert after.status == "answered" and [k.metric_id for k in after.kpis] == ["net_sales"]
    assert (
        after.kpis[0].value == env.client.ask("net sales last month", vp, now=env.now).kpis[0].value
    )
    t = env.certifier().tenant_id
    assert [c["status"] for c in env.client.store().cases(t)] == [
        "active"
    ]  # the fix's case joins the corpus
    fb = next(f for f in env.client.feedback(gov(env)) if f["request_id"] == before.request_id)
    assert fb["triaged_fix"] == fix["fix_id"]
    actions = [e["action"] for e in env.client.audit_events(gov(env), 50)]
    assert "fix.propose" in actions and "fix.approve" in actions
    # The owner's YAML is untouched; the fix is an overlay that survives a reload.
    assert "takings" not in (env.workdir / "model.yaml").read_text()
    env.client.reload_semantic_model(gov(env))
    assert env.client.ask("takings last month", vp, now=env.now).status == "answered"


# -- V04 regression guard -----------------------------------------------------------------------


def test_a_fix_that_breaks_the_corpus_is_blocked(env: Any) -> None:
    # The analyst has no persona default, so an ambiguous term must be clarified (P-04).
    added = corpus.add(
        env.client,
        gov(env),
        [case(env, "net revenue last month", "analyst", metric_ids=["net_sales"])],
        now=env.now,
    )
    assert added[0]["status"] == "active"
    bad = fixes.propose(env.client, gov(env, "owner_a"), "clarification_rule", {"term": "net revenue", "options": ["net_sales", "gross_sales"]}, case(env, "net revenue last month", "analyst", status=["needs_clarification"]))  # fmt: skip
    done = fixes.approve(env.client, gov(env, "owner_b"), bad["fix_id"], now=env.now)
    assert done["status"] == "blocked" and done["replay"]["fix_case"]["passed"] is True
    assert done["replay"]["regressions"] == [added[0]["case_id"]]
    # Nothing changed live: the question is still answered, not clarified.
    assert (
        env.client.ask("net revenue last month", env.principal("analyst"), now=env.now).status
        == "answered"
    )
    with pytest.raises(RequestError):
        fixes.approve(
            env.client, gov(env, "owner_c"), bad["fix_id"], now=env.now
        )  # blocked stays blocked
    assert fixes.reject(env.client, gov(env, "owner_c"), bad["fix_id"])["status"] == "rejected"


def test_clarification_rule_fix_makes_the_engine_ask(env: Any) -> None:
    fix = fixes.propose(env.client, gov(env, "owner_a"), "clarification_rule", {"term": "net revenue", "options": ["net_sales", "gross_sales"]}, case(env, "net revenue last month", "analyst", status=["needs_clarification"]))  # fmt: skip
    assert (
        fixes.approve(env.client, gov(env, "owner_b"), fix["fix_id"], now=env.now)["status"]
        == "active"
    )
    r = env.client.ask("net revenue last month", env.principal("analyst"), now=env.now)
    assert r.status == "needs_clarification"
    assert {o["value"] for o in r.clarification.options} == {"net_sales", "gross_sales"}
    with pytest.raises(RequestError, match="two metric options"):
        fixes.propose(
            env.client,
            gov(env),
            "clarification_rule",
            {"term": "x", "options": ["net_sales"]},
            case(env, "x"),
        )


def test_a_fix_whose_own_case_fails_is_blocked(env: Any) -> None:
    fix = fixes.propose(env.client, gov(env, "owner_a"), "synonym", {"target_kind": "metric", "target_id": "orders", "term": "takings"}, case(env, "takings last month", metric_ids=["net_sales"]))  # fmt: skip
    done = fixes.approve(env.client, gov(env, "owner_b"), fix["fix_id"], now=env.now)
    assert done["status"] == "blocked" and done["replay"]["fix_case"]["passed"] is False


def test_metric_version_fix_bumps_the_version_and_needs_recertification(env: Any) -> None:
    vp = env.principal("vp")
    fix = fixes.propose(env.client, gov(env, "owner_a"), "metric_version", {"metric_id": "covers", "changes": {"description": "Guests served (settled dine-in bills)."}}, case(env, "covers last month", metric_ids=["covers"]))  # fmt: skip
    assert fix["payload"]["version"] == 2
    done = fixes.approve(env.client, gov(env, "owner_b"), fix["fix_id"], now=env.now)
    assert done["status"] == "active" and all(g["passed"] for g in done["replay"]["golden_tests"])
    m = env.client.semantic_model(gov(env)).model.metric("covers")
    assert m.version == 2 and m.description.startswith("Guests served")
    assert (
        env.client.ask("covers last month", vp, now=env.now).certified is False
    )  # v2 not yet certified
    assert all(o.passed for o in env.client.run_golden_tests(gov(env), "pos", ["covers"]))
    env.client.certify(gov(env), "covers", note="re-certified after fix")
    assert env.client.ask("covers last month", vp, now=env.now).certified is True


def test_metric_version_fix_with_a_wrong_definition_is_blocked_by_golden_tests(env: Any) -> None:
    fix = fixes.propose(env.client, gov(env, "owner_a"), "metric_version", {"metric_id": "net_sales", "changes": {"expression": "bills.sub_total"}}, case(env, "net sales last month", metric_ids=["net_sales"]))  # fmt: skip
    done = fixes.approve(env.client, gov(env, "owner_b"), fix["fix_id"], now=env.now)
    assert done["status"] == "blocked"
    assert any(not g["passed"] for g in done["replay"]["golden_tests"])
    assert env.client.semantic_model(gov(env)).model.metric("net_sales").version == 1


def test_value_alias_and_verified_query_fixes(env: Any) -> None:
    vp = env.principal("vp")
    alias = fixes.propose(env.client, gov(env, "owner_a"), "value_alias", {"dimension": "outlet", "alias": "kora", "value": "Koramangala"}, case(env, "net sales for kora last month", metric_ids=["net_sales"], answer_contains="Koramangala"))  # fmt: skip
    assert (
        fixes.approve(env.client, gov(env, "owner_b"), alias["fix_id"], now=env.now)["status"]
        == "active"
    )
    assert "Koramangala" in env.client.ask("net sales for kora last month", vp, now=env.now).answer
    entry = {  # member words are masked by the value index, so the channel is a value slot
        "id": "channel_sales",
        "canonical": "{channel} sales {time}",
        "paraphrases": ["{channel} revenue {time}"],
        "ir": {"root": "n1", "nodes": {"n1": {"node": "MetricQuery", "metrics": ["net_sales"], "filters": [{"field": {"kind": "dimension", "id": "channel"}, "op": "eq", "values": ["{{channel}}"]}], "time": {"range": "{{time}}"}}}},
        "slots": {"channel": {"type": "value", "dimension": "channel"}, "time": {"type": "time"}},
        "metric_versions": {"net_sales": 1},
    }  # fmt: skip
    vq = fixes.propose(env.client, gov(env, "owner_a"), "verified_query", {"entry": entry}, case(env, "takeaway sales last month", "analyst", route=["verified_query"], metric_ids=["net_sales"]))  # fmt: skip
    done = fixes.approve(env.client, gov(env, "owner_b"), vq["fix_id"], now=env.now)
    assert done["status"] == "active", done["replay"]
    analyst = env.principal("analyst")  # was asked to clarify "sales" before the fix
    assert env.client.ask("takeaway sales last month", analyst, now=env.now).route in (
        "verified_query",
        "cache",
    )


def test_corpus_only_accepts_cases_that_pass_now(env: Any) -> None:
    out = corpus.add(env.client, gov(env), [
        case(env, "net sales last month", metric_ids=["net_sales"]),
        case(env, "net sales last month", metric_ids=["orders"]),
    ], now=env.now)  # fmt: skip
    assert [o["status"] for o in out] == ["active", "candidate"]
    assert "metrics" in out[1]["detail"]
