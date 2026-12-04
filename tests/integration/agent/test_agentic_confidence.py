"""M29 agentic confidence (ACC-M16) and honest decompositions (OH-07, ACC-M09).

HRP's people metrics are small-cell suppressed. A why-change answer must not read a hidden
value as zero, must prefer a breakdown that adds up to the measured change, and must say so
(and score lower) when none does. A clean answer elsewhere keeps the full raw score.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from insightflow.api.engines import AGENT_BASE


def _env(pack: str, tmp: pytest.TempPathFactory) -> Any:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    return build(load_pack(pack), tmp.mktemp(pack) / "env")


@pytest.fixture(scope="module")
def hrp(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    e = _env("hrp", tmp_path_factory)
    yield e
    e.close()


@pytest.fixture(scope="module")
def rst(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    e = _env("rst", tmp_path_factory)
    yield e
    e.close()


def _why(env: Any, q: str) -> Any:
    r = env.client.ask(q, env.principal("vp"), now=env.now)
    assert r.route == "agentic" and r.status in ("answered", "partial")
    return r


def _level1(r: Any) -> list[dict[str, Any]]:
    return [d for d in r.drivers if d.get("level") == 1]


def test_drivers_add_up_to_the_measured_change_despite_hidden_cells(hrp: Any) -> None:
    r = _why(hrp, "Why did exits rise last month?")
    drivers = _level1(r)
    # Department is fully suppressed in one month: the old answer said "Customer Support +5"
    # (a hidden August value read as 0) while exits fell by 1. Now a breakdown that adds up.
    assert sum(d["contribution"] for d in drivers) == pytest.approx(r.kpis[0].delta)
    assert drivers[0]["dimension"] != "department"
    assert r.confidence.score == pytest.approx(AGENT_BASE)  # nothing lowered it
    assert not any("hidden" in x for x in r.confidence.reasons)


def test_no_breakdown_reconciles_so_the_answer_says_so_and_scores_lower(hrp: Any) -> None:
    r = _why(hrp, "Why did attrition rate (annualized) rise last month?")
    reasons = " ".join(r.confidence.reasons)
    assert "does not reconcile" in reasons and "hidden for privacy" in reasons
    assert r.confidence.score < AGENT_BASE * 0.6
    assert r.confidence.band == "low"
    assert "does not add up to the measured change" in (r.narrative.full or "")
    assert any("does not reconcile" in x for x in r.limitations)


def test_a_clean_decomposition_keeps_the_full_score(rst: Any) -> None:
    r = _why(rst, "Why did net sales drop last month?")
    assert r.confidence.score == pytest.approx(AGENT_BASE)
    assert [x for x in r.confidence.reasons if not x.startswith("uncalibrated")] == [
        "template why_change"
    ]
    assert not any("reconcile" in x or "hidden" in x for x in r.limitations)
    assert "does not add up" not in (r.narrative.full or "")


def test_rows_without_a_member_are_not_named_as_a_breaching_entity(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Found by the M29 study (GC-RST-0157 on 42:small): bills with no captain recorded formed
    a NULL group, and the answer listed "None" as a captain who breached the limit, at full
    confidence. They are reported apart, as unattributed, with traced numbers."""
    import sqlite3

    env = _env("rst", tmp_path_factory)
    try:
        sept = (
            "select bill_id from bills where outlet_id = 1 "
            "and settled_at >= '2026-09-01' and settled_at < '2026-10-01'"
        )
        con = sqlite3.connect(env.sqlite_path)
        con.execute(f"update kots set is_void = 1 where bill_id in ({sept})")
        con.execute(f"update bills set captain_id = null where bill_id in ({sept})")
        con.commit()
        con.close()
        r = env.client.ask(
            "Which captain / waiter breached the voided KOT items limit in our policy last month?",
            env.principal("manager"),
            now=env.now,
        )
        assert (r.status, r.route) == ("answered", "agentic")
        # The rows stay in the table (with the cited threshold), but breach is null: a
        # first fix dropped them, and an answer whose only voids were unattributed lost its
        # threshold column (7:tiny, 1009:tiny).
        cols = list(r.data.columns)
        none_rows = [row for row in r.data.rows if row[0] is None]
        assert none_rows and all(row[-1] is None for row in none_rows)
        assert {row[cols.index("threshold")] for row in none_rows} == {1.0}
        assert r.narrative.short.startswith("No captain exceeded")
        assert "None" not in r.narrative.full
        assert "Not attributed:" in r.narrative.full  # kept by the claim checker
        assert "some rows have no captain recorded" in r.limitations
    finally:
        env.close()
