"""Router decision table R1-R13 and determinism (IF-SYS-099-V01/V02/V07, RT-01/02)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from insightflow.ir.document import single
from insightflow.ir.nodes import MetricQuery
from insightflow.router import compute_signals, decide
from insightflow.understand.parser import Clarification, Understanding

DOC = single(MetricQuery(metrics=("orders",)))


def understanding(**kw: Any) -> Understanding:
    u = Understanding(level=kw.pop("level", "L1"))
    u.metrics = kw.pop("metrics", ["orders"])
    u.metric_confidence = kw.pop("metric_confidence", 1.0)
    u.document = kw.pop("document", DOC)
    for k, v in kw.items():
        setattr(u, k, v)
    return u


def signals(u: Understanding, **kw: Any) -> Any:
    base = {"cache_hit": False, "vql_score": 0.0, "vql_filled": False, "sees_anything": True,
            "injection": False, "table_sql_enabled": False}  # fmt: skip
    base.update(kw)
    return compute_signals(u, **base)


CASES = [
    ("R1", understanding(), {"sees_anything": False}, "denied"),
    ("R1", understanding(metrics=[], ungranted_terms=["net_sales"]), {}, "denied"),
    ("R2", understanding(), {"injection": True}, "abstained"),
    ("R3", understanding(level="L0"), {}, "abstained"),
    ("R4", understanding(), {"cache_hit": True}, "answered"),
    ("R5", understanding(), {"vql_score": 0.95, "vql_filled": True}, "answered"),
    ("R6", understanding(clarification=Clarification("metric", "x", (("a", "a"), ("b", "b")))), {}, "needs_clarification"),
    ("R7", understanding(level="L6", cues={"why"}), {}, "unsupported"),
    ("R7", understanding(level="L7", cues={"on_track"}), {}, "unsupported"),
    ("R8", understanding(level="L8", cues={"doc"}), {}, "unsupported"),
    ("R9", understanding(level="L1", cues={"doc"}, metrics=[], metric_confidence=0), {}, "unsupported"),
    ("R10", understanding(), {}, "answered"),
    ("R11", understanding(metrics=[], metric_confidence=0, document=None), {"table_sql_enabled": True}, "unsupported"),
    ("R13", understanding(metrics=[], metric_confidence=0, document=None), {}, "abstained"),
    ("R13", understanding(unknown_terms=["zyxwq"]), {}, "abstained"),
]  # fmt: skip


@pytest.mark.parametrize(("rule", "u", "sig", "status"), CASES)
def test_rules_first_match_wins(
    rule: str, u: Understanding, sig: dict[str, Any], status: str
) -> None:
    s = signals(u, **sig)
    d = decide(u, s, vql_document=DOC if sig.get("vql_filled") else None)
    assert (d.rule, d.status) == (rule, status)
    assert set(s.as_dict()) == {"s_cache", "s_vql", "s_metric", "s_table", "s_doc", "s_multi",
                                "s_ambig", "s_scope", "injection", "level"}  # V01: all signals  # fmt: skip


def test_boundaries() -> None:
    u = understanding()
    assert decide(u, signals(u, vql_score=0.92, vql_filled=True), vql_document=DOC).rule == "R5"
    assert decide(u, signals(u, vql_score=0.9199, vql_filled=True), vql_document=DOC).rule == "R10"
    assert decide(u, signals(u, vql_score=0.99, vql_filled=False), vql_document=DOC).rule == "R10"
    low = understanding(metric_confidence=0.49)
    assert decide(low, signals(low)).rule == "R13"
    ok = understanding(metric_confidence=0.5)
    assert decide(ok, signals(ok)).rule == "R10"


def test_precedence_deny_beats_everything() -> None:
    u = understanding(level="L0")
    assert decide(u, signals(u, sees_anything=False, injection=True, cache_hit=True)).rule == "R1"
    assert decide(u, signals(u, injection=True)).rule == "R2"


def test_decision_records_alternatives_and_deciding_signal() -> None:
    u = understanding()
    d = decide(u, signals(u, vql_score=0.5, vql_filled=True), vql_document=DOC)
    assert d.deciding_signal == "s_metric"
    assert [a["route"] for a in d.alternatives] == ["cache", "verified_query"]


@given(st.booleans(), st.floats(0, 1), st.booleans(), st.booleans(), st.sampled_from(["L0", "L1", "L4", "L6", "L7"]),
       st.floats(0, 1))  # fmt: skip
def test_routing_is_deterministic(
    cache: bool, vql: float, filled: bool, inj: bool, level: str, mc: float
) -> None:
    u = understanding(level=level, metric_confidence=mc)
    s = signals(u, cache_hit=cache, vql_score=vql, vql_filled=filled, injection=inj)
    a, b = decide(u, s, vql_document=DOC), decide(replace(u), s, vql_document=DOC)
    assert (a.rule, a.route, a.status) == (b.rule, b.route, b.status)
