"""Persona narratives (X.2, P-03, P-05, PT-03) and answer language (LG-03), end to end."""

from __future__ import annotations

from typing import Any

import pytest

from insightflow.claims.checker import check
from insightflow.narrative.language import detect, localize
from insightflow.narrative.lint import causal_violations
from insightflow.narrative.persona import JARGON, jargon_violations, style
from insightflow.narrative.templates import Composed

# --- persona -------------------------------------------------------------------------------


def test_same_question_different_personas_same_numbers(app: Any) -> None:
    founder = app.ask("orders by daypart last month")  # ceo -> founder
    analyst = app.ask("orders by daypart last month", app.gov)  # governance -> analyst
    team_lead = app.ask("orders by daypart last month", app.powai)  # store_manager -> team_lead
    frontline = app.ask("orders by daypart last month", app.cashier)  # cashier -> frontline
    assert founder.data.rows == analyst.data.rows  # persona never changes the numbers
    assert "Query A: metrics orders; by daypart; window previous month" in analyst.narrative.full
    assert "Query A" not in founder.narrative.full
    assert "\n| daypart | orders |\n|---|---|\n" in founder.narrative.full  # table survives
    assert frontline.status == "answered"
    assert frontline.narrative.full == frontline.narrative.short  # frontline: one sentence
    assert frontline.answer.count(". ") == 0
    for r, who in (
        (founder, app.ceo),
        (analyst, app.gov),
        (team_lead, app.powai),
        (frontline, app.cashier),
    ):
        ev = app.client.evidence(r.request_id)
        assert ev["claims_short"].unverified == [] and ev["claims_full"].unverified == [], who


def test_finance_persona_appends_definitions(rst_resolved: Any) -> None:
    c = Composed("Net sales: ₹10.00 (previous month).", "| net_sales |\n|---|\n| ₹10.00 |")
    s = style(c, "finance", rst_resolved, question="net sales", metric_ids=["net_sales"])
    assert "Definition: Net sales v1 = sum of bills.sub_total - bills.discount_amount" in s.full
    assert "where bills.status = 'settled'" in s.full and s.short == c.short


def test_vp_summary_and_frontline_first_sentence(rst_resolved: Any) -> None:
    c = Composed("Orders: 10. Second point.", "table")
    assert style(c, "vp", rst_resolved, question="q", metric_ids=[]).full.startswith(
        "Summary: Orders: 10."
    )
    front = style(c, "frontline", rst_resolved, question="q", metric_ids=[])
    assert front.short == front.full == "Orders: 10."


@pytest.mark.parametrize("persona", ["frontline", "team_lead"])
def test_jargon_lint_and_plain_words(rst_resolved: Any, persona: str) -> None:
    """PT-03 / P-05: no abbreviations for frontline and team-lead unless the user used them."""
    c = Composed("Sales MoM fell; YoY flat.", "MoM table")
    s = style(c, persona, rst_resolved, question="how are sales doing", metric_ids=[])
    assert jargon_violations(s.short, persona, "how are sales doing") == []
    assert jargon_violations(s.full, persona, "how are sales doing") == []
    s2 = style(c, persona, rst_resolved, question="sales mom and yoy", metric_ids=[])
    assert "MoM" in s2.short  # the user's own words are kept


def test_jargon_lint_catches_abbreviations() -> None:
    assert jargon_violations("AOV is up 5 pts MTD", "frontline", "sales") == ["AOV", "MTD", "pts"]
    assert jargon_violations("AOV is up", "frontline", "what is my aov") == []
    assert jargon_violations("AOV is up", "founder", "sales") == []
    assert {"MoM", "YoY"} <= JARGON["team_lead"]


@pytest.mark.parametrize(
    "question",
    ["orders by daypart last month", "orders last month", "orders this month vs last month"],
)
def test_shipped_frontline_and_team_lead_answers_are_jargon_free(app: Any, question: str) -> None:
    for who, persona in ((app.cashier, "frontline"), (app.powai, "team_lead")):
        r = app.ask(question, who)
        assert r.status == "answered", r.answer
        text = f"{r.narrative.short}\n{r.narrative.full}"
        assert jargon_violations(text, persona, question) == [], (persona, text)


