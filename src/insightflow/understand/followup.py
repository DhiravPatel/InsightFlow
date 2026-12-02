"""Follow-up questions (Part XIX P34): "and last month?", "only the top 3", "what about orders?".

The previous turn's answered IR is the base; the follow-up replaces exactly the slots it names
and keeps the rest (metric, dimensions, filters, time, order). Nothing here authorizes
anything: the resulting IR goes through policy, compilation and checks like any question, and
the conversation state it came from is scoped to the same tenant, user and policy (v1 §31).

Applied only when the question could not stand alone (no metric of its own), or when it
starts with an explicit follow-up marker ("what about", "aur", "only", ...). A complete
question is never rewritten.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from insightflow.ir.document import IRDocument, check_invariants
from insightflow.ir.nodes import Compare, FieldRef, MetricQuery, OrderBy, RelativeRange, TimeSpec
from insightflow.normalize.normalizer import NormalizedQuestion
from insightflow.understand.parser import Understanding

_MARKER = re.compile(
    r"^(and|aur|or|what about|how about|only|sirf|bas|just|now|ab|same for|wahi|also|bhi"
    r"|compare|show it|show that|break it|break that|split it|split that|uska|iska|isko|usko"
    r"|and what about|and for|vahi|yehi)\b"
)
# IF-SYS-030: "compare it with last year", "pichle saal se compare karo", "vs last month".
_COMPARE = re.compile(r"\b(compare\w*|vs|versus|against|se compare|mukable|tulna)\b")
# "why?", "kyun?", "why did it drop?": a diagnostic of the previous answer (L6). Only when
# every word is one of these: "why do customers prefer blue?" stays a question of its own.
_WHY_START = {"why", "kyun", "kyon", "kyu", "kyo", "aisa"}
_WHY_WORDS = _WHY_START | {
    "did", "does", "it", "that", "this", "drop", "dropped", "rise", "rose", "fall", "fell", "go",
    "went", "up", "down", "change", "changed", "increase", "decrease", "happen", "happened", "so",
    "is", "hua", "ho", "gaya", "gayi", "kam", "zyada", "badha", "ghata", "uska", "iska", "karan",
    "the", "number", "?", "!", ".",
}  # fmt: skip


def is_why_followup(text: str) -> bool:
    words = text.lower().split()
    return bool(words) and words[0] in _WHY_START and all(w in _WHY_WORDS for w in words)


_GRAIN_WORDS = {
    "daily": "day",
    "day by day": "day",
    "din wise": "day",
    "weekly": "week",
    "week by week": "week",
    "hafte wise": "week",
    "monthly": "month",
    "month by month": "month",
    "mahine wise": "month",
    "quarterly": "quarter",
}
_TREND = re.compile(r"\b(trend|over time|as a trend|trend dikhao)\b")
#: "last year" after a month/quarter/week/day question means the same period last year.
_PER_YEAR = {"month": 12, "quarter": 4, "week": 52, "day": 364, "fiscal_quarter": 4}
MAX_LIMIT = 1000


@dataclass(frozen=True, slots=True)
class FollowUp:
    document: IRDocument
    changed: tuple[str, ...]  # slots replaced, e.g. ("time",)
    #: "why?": explain the previous answer's change (agentic L6) instead of re-running it.
    why: bool = False
    notes: tuple[str, ...] = ()


def _queries(doc: IRDocument) -> tuple[MetricQuery, ...] | None:
    root = doc.nodes[doc.root]
    if isinstance(root, MetricQuery):
        return (root,)
    if isinstance(root, Compare):
        a, b = doc.nodes[root.base], doc.nodes[root.other]
        if isinstance(a, MetricQuery) and isinstance(b, MetricQuery):
            return (a, b)
    return None


def _rebuild(doc: IRDocument, queries: tuple[MetricQuery, ...]) -> IRDocument:
    root = doc.nodes[doc.root]
    if isinstance(root, Compare) and len(queries) == 2:
        nodes = dict(doc.nodes)
        nodes[root.base], nodes[root.other] = queries
        return IRDocument(root=doc.root, nodes=nodes)
    return IRDocument(root="n1", nodes={"n1": queries[0]})


def resolve(
    u: Understanding, q: NormalizedQuestion, previous: IRDocument | None
) -> FollowUp | None:
    """The previous IR with this turn's slots applied, or ``None`` if this is not a follow-up."""
    if previous is not None and is_why_followup(q.text) and not u.metrics:
        if _queries(previous) is None:
            return None
        return FollowUp(previous, ("question",), why=True)
    if previous is None or u.level in ("L0", "L6", "L7", "L8") or u.clarification is not None:
        return None
    if u.definition_of is not None or u.unmodelled or u.unknown_terms or u.ungranted_terms:
        return None
    base = _queries(previous)
    if base is None:
        return None
    marker = bool(_MARKER.match(q.text.strip()))
    if u.metrics and not marker:
        return None  # a question with its own metric stands alone

    text = q.text.strip()
    if _COMPARE.search(text) and q.times and not u.metrics and not u.dimensions:
        return _compare(base, q.times[0].range, "growth" in u.cues)

    changed: list[str] = []
    notes: list[str] = []
    out = list(base)
    if u.metrics:
        if u.dimensions or q.times:
            return None  # a new metric with new slots is a new question, not a slot change
        new = tuple(u.metrics[:8])
        old_first = base[0].metrics[0]

        def swap(m: MetricQuery) -> MetricQuery:
            order = tuple(
                OrderBy(field=FieldRef(kind="metric", id=new[0]), dir=o.dir)
                if o.field.kind == "metric" and o.field.id == old_first
                else o
                for o in m.order
                if o.field.kind != "metric" or o.field.id == old_first
            )
            filters = tuple(f for f in m.filters if f.field.kind != "metric")
            return m.model_copy(update={"metrics": new, "order": order, "filters": filters})

        out = [swap(m) for m in out]
        changed.append("metric")
    grain = next((g for w, g in _GRAIN_WORDS.items() if re.search(rf"\b{w}\b", text)), None)
    if (grain or _TREND.search(text)) and not u.metrics and out[0].time is not None:
        first = out[0]
        if grain is None:
            unit = getattr(first.time.range, "unit", "month") if first.time else "month"
            grain = "day" if unit in ("day", "week", "month") else (
                "week" if "quarter" in unit else "month"
            )  # fmt: skip
            notes.append(f"trend shown by {grain}")
        assert first.time is not None
        out = [first.model_copy(update={"time": first.time.model_copy(update={"grain": grain}),
                                        "order": (), "limit": None})]  # fmt: skip
        changed.append("grain")
    if q.times and not u.metrics:
        rng = q.times[0].range
        first = out[0]
        time = first.time.model_copy(update={"range": rng}) if first.time else TimeSpec(range=rng)
        out = [first.model_copy(update={"time": time})]
        changed.append("time")  # a new period replaces a comparison with one period
    if u.dimensions and not u.metrics:
        dims = tuple(u.dimensions)
        out = [
            m.model_copy(
                update={
                    "dimensions": dims,
                    "order": tuple(o for o in m.order if o.field.kind == "metric"),
                }
            )
            for m in out
        ]
        changed.append("dimensions")
    if u.filters and not u.metrics:
        named = {f.field.id for f in u.filters}
        out = [
            m.model_copy(
                update={
                    "filters": tuple(f for f in m.filters if f.field.id not in named)
                    + tuple(u.filters)
                }
            )
            for m in out
        ]
        changed.append("filters")
    if u.cues & {"top", "bottom"} and not u.metrics:
        n = next(
            (
                int(x.value)
                for x in q.numbers
                if x.value == x.value.to_integral_value() and 0 < x.value <= MAX_LIMIT
            ),
            None,
        )
        if not out[0].dimensions:
            return None  # "top 3" of a single total means nothing
        desc = "bottom" not in u.cues
        updated = []
        for m in out:
            order = m.order or (
                OrderBy(
                    field=FieldRef(kind="metric", id=m.metrics[0]), dir="desc" if desc else "asc"
                ),
            )
            if m.order and ("top" in u.cues) != ("bottom" in u.cues):
                order = tuple(
                    o.model_copy(update={"dir": "desc" if desc else "asc"})
                    if o.field.kind == "metric"
                    else o
                    for o in m.order
                )
            updated.append(m.model_copy(update={"order": order, "limit": n or m.limit or 5}))
        out = updated
        changed.append("limit")
    if not changed:
        return None
    doc = (
        _rebuild(previous, tuple(out))
        if len(out) == len(base)
        else IRDocument(root="n1", nodes={"n1": out[0]})
    )
    check_invariants(doc)
    return FollowUp(doc, tuple(changed), notes=tuple(notes))


