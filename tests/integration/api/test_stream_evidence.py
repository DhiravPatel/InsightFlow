"""ask_stream event order (IX.11), evidence API and calibrated confidence (M10-M12)."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import pytest

from insightflow.confidence.calibration import Calibration

ORDER = ["accepted", "understanding", "route", "clarification", "plan", "query_started",
         "kpis", "chart", "narrative_delta", "claims_verified", "done"]  # fmt: skip


def stream(app: Any, question: str, who: Any = None) -> list[dict[str, Any]]:
    return list(app.client.ask_stream(question, who or app.ceo, now=app.now))


def assert_ordered(events: list[dict[str, Any]]) -> None:
    ranks = [ORDER.index(e["event"]) for e in events]
    assert ranks == sorted(ranks), [e["event"] for e in events]
    assert events[0]["event"] == "accepted" and events[-1]["event"] == "done"
    assert sum(e["event"] == "done" for e in events) == 1


def names(events: list[dict[str, Any]]) -> list[str]:
    return [e["event"] for e in events]


def test_fresh_answer_streams_every_stage_in_order(app: Any) -> None:
    events = stream(app, "orders by city last month")
    assert_ordered(events)
    assert names(events) == ["accepted", "understanding", "route", "plan", "query_started", "kpis",
                             "chart", "narrative_delta", "claims_verified", "done"]  # fmt: skip
    resp = events[-1]["response"]
    deltas = [e["text"] for e in events if e["event"] == "narrative_delta"]
    assert " ".join(deltas) == resp.narrative.short  # deltas are already-verified sentences
    assert next(e for e in events if e["event"] == "chart")["visualizations"] == ["S3"]
    assert resp.status == "answered" and app.client.evidence(resp.request_id) is not None


def test_compare_streams_one_query_started_per_query(app: Any) -> None:
    events = stream(app, "net sales this month vs last month")
    assert_ordered(events)
    assert names(events).count("query_started") == 2
    assert events[-1]["response"].kpis[0].delta_pct is not None


def test_cache_hit_still_streams_all_stages(app: Any) -> None:
    stream(app, "orders by daypart last month")
    events = stream(app, "orders by daypart last month")
    assert_ordered(events)
    assert "query_started" not in names(events)
    assert {"kpis", "chart", "narrative_delta", "claims_verified"} <= set(names(events))
    assert next(e for e in events if e["event"] == "claims_verified")["cached"] is True
    assert events[-1]["response"].route == "cache"


def test_clarification_and_denial_streams(app: Any) -> None:
    events = stream(app, "sales of kormngla last month")
    assert_ordered(events)
    assert "clarification" in names(events) and "plan" not in names(events)
    assert events[-1]["response"].status == "needs_clarification"
    denied = stream(app, "net sales by outlet last month", app.cashier)
    assert_ordered(denied)
    assert denied[-1]["response"].status == "denied"
    assert "query_started" not in names(denied)


def test_streamed_and_plain_answers_agree(app: Any) -> None:
    plain = app.ask("aov by outlet last month")
    streamed = stream(app, "top 3 outlets by net sales last month")[-1]["response"]
    again = app.ask("top 3 outlets by net sales last month")
    assert streamed.data.rows == again.data.rows and plain.status == "answered"


def test_aask_runs_in_worker_thread(app: Any) -> None:
    r = asyncio.run(app.client.aask("orders last month", app.ceo, now=app.now))
    assert r.status == "answered" and r.kpis[0].value == app.ask("orders last month").kpis[0].value


def test_evidence_bundle_covers_every_shipped_value(app: Any) -> None:
    r = app.ask("net sales by outlet last month")
    ev = app.client.evidence(r.request_id)
    assert set(ev) == {"checks", "claims_full", "claims_short", "evidence", "features", "language"}
    numbers = ev["evidence"].numbers()
    for row in r.data.rows:
        value = Decimal(str(row[-1]))
        assert any(abs(value - n) < Decimal("1e-6") for n in numbers), value
    assert {"Powai", "Bandra"} <= ev["evidence"].entities
    f = ev["features"]
    assert f["route"] == "semantic" and f["checks_failed"] == 0 and f["claims_removed"] == 0
    assert app.client.evidence("no-such-request") is None


def test_confidence_is_capped_until_calibrated_then_uses_calibration(app: Any) -> None:
    r = app.ask("orders by city last month")
    assert r.confidence.calibrated is False and r.confidence.band in ("medium", "low")
    assert any(reason.startswith("uncalibrated") for reason in r.confidence.reasons)
    raw = r.confidence.score
    # 200 correct answers: enough evidence for "high" (ADR-065; 40 would be capped at medium).
    samples = [("semantic", raw, 1)] * 200 + [("semantic", raw / 4, 0)] * 40
    app.client._service.calibration = Calibration.fit(samples)
    r2 = app.ask("orders by daypart last month")
    assert r2.confidence.calibrated is True
    # Never shown as certain (ADR-065): an all-correct block shows 0.999, not 1.0.
    assert r2.confidence.band == "high" and r2.confidence.score == pytest.approx(0.999)
    assert not any(reason.startswith("uncalibrated") for reason in r2.confidence.reasons)


def test_thin_calibration_evidence_caps_high_at_medium_and_says_so(app: Any) -> None:
    """XI.3 / ADR-065: 40 correct answers out of 40 have not shown >= 97% precision."""
    raw = app.ask("orders by city last month").confidence.score
    samples = [("semantic", raw, 1)] * 40 + [("semantic", raw / 4, 0)] * 40
    app.client._service.calibration = Calibration.fit(samples)
    r = app.ask("orders by outlet last month")
    assert r.confidence.calibrated is True and r.confidence.score == pytest.approx(0.999)
    assert r.confidence.band == "medium"
    assert "capped at medium: high precision was seen on only 40 similar answers" in (
        r.confidence.reasons
    )
