"""Drift replay (ACC-M19, IF-SYS-111-V04) and schema-change impact (ACC-M20)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from insightflow import UserContext
from insightflow.improve import corpus, drift
from insightflow.improve.replay import Outcome


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path / "env")
    yield e
    e.close()


def gov(env: Any) -> UserContext:
    return UserContext(
        tenant_id=env.certifier().tenant_id, user_id="governance", roles=("governance",)
    )


def principal(env: Any, persona: str) -> dict[str, Any]:
    p = env.pack.meta["principals"][persona]
    return {
        "tenant_id": env.certifier().tenant_id,
        "user_id": p["user"],
        "roles": p["roles"],
        "timezone": "Asia/Kolkata",
    }


def o(cid: str, passed: bool, score: float, confident: bool = False) -> Outcome:
    return Outcome(cid, passed, confident, score, "semantic", "answered", "" if passed else "x")


LIMITS = {"max_drop_pts": 0.5, "ece_limit": 0.05, "min_cases_for_ece": 20}


def test_synthetic_drift_fires_every_alert() -> None:
    prev = {"accuracy": 1.0, "confident_wrong": []}
    healthy = [o(f"c{i}", True, 0.95) for i in range(20)]
    report = drift.assess(healthy, prev, **LIMITS)
    assert report["alerts"] == [] and report["ece"] == pytest.approx(0.05)
    degraded = [
        o(f"c{i}", i >= 3, 0.95, confident=True) for i in range(20)
    ]  # 3 now wrong, confidently
    report = drift.assess(degraded, prev, **LIMITS)
    kinds = {a["kind"]: a for a in report["alerts"]}
    assert kinds["regression"]["drop_pts"] == 15.0
    assert kinds["confident_wrong"]["cases"] == ["c0", "c1", "c2"]
    assert kinds["calibration_drift"]["ece"] > 0.05
    # A drop within tolerance and an already-known confident-wrong case raise nothing.
    small = drift.assess(
        [o("a", True, 0.5), o("b", True, 0.5)], {"accuracy": 1.0, "confident_wrong": []}, **LIMITS
    )
    assert small["alerts"] == [] and small["ece"] is None  # too few cases for ECE
    known = drift.assess(
        [o("a", False, 0.9, confident=True)], {"accuracy": 0.0, "confident_wrong": ["a"]}, **LIMITS
    )
    assert known["alerts"] == []


def test_replay_runs_in_a_sandbox_and_is_recorded(env: Any) -> None:
    cases = [
        {
            "question": "net sales last month",
            "principal": principal(env, "vp"),
            "expect": {"metric_ids": ["net_sales"]},
        },
        {
            "question": "orders by outlet last month",
            "principal": principal(env, "manager"),
            "expect": {"dimensions": ["outlet"]},
        },
    ]
    assert [c["status"] for c in corpus.add(env.client, gov(env), cases, now=env.now)] == [
        "active",
        "active",
    ]
    before_cache = env.client.ask("net sales last month", env.principal("vp"), now=env.now).route
    first = drift.run(env.client, gov(env), now=env.now)
    assert first["cases"] == 2 and first["accuracy"] == 1.0 and first["alerts"] == []
    second = drift.run(env.client, gov(env), now=env.now)
    assert second["alerts"] == []
    runs = env.client.store().replays(env.certifier().tenant_id, "drift", 5)
    assert len(runs) == 2
    assert any(e["action"] == "drift.replay" for e in env.client.audit_events(gov(env), 20))
    # The sandbox left the live answer cache alone.
    assert env.client.ask("net sales last month", env.principal("vp"), now=env.now).route in (
        before_cache,
        "cache",
    )


def test_drift_detects_a_real_regression(env: Any) -> None:
    corpus.add(
        env.client,
        gov(env),
        [
            {
                "question": "covers last month",
                "principal": principal(env, "vp"),
                "expect": {"certified": True},
            }
        ],
        now=env.now,
    )
    assert drift.run(env.client, gov(env), now=env.now)["alerts"] == []
    # Certification revoked behind the corpus's back (e.g. a schema change quarantined it).
    env.client.store().quarantine(env.certifier().tenant_id, "metric", "covers", "test")
    report = drift.run(env.client, gov(env), now=env.now)
    assert [a["kind"] for a in report["alerts"]] == ["regression"] and report["alerts"][0][
        "drop_pts"
    ] == 100.0


def test_schema_change_quarantines_affected_items_until_revalidated(env: Any) -> None:
    g = gov(env)
    t = env.certifier().tenant_id
    corpus.add(env.client, g, [
        {"question": "net sales last month", "principal": principal(env, "vp"), "expect": {"metric_ids": ["net_sales"]}},
        {"question": "covers last month", "principal": principal(env, "vp"), "expect": {"metric_ids": ["covers"]}},
    ], now=env.now)  # fmt: skip
    vp = env.principal("vp")
    assert env.client.ask("net sales last month", vp, now=env.now).certified is True
    con = sqlite3.connect(env.sqlite_path)
    con.execute("ALTER TABLE bills DROP COLUMN discount_amount")  # net_sales reads it
    con.commit()
    con.close()
    res = env.client.discover(g, "pos")
    impact = res.impact
    assert impact is not None and impact["changed"]
    assert impact["diff"]["removed_columns"] == ["bills.discount_amount"]
    assert (
        "net_sales" in impact["metrics"] and "aov" in impact["metrics"]
    )  # aov is built on net_sales
    assert "covers" not in impact["metrics"]
    assert impact["reasons"]["aov"].startswith("built on affected metric")
    q = env.client.store().quarantined(t)
    assert ("metric", "net_sales") in q and ("case", impact["cases"][0]) in q
    assert len(impact["cases"]) == 1
    statuses = {c["question"]: c["status"] for c in env.client.store().cases(t)}
    assert statuses == {"net sales last month": "quarantined", "covers last month": "active"}
    # Answers that use the metric are no longer certified; untouched metrics still are.
    assert env.client.ask("net sales last month", vp, now=env.now).certified is False
    assert env.client.ask("covers last month", vp, now=env.now).certified is True
    # Re-validation needs passing golden tests; with the column gone they fail, so it stays.
    assert not all(o.passed for o in env.client.run_golden_tests(g, "pos", ["net_sales"]))
    assert ("metric", "net_sales") in env.client.store().quarantined(t)


def test_no_impact_on_first_discovery_or_unchanged_schema(env: Any) -> None:
    res = env.client.discover(gov(env), "pos")
    assert res.created is False and res.impact is None