def _compare(base: tuple[MetricQuery, ...], rng: Any, growth: bool) -> FollowUp | None:
    """The previous query against another period: Compare(previous period, new period)."""
    first = base[0]
    if first.time is None or first.time.range is None:
        return None
    prev = first.time.range
    notes: list[str] = []
    other = rng
    if (
        isinstance(prev, RelativeRange)
        and isinstance(rng, RelativeRange)
        and rng.unit in ("year", "fiscal_year")
        and rng.offset == -1
        and prev.unit in _PER_YEAR
    ):  # "compare it with last year" after "this month": the same month last year
        other = prev.model_copy(
            update={"offset": prev.offset - _PER_YEAR[prev.unit] * prev.count,
                    "phrase": "same period last year"}
        )  # fmt: skip
        notes.append("'last year' read as the same period last year")
    a = first
    if (
        isinstance(prev, RelativeRange)
        and isinstance(other, RelativeRange)
        and prev.offset == 0
        and not prev.to_date
        and prev.unit not in ("hour", "day")
    ):  # ACC-M12: a running period is compared on equal elapsed time
        a = first.model_copy(
            update={
                "time": first.time.model_copy(
                    update={"range": prev.model_copy(update={"to_date": True})}
                )
            }
        )
        other = other.model_copy(update={"to_date": True})
        notes.append("periods compared on equal elapsed time (to date)")
    assert a.time is not None
    b = first.model_copy(update={"time": a.time.model_copy(update={"range": other})})
    doc = IRDocument(
        root="n1",
        nodes={
            "n1": Compare(base="n2", other="n3", mode="pct" if growth else "abs"),
            "n2": a,
            "n3": b,
        },
    )
    check_invariants(doc)
    return FollowUp(doc, ("comparison",), notes=tuple(notes))
