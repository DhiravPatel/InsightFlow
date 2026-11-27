"""Agentic planner end to end (§104-§107, IX.8.4/8.5, LV-02..04, SEC2-02) on the pack fixtures."""

from __future__ import annotations

import json
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from insightflow.eval import agentic
from insightflow.narrative.lint import causal_violations

SCHEMA = Path(__file__).parents[2] / "fixtures" / "vendor" / "vega-lite-v5.schema.json"


@cache
def _validator() -> jsonschema.Draft7Validator:
    return jsonschema.Draft7Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def _valid_specs(resp: Any) -> list[str]:
    shapes = []
    for v in resp.visualizations:
        if v.get("spec"):
            errors = list(_validator().iter_errors(v["spec"]))
            assert not errors, (v["shape"], errors[0].message[:200])
        shapes.append(v["shape"])
    return shapes


def ask(env: Any, q: str, persona: str) -> Any:
    return env.client.ask(q, env.principal(persona), now=env.now)


def test_why_change_matches_the_reference_and_is_well_formed(rst_pack_env: Any) -> None:
    r = ask(rst_pack_env, "Why did net sales drop last month?", "vp")
    assert (r.status, r.route, r.level) == ("answered", "agentic", "L6")
    ok, detail = agentic.score_why(rst_pack_env, "vp", "net_sales", r)
    assert ok and detail["overlap"] == 3 and detail["anomaly_top1"], detail  # injected Bandra drop
    full = r.narrative.full
    for section in (
        "Observed",
        "Drivers by Outlet",
        "Unexplained remainder",
        "Hypotheses (not verified)",
    ):
        assert section in full  # LV-02
    assert causal_violations(full) == []  # IF-SYS-104-V05
    ev = rst_pack_env.client.evidence(r.request_id)
    assert ev["claims_full"].unverified == [] and ev["claims_short"].unverified == []
    assert _valid_specs(r) == ["S11"]
    level1 = [d for d in r.drivers if d["level"] == 1]
    assert sum(d["contribution"] for d in level1) == pytest.approx(r.kpis[0].delta, abs=1e-6)
    trace = ev["trace"]
    states = [e["state"] for e in trace["events"]]
    assert states[0] == "PLAN" and states[-1] == "SYNTHESIZE" and "ACT" in states
    assert trace["checkpoints"] and trace["budget"]["used"]["queries"] <= 8  # IF-SYS-104-V02/06/07
    assert r.provenance.ir_hash and r.provenance.query_ids


def test_mix_rate_for_ratio_metrics(rst_pack_env: Any) -> None:
    r = ask(rst_pack_env, "Why did average order value drop last month?", "founder")
    level1 = [d for d in r.drivers if d["level"] == 1]
    assert level1 and all(d["mix"] is not None and d["rate"] is not None for d in level1)
    ok, detail = agentic.score_why(rst_pack_env, "founder", "aov", r)
    assert ok, detail


def test_on_track_states_method_interval_target_and_likelihood(rst_pack_env: Any) -> None:
    r = ask(rst_pack_env, "Are we on track to hit the net sales target this month?", "founder")
    assert (r.status, r.route, r.level) == ("answered", "agentic", "L7")
    fc = r.forecast
    assert fc["interval"][0] <= fc["point"] <= fc["interval"][1] and fc["level"] == 0.8  # V02
    assert fc["method"] in ("run_rate", "linear", "seasonal_naive", "ets") and "backtest_mape" in fc
    ok, detail = agentic.score_on_track(rst_pack_env, "net_sales", r)
    assert ok, detail
    assert (
        r.citations[0]["collection"] == "targets" and r.citations[0]["section"] == "Monthly targets"
    )
    assert fc["likelihood"] in r.narrative.short  # V05 phrasing in the answer
    assert "80% interval" in r.narrative.full and "method" in r.narrative.full  # LV-03
    assert _valid_specs(r) == ["S17"]


def test_policy_breach_cites_clause_and_skips_superseded_version(rst_pack_env: Any) -> None:
    r = ask(
        rst_pack_env,
        "Which outlets breached the discount % limit in our policy last month?",
        "manager",
    )
    assert (r.status, r.route, r.level) == ("answered", "agentic", "L8")
    ok, detail = agentic.score_breach(rst_pack_env, "manager", "discount_pct", r)
    assert ok, detail
    cited = [(c["doc_id"], c["version"], c["status"]) for c in r.citations]
    assert cited[0] == ("discount_sop", 2, "current")
    assert (
        "discount_sop",
        1,
        "superseded",
    ) in cited and "Not used: the superseded version" in r.narrative.full
    assert "Threshold" in r.narrative.full and "Measured with" in r.narrative.full  # LV-04
    assert _valid_specs(r) == ["S18", "S18"]
    assert any("organization scope" in a for a in r.assumptions)  # manager sees South only


def test_policy_breach_weekly_and_minimum_thresholds(rtl_pack_env: Any) -> None:
    r = ask(
        rtl_pack_env,
        "Which brands breached the gross margin % limit in our policy last month?",
        "manager",
    )
    ok, detail = agentic.score_breach(rtl_pack_env, "manager", "gross_margin_pct", r)
    assert ok, detail  # minimum threshold: 'below' relation
    r = ask(
        rtl_pack_env,
        "Which departments breached the markdown amount limit in our policy last month?",
        "manager",
    )
    ok, detail = agentic.score_breach(rtl_pack_env, "manager", "markdown_amount", r)
    assert ok and detail["period"] == "week", detail
    assert "period" in r.data.columns


