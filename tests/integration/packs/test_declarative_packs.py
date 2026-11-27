"""Declarative packs end to end (ADR-045/046): golden metric tests against the Python
reference, point-in-time trends, scope aliases, fan-out-free decomposition, parser fixes."""

from __future__ import annotations

from typing import Any

import pytest


def ask(env: Any, q: str, persona: str = "vp") -> Any:
    return env.client.ask(q, env.principal(persona), now=env.now)


@pytest.mark.parametrize("env_name", ["ecm_pack_env", "sas_pack_env"])
def test_every_metric_passes_its_golden_tests_and_certifies(
    request: pytest.FixtureRequest, env_name: str
) -> None:
    env = request.getfixturevalue(env_name)
    assert env.golden and all(o.passed for o in env.golden), [o for o in env.golden if not o.passed]
    model = env.client._model(env.certifier())
    assert set(env.certified) == {m.id for m in model.model.metrics}


def test_point_in_time_trend_equals_the_state_at_each_period_end(sas_pack_env: Any) -> None:
    env = sas_pack_env
    trend = ask(env, "MRR trend monthly for the last 12 months")
    rows = {str(r[0])[:7]: r[list(trend.data.columns).index("mrr")] for r in trend.data.rows}
    assert len(rows) == 12 and not any(k > "2026-10" for k in rows)  # no future periods
    for month, last in (("2026-07", 31), ("2026-08", 31), ("2026-09", 30)):
        one = ask(env, f"MRR from {month}-01 to {month}-{last}")  # "to" includes the day
        assert float(one.kpis[0].value) == pytest.approx(float(rows[month]), rel=1e-9)
    assert any("state at the end of each period" in a for a in trend.assumptions)


def test_grain_words_are_not_filter_values(sas_pack_env: Any) -> None:
    r = ask(sas_pack_env, "Net revenue retention trend monthly this financial year")
    assert r.status == "answered" and "Billing interval" not in r.answer


def test_scope_alias_scopes_session_metrics(ecm_pack_env: Any) -> None:
    """A Karnataka fulfilment lead sees Karnataka visitors' sessions (ADR-046)."""
    env = ecm_pack_env
    scoped = ask(env, "sessions last month", persona="team_lead")
    assert scoped.status == "answered"
    assert any("scope applied through Visitor state" in a for a in scoped.assumptions)
    by = ask(env, "sessions by visitor state last month", persona="vp")
    col = list(by.data.columns)
    ka = next(r[col.index("sessions")] for r in by.data.rows if r[0] == "Karnataka")
    assert scoped.kpis[0].value == ka


def test_decomposition_never_crosses_a_fan_out(ecm_pack_env: Any) -> None:
    r = ask(ecm_pack_env, "Why did sessions drop last month?")
    dims = {d["dimension"] for d in r.drivers if d["level"] == 1}
    assert dims and "state" not in dims  # sessions have no ship state
    level1 = [d for d in r.drivers if d["level"] == 1]
    assert sum(d["contribution"] for d in level1) == pytest.approx(r.kpis[0].delta, abs=1e-6)


def test_hyphenated_and_spaced_synonyms_match(ecm_pack_env: Any) -> None:
    a = ask(ecm_pack_env, "first-time buyers last month")
    b = ask(ecm_pack_env, "first time buyers last month")
    assert a.kpis[0].metric_id == b.kpis[0].metric_id == "new_customers"


def test_on_track_projects_stocks_and_fixed_components(sas_pack_env: Any) -> None:
    r = ask(
        sas_pack_env,
        "Are we on track to hit the net revenue retention target this quarter?",
        "founder",
    )
    assert r.status == "answered" and r.forecast is not None
    lo, hi = r.forecast["interval"]
    assert lo <= r.forecast["point"] <= hi and r.forecast["target"] is not None


def test_point_in_time_trend_is_not_reconciled_across_periods(sas_pack_env: Any) -> None:
    r = ask(sas_pack_env, "MRR trend weekly for the last 12 weeks")
    assert r.status == "answered", r.limitations  # summing states over weeks means nothing


def test_now_is_a_time_phrase(sas_pack_env: Any) -> None:
    for q in ("Abhi monthly recurring revenue kitna hai?", "What is the MRR right now?"):
        r = ask(sas_pack_env, q, "frontline")
        assert r.status == "answered" and r.kpis[0].metric_id == "mrr"


def test_member_name_beats_a_term_inside_it(ecm_pack_env: Any) -> None:
    """'Running Shoes' style multi-word members win over words inside them; a comparator
    inside a metric name is never a threshold."""
    env = ecm_pack_env
    r = ask(env, "GMV for product Running Shoes last month")
    assert any(f for f in r.assumptions) and r.status == "answered"
    assert "Running Shoes" in r.answer


@pytest.mark.parametrize("env_name", ["fin_pack_env"])
def test_comparator_inside_a_metric_name_is_not_a_threshold(
    request: pytest.FixtureRequest, env_name: str
) -> None:
    env = request.getfixturevalue(env_name)
    p = env.client._service.plan(
        "Receivables over 90 days this week", env.client._ctx(env.principal("vp")), env.now
    )
    q = p.route.document.nodes[p.route.document.root]
    assert q.metrics == ("ar_over_90",) and not q.filters and not q.dimensions
