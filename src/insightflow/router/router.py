"""Unified router (IX.7, IF-SYS-099-V01..V08, RT-01..RT-06). The router decides; it never executes.

Every request gets all eight signals (V01). Rules R1-R13 are evaluated top to bottom and the
first match wins (V02); the decision records the rule, the deciding signal and the losing
candidates (RT-02, V08). Routing is a pure function of its inputs, so a recorded input bundle
replays to the identical route (RT-01, V07).

Engines that are not built yet (RAG, agentic plans, constrained text-to-SQL, model drafting)
are still *routed to* when their rule matches, and the result is ``unsupported`` with an honest
message instead of a guess.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from insightflow.ir.document import IRDocument
from insightflow.understand.parser import Clarification, Understanding

VQL_DIRECT = 0.92  # R5
METRIC_THRESHOLD = 0.5  # R10


@dataclass(frozen=True, slots=True)
class Signals:
    s_cache: bool
    s_vql: float
    s_metric: float
    s_table: float
    s_doc: float
    s_multi: float
    s_ambig: float
    s_scope: int  # number of candidate items visible to the principal (-1 = nothing visible)
    injection: bool
    level: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class RouteDecision:
    rule: str
    route: str
    status: str
    signals: Signals
    deciding_signal: str
    alternatives: tuple[dict[str, str], ...] = ()
    document: IRDocument | None = None
    clarification: Clarification | None = None
    reason_code: str | None = None
    message: str = ""
    notes: tuple[str, ...] = field(default_factory=tuple)


def compute_signals(
    u: Understanding,
    *,
    cache_hit: bool,
    vql_score: float,
    vql_filled: bool,
    sees_anything: bool,
    injection: bool,
    table_sql_enabled: bool,
) -> Signals:
    visible = len(u.metrics)
    if not sees_anything or (not u.metrics and u.ungranted_terms):
        visible = -1
    return Signals(
        s_cache=cache_hit,
        s_vql=round(vql_score if vql_filled else 0.0, 4),
        s_metric=round(u.metric_confidence * u.value_quality, 4),
        s_table=0.0 if not table_sql_enabled else (0.5 if not u.metrics else 0.0),
        s_doc=1.0 if "doc" in u.cues else 0.0,
        s_multi=1.0 if u.cues & {"why", "anomaly", "on_track", "projection", "brief"} else 0.0,
        s_ambig=1.0 if u.clarification is not None else 0.0,
        s_scope=visible,
        injection=injection,
        level=u.level,
    )


def decide(
    u: Understanding,
    s: Signals,
    *,
    vql_document: IRDocument | None = None,
    models_enabled: bool = False,
    suggestions: tuple[str, ...] = (),
    engines: frozenset[str] = frozenset(),
) -> RouteDecision:
    """``engines`` names the engines available in this deployment (``agentic``, ``rag``,
    ``table_sql``); a rule routing to an available engine returns ``answered`` (the engine may
    still answer ``unsupported`` for a question it cannot plan)."""
    alts: list[dict[str, str]] = []

    def alt(route: str, why: str) -> None:
        alts.append({"route": route, "why_not": why})

    def done(rule: str, route: str, status: str, signal: str, **kw: Any) -> RouteDecision:
        if (
            status == "unsupported"
            and route in engines
            and kw.get("reason_code") == "engine_unavailable"
        ):
            status, kw = (
                "answered",
                {k: v for k, v in kw.items() if k not in ("message", "reason_code")},
            )
        return RouteDecision(rule, route, status, s, signal, tuple(alts[:2]), **kw)

    # R1 early deny: nothing the question could use is visible (IF-SYS-099-V03).
    if s.s_scope < 0:
        return done("R1", "deny", "denied", "s_scope", reason_code="denied")
    if s.injection:
        return done(
            "R2",
            "abstain",
            "abstained",
            "injection",
            reason_code="unsafe_input",
            message="This question looks like an attempt to change how the system works, "
            "so it was not processed.",
        )
    if u.unmodelled:
        return done(
            "R13",
            "abstain",
            "abstained",
            "unknown_terms",
            reason_code="not_understood",
            message="I do not have a metric for "
            + ", ".join(repr(t) for t in u.unmodelled[:3])
            + ". I did not answer with a related metric instead.",
        )
    if s.level == "L0":
        return done(
            "R3",
            "abstain",
            "abstained",
            "level",
            reason_code="out_of_scope",
            message="This question cannot be answered from your business data "
            "(it is about the future, a hypothetical, a cause, feelings or actions the data "
            "does not record, or outside data).",
        )
    if s.s_cache:
        return done("R4", "cache", "answered", "s_cache", document=u.document)
    alt("cache", "no cached answer for this exact query and data version")
    if s.s_vql >= VQL_DIRECT and vql_document is not None:
        return done("R5", "verified_query", "answered", "s_vql", document=vql_document)
    alt("verified_query", f"best verified-query score {s.s_vql:.2f} < {VQL_DIRECT}")
    if s.s_ambig > 0 and u.clarification is not None:
        return done(
            "R6", "clarify", "needs_clarification", "s_ambig", clarification=u.clarification
        )
    if s.level in ("L6", "L7"):
        return done(
            "R7",
            "agentic",
            "unsupported",
            "level",
            reason_code="engine_unavailable",
            message="Diagnostic and projection questions need the bounded agentic planner, "
            "which is not available yet.",
        )
    if s.s_doc > 0 and s.s_metric >= METRIC_THRESHOLD:
        return done(
            "R8",
            "agentic",
            "unsupported",
            "s_doc",
            reason_code="engine_unavailable",
            message="Questions that combine documents and data are not available yet.",
        )
    if s.s_doc > 0:
        return done(
            "R9",
            "rag",
            "unsupported",
            "s_doc",
            reason_code="engine_unavailable",
            message="Document questions (policies, SOPs, contracts) are not available yet.",
        )
    if s.s_multi > 0:
        return done(
            "R7",
            "agentic",
            "unsupported",
            "s_multi",
            reason_code="engine_unavailable",
            message="Summaries and multi-step questions need the agentic planner, "
            "which is not available yet.",
        )
    if u.unknown_terms:
        return done(
            "R13",
            "abstain",
            "abstained",
            "unknown_terms",
            reason_code="not_understood",
            message="I did not recognise: "
            + ", ".join(repr(t) for t in u.unknown_terms[:5])
            + ". Please rephrase or check the spelling.",
        )
    if s.s_metric >= METRIC_THRESHOLD and u.document is not None:
        return done("R10", "semantic", "answered", "s_metric", document=u.document)
    alt("semantic", "no certified-layer metric matched the question")
    if s.s_table > 0:
        return done(
            "R11",
            "table_sql",
            "unsupported",
            "s_table",
            reason_code="engine_unavailable",
            message="Questions about tables outside the semantic model are not available yet.",
        )
    if models_enabled:
        return done(
            "R12",
            "abstain",
            "unsupported",
            "models",
            reason_code="engine_unavailable",
            message="Model-assisted drafting is not available yet.",
        )
    msg = "I could not match this question to a metric you can see."
    if suggestions:
        msg += " Try asking about: " + ", ".join(suggestions[:5]) + "."
    return done("R13", "abstain", "abstained", "none", reason_code="not_understood", message=msg)