# --- language ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "script", "language"),
    [("net sales last month", "latin", "en"), ("pichle mahine ka net sales kitna tha", "latin", "hinglish"),
     ("Powai ki bikri", "latin", "hinglish"), ("the sales of Kal Bar", "latin", "en"),
     ("पिछले महीने की बिक्री", "devanagari", "hi"), ("net sales पिछले महीने", "mixed", "hi")],
)  # fmt: skip
def test_detect_language(question: str, script: str, language: str) -> None:
    assert detect(question, script) == language


def test_localize_frames_keep_numbers_and_labels() -> None:
    en = "Net sales by Outlet (previous month: 2026-09-01 to 2026-10-01): highest Powai ₹1,72,570.57."
    hinglish = localize(en, "hinglish")
    assert hinglish == (
        "Outlet ke hisaab se Net sales (pichhle mahine: 2026-09-01 se 2026-10-01 tak): "
        "sabse zyada Powai ₹1,72,570.57."
    )
    hi = localize(en, "hi")
    assert hi.startswith("Outlet के हिसाब से Net sales (पिछले महीने: 2026-09-01 से 2026-10-01 तक)")
    assert "₹1,72,570.57" in hi and "Powai" in hi
    assert localize("Orders (2 weeks ago: x)", "hinglish") == "Orders (2 hafte pehle: x)"
    assert localize("Orders (fiscal year-to-date)", "hi") == "Orders (इस वित्त वर्ष अब तक)"
    assert localize(en, "en") == en


def test_hinglish_question_gets_hinglish_verified_answer(app: Any) -> None:
    r = app.ask("pichle mahine outlet wise net sales dikhao")
    ev = app.client.evidence(r.request_id)
    assert ev["language"] == "hinglish"
    assert "ke hisaab se" in r.answer and "pichhle mahine" in r.answer and "sabse zyada" in r.answer
    assert ev["claims_short"].unverified == [] and ev["claims_short"].claims
    english = app.ask("net sales by outlet last month")
    assert r.data.rows == english.data.rows
    assert check(r.answer, ev["evidence"]).removed_sentences == []


# --- PT-03 for all seven personas, configurable lists (P-05), causal wording (IF-SYS-104-V05) ---

PERSONAS = ["frontline", "team_lead", "manager", "vp", "founder", "finance", "analyst"]
PT03_QUESTIONS = ["net sales last month", "orders by daypart last month",
                  "net sales this month vs last month", "weekly orders trend last quarter",
                  "aov by outlet last month", "top 3 outlets by net sales last month"]  # fmt: skip
STRICT = {"vp": ["Cr", "pts"], "finance": ["MoM"], "analyst": ["KPI"], "manager": ["MoM"]}


@pytest.mark.parametrize("persona", PERSONAS)
def test_pt03_jargon_per_persona(tmp_path: Any, rst: Any, rst_yaml: str, persona: str) -> None:
    from tests.conftest import App
    from tests.fixtures.policy import ROLE_MAP

    role_map = {**ROLE_MAP, "ceo": persona}
    app = App(tmp_path, rst, rst_yaml, personas={"role_map": role_map, "jargon": STRICT})
    try:
        for q in PT03_QUESTIONS:
            r = app.ask(q)
            assert r.status == "answered", (q, r.answer)
            assert app.client.evidence(r.request_id)["features"]["persona"] == persona
            text = f"{r.narrative.short}\n{r.narrative.full}\n" + "\n".join(
                v["alt_text"] for v in r.visualizations
            )
            assert jargon_violations(text, persona, q, STRICT) == [], (persona, q, text)
            assert causal_violations(text) == [], (persona, q)
    finally:
        app.client.close()


def test_configured_jargon_list_replaces_builtin(rst_resolved: Any) -> None:
    c = Composed("Up 5 pts on AOV.", "")
    s = style(c, "vp", rst_resolved, question="q", metric_ids=[], jargon={"vp": ["pts"]})
    assert s.short == "Up 5 points on AOV."  # AOV is not on the configured vp list
    s = style(c, "frontline", rst_resolved, question="q", metric_ids=[], jargon={"frontline": []})
    assert s.short == "Up 5 pts on AOV."  # an empty configured list disables the lint


def test_causal_lint() -> None:
    assert causal_violations("Sales fell because of rain. Orders rose due to a promo.") == [
        "because", "due to"]  # fmt: skip
    assert causal_violations("Hypothesis: the drop may be driven by weather.") == []
    assert causal_violations("Net sales: ₹10 (previous month).") == []
