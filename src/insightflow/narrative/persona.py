"""Persona narrative styles (X.2, P-03, P-05, IF-SYS-108-V03, PT-03, LG-03).

Personas shape *presentation only*: which sentences to keep, how many movers to list, whether
to append definitions or the query summary. They never add numbers: every sentence comes from
the deterministic templates and is verified by the claim checker afterwards.

Jargon (P-05): frontline and team-lead answers must not contain abbreviations such as "MoM",
"YoY", "AOV" unless the question used the term; :func:`jargon_violations` is the lint.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from insightflow.narrative.templates import Composed
from insightflow.semantic.lint import ResolvedModel

JARGON: dict[str, frozenset[str]] = {
    "frontline": frozenset(
        {
            "MoM",
            "YoY",
            "QoQ",
            "WoW",
            "AOV",
            "ATV",
            "UPT",
            "GM",
            "GM%",
            "LFL",
            "SSSG",
            "MTD",
            "QTD",
            "YTD",
            "FYTD",
            "WTD",
            "CAC",
            "NRR",
            "ARR",
            "KPI",
            "pts",
            "p.p.",
        }
    ),
    "team_lead": frozenset({"MoM", "YoY", "QoQ", "WoW", "LFL", "SSSG", "CAC", "NRR", "ARR"}),
}
_PLAIN = {
    "MTD": "month to date",
    "QTD": "quarter to date",
    "YTD": "year to date",
    "WTD": "week to date",
    "FYTD": "financial year to date",
    "pts": "points",
}


@dataclass(frozen=True, slots=True)
class Styled:
    short: str
    full: str


def jargon_terms(
    persona: str, overrides: Mapping[str, Iterable[str]] | None = None
) -> frozenset[str]:
    if overrides and persona in overrides:
        return frozenset(overrides[persona])
    return JARGON.get(persona, frozenset())


def jargon_violations(
    text: str,
    persona: str,
    question: str,
    overrides: Mapping[str, Iterable[str]] | None = None,
) -> list[str]:
    asked = {t.lower() for t in re.findall(r"[\w%.]+", question)}
    found = []
    for term in sorted(jargon_terms(persona, overrides)):
        if term.lower() in asked:
            continue
        if re.search(rf"(?<![\w]){re.escape(term)}(?![\w])", text):
            found.append(term)
    return found


def _plain(
    text: str, persona: str, question: str, overrides: Mapping[str, Iterable[str]] | None
) -> str:
    for term in jargon_violations(text, persona, question, overrides):
        text = re.sub(rf"(?<![\w]){re.escape(term)}(?![\w])", _PLAIN.get(term, term.lower()), text)
    return text


def style(
    c: Composed,
    persona: str,
    model: ResolvedModel,
    *,
    question: str,
    metric_ids: list[str],
    ir_summary: str = "",
    jargon: Mapping[str, Iterable[str]] | None = None,
) -> Styled:
    short, full = c.short, c.full
    if persona == "frontline":
        short = short.split(". ")[0].rstrip(".") + "."
        full = short
    elif persona in ("finance",):
        defs = []
        for mid in metric_ids:
            m = model.model.metric(mid)
            if m is None:
                continue
            what = m.expression or (
                f"{m.numerator} / {m.denominator}" if m.type == "ratio" else m.type
            )
            filt = f" where {' and '.join(m.filters)}" if m.filters else ""
            defs.append(f"Definition: {m.label} v{m.version} = {m.type} of {what}{filt}.")
        full = "\n\n".join([short, *defs, c.full])
    elif persona == "analyst":
        full = "\n\n".join(p for p in (short, ir_summary, c.full) if p)
    elif persona in ("vp", "founder"):
        lead = "Summary: " if persona == "vp" else ""
        full = "\n\n".join([lead + short, c.full])
    return Styled(_plain(short, persona, question, jargon), _plain(full, persona, question, jargon))


def describe_ir(doc: object, model: ResolvedModel, windows: Mapping[str, str] | None = None) -> str:
    """Plain-words query summary for analysts (UI-01 "how calculated", SEC2-09 without SQL).

    ``windows`` maps node id to the resolved window label. Queries are lettered (A, B, ...)
    rather than numbered so that the summary itself carries no unverifiable numbers.
    """
    from insightflow.ir.document import IRDocument
    from insightflow.ir.nodes import MetricQuery

    assert isinstance(doc, IRDocument)
    windows = windows or {}
    parts = []
    queries = [nid for nid in sorted(doc.nodes) if doc.nodes[nid].node == "MetricQuery"]
    for letter, nid in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", queries, strict=False):
        n = doc.nodes[nid]
        assert isinstance(n, MetricQuery)
        bits = [f"metrics {', '.join(n.metrics)}"]
        if n.dimensions:
            bits.append(f"by {', '.join(n.dimensions)}")
        if n.filters:
            bits.append(
                "filters "
                + "; ".join(
                    f"{f.field.id} {f.op} {', '.join(str(v.value) for v in f.values)}"
                    for f in n.filters
                )
            )
        if nid in windows:
            bits.append(f"window {windows[nid]}")
        if n.time and n.time.grain != "none":
            bits.append(f"grain {n.time.grain}")
        if n.order:
            bits.append("order " + ", ".join(f"{o.field.id} {o.dir}" for o in n.order))
        if n.limit:
            bits.append(f"limit {n.limit}")
        parts.append(f"Query {letter}: " + "; ".join(bits) + ".")
    return " ".join(parts)