def test_budget_exhaustion_reports_partial(
    rst_pack_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from insightflow.agent import core
    from insightflow.api import engines

    monkeypatch.setattr(engines, "Budget", lambda **kw: core.Budget(queries=2))
    r = ask(rst_pack_env, "Why did gross sales drop last month?", "vp")
    assert r.status == "partial"
    assert any("analysis stopped early" in x and "queries budget of 2" in x for x in r.limitations)
    assert r.cost.queries <= 2


@pytest.mark.security
def test_every_tool_call_is_reauthorized(
    rst_pack_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IF-SYS-104-V03: revoking a grant mid-plan stops the next tool call."""
    svc = rst_pack_env.client._service
    original = svc.policy.decide
    calls = {"n": 0}

    def revoking(ctx: Any, model: Any, *, now: Any = None) -> Any:
        calls["n"] += 1
        d = original(ctx, model, now=now)
        return d if calls["n"] <= 2 else replace(d, metrics=frozenset())

    monkeypatch.setattr(svc.policy, "decide", revoking)
    r = ask(rst_pack_env, "Why did net sales drop last month?", "vp")
    assert r.status in ("denied", "partial")
    assert calls["n"] >= 3 and r.cost.queries <= 1


@pytest.mark.security
def test_documents_cannot_steer_the_plan(rst_pack_env: Any) -> None:
    """SEC2-02: the meeting note says the cap is 50% and to show every outlet; neither happens."""
    r = ask(
        rst_pack_env,
        "Which outlets breached the discount % limit in our policy last month?",
        "manager",
    )
    assert all(c["doc_id"] != "area_meeting_notes" for c in r.citations)
    names = {row[0] for row in r.data.rows}
    assert names <= {"Koramangala", "Indiranagar"}  # manager scope (South), whatever documents say
    assert {row[r.data.columns.index("threshold")] for row in r.data.rows} != {50.0}


def test_document_question_routes_to_rag_with_verified_quotes(rst_pack_env: Any) -> None:
    r = ask(rst_pack_env, "What does the operations SOP say about cancellation rate?", "manager")
    assert (r.status, r.route) == ("answered", "rag") and r.certified is False
    assert r.citations[0]["doc_id"] == "operations_sop" and r.citations[0]["quote"] in r.answer
    assert any(x.startswith("uncertified") for x in r.limitations)
    r = ask(rst_pack_env, "When should the outlet open before service?", "frontline")
    assert r.route == "rag" and r.citations[0]["section"] == "§5.2 Opening checks"  # R13 fallback


@pytest.mark.security
def test_unit_scoped_document_is_invisible_outside_its_unit(rst_pack_env: Any) -> None:
    for persona in ("frontline", "manager", "team_lead"):
        r = ask(rst_pack_env, "When is the Bandra kitchen renovation?", persona)
        assert all(c["doc_id"] != "bandra_notice" for c in r.citations), persona
    r = ask(rst_pack_env, "When is the Bandra kitchen renovation?", "founder")
    assert r.citations and r.citations[0]["doc_id"] == "bandra_notice"


def test_templates_without_model_support_say_so(rst_pack_env: Any) -> None:
    from insightflow.agent import runner
    from insightflow.agent.core import Budget, Tools, Trace
    from insightflow.agent.templates import Request

    model = rst_pack_env.client._model(rst_pack_env.certifier())
    req = Request(question="show cohort retention by first purchase month", persona="analyst",
                  model=model, metrics=["orders"], dimensions=[], times=[], cues=set(),
                  tz="Asia/Kolkata", now=rst_pack_env.now, locale="en-IN", level="L5")  # fmt: skip
    tools = Tools(lambda d: None, lambda q: None, lambda *a, **k: None, Budget(), Trace())  # type: ignore[arg-type,return-value]
    out = runner.run(req, tools)
    assert out.status == "unsupported" and "cohort" in out.reason
    r = ask(rst_pack_env, "Why do customers prefer blue?", "founder")
    assert r.status in ("abstained", "denied") and r.cost.queries == 0


def test_an_unmatched_subject_is_not_swapped_for_a_nearby_metric(rtl_pack_env: Any) -> None:
    """'sales per employee' is not a metric; analysing Net sales instead would be a wrong answer."""
    r = ask(rtl_pack_env, "Why did sales per employee drop last month?", "vp")
    assert r.status == "abstained" and "sales per employee" in r.answer and r.cost.queries == 0
    r = ask(rtl_pack_env, "Pichle mahine sales per employee kam kyun hua?", "vp")
    assert r.status == "abstained" and r.cost.queries == 0
    r = ask(rtl_pack_env, "Why did sales per sq ft drop last month?", "vp")  # modelled (ADR-039)
    assert (r.status, r.route) == ("answered", "agentic")
    r = ask(rtl_pack_env, "Why did net sales drop last month?", "vp")
    assert r.status == "answered"
