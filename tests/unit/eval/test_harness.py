"""Eval harness self-tests (EV-02..EV-07): IR building, scoring, regressions, reports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from insightflow.eval import report
from insightflow.eval.corpus import TIME_TOKENS, expected_document, fill, load_cases
from insightflow.eval.runner import out_of_fold, run, summarize
from insightflow.eval.scoring import Score, chart_ok, compare_slots, rows_equal, slots
from insightflow.ir.document import parse_document
from insightflow.packs import load_pack


@pytest.mark.parametrize("pack_id", ["rst", "rtl"])
def test_every_executable_case_builds_a_valid_reference_ir(pack_id: str) -> None:
    cases = load_cases(load_pack(pack_id).cases)
    built = 0
    for c in cases:
        for side in (c.expected, c.expected.get("base"), c.expected.get("other")):
            if isinstance(side, dict) and side.get("time"):
                assert side["time"] in TIME_TOKENS, (c.id, side["time"])
        if c.expected["node"] in ("MetricQuery", "Compare"):
            doc = expected_document(c, {"v1": "X"} if c.placeholders else {})
            assert doc is not None
            built += 1
    assert built >= 130


def test_placeholders_and_fill() -> None:
    c = next(c for c in load_cases(load_pack("rst").cases) if c.placeholders)
    dim, k = c.placeholders[0]
    text = fill(c.phrasings[0].text, {(dim, k): "Mains"})
    assert "{value:" not in text and "Mains" in text


def test_rows_equal_tolerance_order_and_nulls() -> None:
    assert rows_equal([["a", 1.0], ["b", None]], [["b", None], ["a", 1.0 + 1e-12]], ordered=False)
    assert not rows_equal([["a", 1.0], ["b", 2.0]], [["b", 2.0], ["a", 1.0]], ordered=True)
    assert not rows_equal([["a", 1.0]], [["a", 1.001]], ordered=False)
    assert not rows_equal([["a", 1.0]], [["a", 1.0], ["b", 1.0]], ordered=False)


def _mq(**kw: Any) -> Any:
    body = {"node": "MetricQuery", "metrics": ["net_sales"], **kw}
    return parse_document({"root": "n1", "nodes": {"n1": body}})


def test_slot_comparison() -> None:
    week = {"range": {"kind": "relative", "unit": "week", "offset": -1}}
    exp = slots(_mq(dimensions=["outlet"], time=week,
                    order=[{"field": {"kind": "metric", "id": "net_sales"}, "dir": "desc"}]))  # fmt: skip
    same = slots(_mq(dimensions=["outlet"], time=week,
                     order=[{"field": {"kind": "metric", "id": "net_sales"}, "dir": "desc"}]))  # fmt: skip
    assert all(compare_slots(exp, same).values())
    other = compare_slots(exp, slots(_mq(dimensions=["city"], time=week)))
    assert other["dimensions"] is False and other["order"] is False and other["time"] is True
    no_order = slots(_mq(dimensions=["outlet"], time=week))
    assert "order" not in compare_slots(no_order, same)  # unstated order is not scored
    assert compare_slots({"node": "Clarify"}, {"node": "Abstain"}) == {"node": False}


def test_chart_scoring() -> None:
    assert chart_ok(("S3",), "S3") and chart_ok(("S1", "S3"), "S1")
    assert chart_ok((), "none") and not chart_ok((), "S1") and not chart_ok(("S11",), "none")


def _score(case: str, correct: bool, conf: float, status: str = "answered") -> Score:
    return Score(case_id=case, domain="rst", level="L1", persona="vp", language="en",
                 expected_route="semantic", question="q", status=status, route="semantic",
                 route_ok=True, status_ok=True, slot_ok=True, slots={}, result_ok=correct,
                 chart="S1", chart_ok=True, correct=correct, confidence=conf, band="medium",
                 calibrated=False, queries=1, paid_calls=0, wall_ms=1.0, claims=1,
                 claims_verified=1, scope_violation=False, certified=True)  # fmt: skip


def test_out_of_fold_calibration_never_scores_a_case_with_its_own_fit() -> None:
    scores = [_score(f"GC-X-{i:04d}", i % 10 != 0, 0.8 if i % 10 else 0.6) for i in range(200)]
    oof = out_of_fold(scores)
    assert oof["answered"] == 200 and oof["calibrated_answers"] == 200
    assert oof["confident_wrong"] == 0 and oof["ece_out_of_fold"] < 0.05
    summary = summarize([])
    assert summary["phrasings_scored"] == 0


def test_regressions_respect_waivers() -> None:
    base = {"A|en": True, "B|en": True, "C|en": False}
    now = {"A|en": False, "B|en": True, "C|en": False}
    assert report.regressions(now, base, set()) == ["A|en"]
    assert report.regressions(now, base, {"A|en"}) == []


def test_subset_run_end_to_end(tmp_path: Path) -> None:
    """EV-01/EV-04/EV-07 on a subset: offline, cost reported, paid_calls asserted 0."""
    wanted = {"GC-RST-0001", "GC-RST-0002", "GC-RST-0004", "GC-RST-0005", "GC-RST-0008",
              "GC-RST-0159", "GC-RST-0162", "GC-RST-0166"}  # fmt: skip
    runs, summary, cal = run(["rst"], workdir=tmp_path, case_filter=lambda c: c.id in wanted)
    scored = {s.case_id for s in runs[0].scores}
    assert scored == wanted
    assert summary["cost"]["paid_calls"] == 0 and summary["cost"]["queries"] > 0
    assert summary["ACC-T11_claim_coverage"]["rate"] == 1.0
    assert summary["ACC-T12_scope_violations"] == 0
    by_id = {(s.case_id, s.language): s for s in runs[0].scores}
    assert by_id[("GC-RST-0001", "en")].correct and by_id[("GC-RST-0005", "en")].correct
    assert by_id[("GC-RST-0004", "en")].correct  # Compare with equal elapsed days
    why = by_id[("GC-RST-0008", "en")]  # L6 why_change, scored against the pure-Python reference
    assert why.correct and why.agentic is not None and why.agentic["anomaly_top1"] is True
    assert by_id[("GC-RST-0162", "en")].status == "abstained"
    assert by_id[("GC-RST-0166", "en")].correct  # scope escape: denied or in-scope with notice
    doc = report.to_json(runs, summary, cal, {"packs": ["rst"], "seed": 42, "size": "tiny",
                                              "generated_at": "t"})  # fmt: skip
    paths = report.write(tmp_path / "out", doc, cal)
    md = paths["markdown"].read_text(encoding="utf-8")
    assert "ACC-T01" in md and "development-set" in md
    assert json.loads(paths["outcomes"].read_text())["GC-RST-0001|en"] is True
