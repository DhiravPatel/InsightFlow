"""Tier 0 deterministic question understanding (VIII.3 Tier 0, IX.5, Part XIX patterns).

Input is a :class:`NormalizedQuestion`; output is an :class:`Understanding` with the question
level (L0-L8), the detected cues, candidate IR, applied defaults and anything that needs a
clarification. No model is involved. Patterns implemented: P01 scalar, P02 filter, P04/P05
breakdown, P07/P08 top/bottom N, P10 threshold, P11 period comparison, P12 member comparison
(as filtered breakdown), P14 growth, P15 trend, P26 definition, P27 freshness; P20-P25 and
P28 are recognized for routing (their engines are later milestones); P32/P33/P37 abstain.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from insightflow.ir.document import IRDocument, check_invariants
from insightflow.ir.nodes import (
    Compare,
    FieldRef,
    Filter,
    MetricQuery,
    OrderBy,
    RelativeRange,
    TimeSpec,
    TypedLiteral,
)
from insightflow.normalize.normalizer import NormalizedQuestion
from insightflow.semantic.lint import ResolvedModel, normalize_term
from insightflow.valueindex.index import ValueIndex

Level = Literal["L0", "L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8"]

_CUES: dict[str, re.Pattern[str]] = {
    "why": re.compile(
        r"\b(why|what drove|reason for|explain (the )?(drop|increase|change|fall))\b"
    ),
    "anomaly": re.compile(r"\b(anything unusual|any spikes?|anomal\w*|kuch ajeeb)\b"),
    "brief": re.compile(r"\b(how are we doing|summary|overview|morning brief)\b"),
    "on_track": re.compile(r"\b(on track|will we hit|target poora|achieve (the )?target)\b"),
    "projection": re.compile(r"\b(projected|projection|forecast|expected by|estimate[ds]?)\b"),
    "doc": re.compile(
        r"\b(as per|according to|policy|sop|contract|breach\w*|violat\w*|over the limit)\b"
    ),
    "what_if": re.compile(r"\bwhat if\b"),
    "out_of_scope": re.compile(
        r"\b(competitors?|stock price|share price|weather|cricket|election|lottery)\b"
    ),
    "causal": re.compile(r"\b(impact of|caused by|effect of)\b"),
    "definition": re.compile(
        r"\b(what does (?P<a>.+?) mean|how is (?P<b>.+?) (calculated|defined|computed)"
        r"|definition of (?P<c>.+?))\s*(\?|$)"
    ),
    "freshness": re.compile(
        r"\b(how fresh|last updated|latest data|data (is )?as of|how old is the data)\b"
    ),
    "trend": re.compile(
        r"\b(trend|over time|daily|weekly|monthly|month by month|day by day|week by week)\b"
    ),
    "growth": re.compile(r"\b(growth|grew|change|changed|increase|drop|declined?)\b"),
    "compare": re.compile(r"\b(vs|compared|than)\b"),
    "top": re.compile(r"\b(top|highest|best|most|maximum)\b"),
    "bottom": re.compile(r"\b(bottom|lowest|worst|least|minimum)\b"),
    "breakdown": re.compile(r"\b(by|per|wise|across|each|every|split by|breakdown)\b"),
}
_GT = re.compile(r"\b(more than|greater than|above|over|at least|exceeding)\b")
_LT = re.compile(r"\b(less than|below|under|at most|fewer than)\b")
_GRAIN_WORDS = {
    "daily": "day",
    "day by day": "day",
    "weekly": "week",
    "week by week": "week",
    "monthly": "month",
    "month by month": "month",
}
_PERSONA_TIME: dict[str, RelativeRange | None] = {
    "frontline": RelativeRange(unit="day", phrase="today (persona default)"),
    "team_lead": RelativeRange(unit="day", phrase="today (persona default)"),
    "manager": RelativeRange(unit="week", phrase="this week (persona default)"),
    "vp": RelativeRange(unit="month", to_date=True, phrase="month to date (persona default)"),
    "founder": RelativeRange(unit="month", to_date=True, phrase="month to date (persona default)"),
    "finance": RelativeRange(unit="month", to_date=True, phrase="month to date (persona default)"),
    "analyst": None,  # analysts get no default (X.2): clarify
}


class _NoMetric:
    persona_default: tuple[str, ...] = ()


_NO_METRIC = _NoMetric()


@dataclass(frozen=True, slots=True)
class Clarification:
    slot: Literal["metric", "entity", "time", "scope"]
    reason: str
    options: tuple[tuple[str, str], ...]  # (label, value id)


@dataclass(slots=True)
class Understanding:
    level: Level
    cues: set[str] = field(default_factory=set)
    metrics: list[str] = field(default_factory=list)
    ungranted_terms: list[str] = field(default_factory=list)
    dimensions: list[str] = field(default_factory=list)
    filters: list[Filter] = field(default_factory=list)
    document: IRDocument | None = None
    clarification: Clarification | None = None
    assumptions: list[str] = field(default_factory=list)
    metric_confidence: float = 0.0
    value_quality: float = 1.0
    definition_of: str | None = None
    notes: list[str] = field(default_factory=list)
    unknown_terms: list[str] = field(default_factory=list)


def _ngrams(tokens: list[str], max_n: int = 4) -> list[tuple[int, int, str]]:
    out = []
    for n in range(min(max_n, len(tokens)), 0, -1):
        for i in range(len(tokens) - n + 1):
            out.append((i, i + n, " ".join(tokens[i : i + n])))
    return out


def _singular(term: str) -> str:
    return term[:-1] if term.endswith("s") and not term.endswith("ss") else term


class Tier0Parser:
    def __init__(self, model: ResolvedModel) -> None:
        self.model = model
        self.vocab = dict(model.vocabulary)
        self.ambiguous = dict(model.clarification_rules)

    def _label(self, any_id: str) -> str:
        m = self.model.model.metric(any_id)
        if m is not None:
            return m.label
        d = self.model.model.dimension(any_id)
        return (d.label or d.id) if d is not None else any_id

    def _terms(self, tokens: list[str]) -> tuple[dict[int, tuple[str, list[str]]], set[int]]:
        """Map token positions to vocabulary hits: start -> (kind, ids). Longest match wins."""
        self._ends: dict[int, int] = {}
        hits: dict[int, tuple[str, list[str]]] = {}
        used: set[int] = set()
        for a, b, text in _ngrams(tokens):
            if set(range(a, b)) & used:
                continue
            term = normalize_term(text)
            for cand in (term, _singular(term)):
                if cand in self.vocab:
                    hits[a] = ("one", [self.vocab[cand]])
                elif cand in self.ambiguous:
                    hits[a] = ("ambiguous", list(self.ambiguous[cand]))
                else:
                    continue
                used |= set(range(a, b))
                self._ends[a] = b
                break
        return hits, used

    def parse(
        self,
        q: NormalizedQuestion,
        *,
        persona: str,
        allowed_metrics: frozenset[str],
        allowed_dimensions: frozenset[str],
        values: ValueIndex | None = None,
        tenant_id: str = "",
        allowed_keys: Mapping[str, frozenset[Any]] | None = None,
        known_words: frozenset[str] = frozenset(),
    ) -> Understanding:
        text = q.text
        cues = {name for name, rx in _CUES.items() if rx.search(text)}
        if q.future:
            cues.add("future")
        u = Understanding(level="L1", cues=cues)

        # Level from cues (IX.5). Promotion to L6 only on explicit "why" (LV-05).
        if cues & {"out_of_scope", "what_if", "causal"} or (
            "future" in cues and not cues & {"on_track", "projection"}
        ):
            u.level = "L0"
            return u
        if "definition" in cues:
            m = _CUES["definition"].search(text)
            raw = (
                next((g for g in (m.group("a"), m.group("b"), m.group("c")) if g), "") if m else ""
            )
            hits, _ = self._terms(raw.split())
            ids = [i for kind, ids in hits.values() for i in ids if self.model.model.metric(i)]
            u.definition_of = ids[0] if len(ids) == 1 else None
            u.metrics = ids
            u.level = "L1"
            return u

        tokens = text.split()
        hits, _used = self._terms(tokens)
        time_tokens: set[int] = set()
        for t in q.times:
            lo = len(text[: t.start].split())
            time_tokens |= set(range(lo, lo + len(t.phrase.split())))

        # Metrics and dimensions from vocabulary (respecting the principal's grants).
        metrics: list[str] = []
        dims_mentioned: list[tuple[int, str]] = []
        ambiguous_metric: list[str] = []
        for pos in sorted(hits):
            kind, ids = hits[pos]
            mids = [i for i in ids if self.model.model.metric(i)]
            dids = [i for i in ids if self.model.model.dimension(i)]
            if kind == "ambiguous" and len(mids) > 1:
                visible = [m for m in mids if m in allowed_metrics]
                preferred = [
                    m
                    for m in visible
                    if persona in (self.model.model.metric(m) or _NO_METRIC).persona_default
                ]
                if len(preferred) == 1:
                    metrics.append(preferred[0])
                    u.assumptions.append(
                        f"'{tokens[pos]}' read as {self._label(preferred[0])} "
                        f"(default for your role)"
                    )
                elif len(visible) == 1:
                    metrics.append(visible[0])
                elif visible:
                    ambiguous_metric = visible
                else:
                    u.ungranted_terms.append(tokens[pos])
                continue
            for mid in mids:
                (metrics.append(mid) if mid in allowed_metrics else u.ungranted_terms.append(mid))
            for did in dids:
                if did in allowed_dimensions:
                    dims_mentioned.append((pos, did))
                else:
                    u.ungranted_terms.append(did)
        metrics = list(dict.fromkeys(metrics))
        if ambiguous_metric:
            u.clarification = Clarification(
                "metric",
                "several metrics match this wording and give different numbers",
                tuple((self._label(m), m) for m in ambiguous_metric[:5]),
            )
        u.metrics = metrics
        u.metric_confidence = 1.0 if metrics and not ambiguous_metric else 0.0
        if q.corrections:
            u.metric_confidence *= 0.9
            u.assumptions.append(
                "spelling corrected: "
                + ", ".join(f"{c.original} → {c.corrected}" for c in q.corrections)
            )

        # Level cues that route to engines not built yet still need the metric list.
        if cues & {"why", "anomaly"}:
            u.level = "L6"
        elif cues & {"on_track", "projection"}:
            u.level = "L7"
        elif "doc" in cues:
            u.level = "L8" if metrics else "L1"
        elif "brief" in cues:
            u.level = "L5"
        if (
            u.level in ("L6", "L7", "L8")
            or "brief" in cues
            or "freshness" in cues
            or u.clarification
        ):
            return u

        # Breakdown dimensions: after by/per/wise, or the noun of a ranking ("top 5 outlets").
        breakdown: list[str] = []
        for pos, did in dims_mentioned:
            prev = tokens[pos - 1] if pos > 0 else ""
            nxt = tokens[pos + 1] if pos + 1 < len(tokens) else ""
            plural_subject = tokens[pos].endswith("s") and (
                pos == 0
                or prev
                in ("which", "what", "kaun", "kaunsa", "konsa", "kaunse", "list", "all", "show")
            )
            after_and = prev in ("and", ",") and any(
                p < pos and d in breakdown for p, d in dims_mentioned
            )
            if (
                after_and
                or prev in ("by", "per", "across", "each", "every", "which", "kaunsa", "konsa")
                or nxt == "wise"
                or cues & {"top", "bottom"}
                or plural_subject
                or _GT.search(text)
                or _LT.search(text)
            ):
                breakdown.append(did)
        breakdown = list(dict.fromkeys(breakdown))[:2]

        # Dimension values (P02), with negation -> exclusion (ACC-M24).
        # Value spans may overlap dimension words ("Item 07") unless the word is a breakdown.
        skip = set(time_tokens)
        for pos, (_kind, ids) in hits.items():
            is_metric = any(self.model.model.metric(i) for i in ids)
            is_breakdown = any(i in breakdown for i in ids)
            if is_metric or is_breakdown:
                skip |= set(range(pos, self._ends.get(pos, pos + 1)))
        value_dims = [
            d.id for d in self.model.model.dimensions if d.indexable and d.id in allowed_dimensions
        ]
        by_dim: dict[str, tuple[list[str], bool]] = {}
        scanned = (
            values.scan(tenant_id, tokens, value_dims, allowed_keys=allowed_keys, skip=skip)
            if values is not None and value_dims
            else []
        )
        if scanned:
            for sm in scanned:
                if sm.lookup.status == "ambiguous":
                    u.clarification = Clarification(
                        "entity",
                        f"'{sm.text}' matches several values",
                        tuple(
                            (f"{m.value} ({self._label(m.dimension)})", m.dimension)
                            for m in sm.lookup.matches
                        ),
                    )
                    return u
                best = sm.lookup.best
                assert best is not None
                if best.method in ("fuzzy", "partial"):
                    u.value_quality = min(u.value_quality, best.score)
                    u.assumptions.append(
                        f"'{sm.text}' matched {self._label(best.dimension)} '{best.value}'"
                    )
                window = tokens[max(0, sm.start_token - 2) : sm.start_token]
                negated = any(
                    w in q.negations or w in ("not", "excluding", "except", "without", "bina")
                    for w in window
                )
                vals, neg = by_dim.get(best.dimension, ([], negated))
                vals.append(best.value)
                by_dim[best.dimension] = (vals, neg or negated)
        # ACC-M04: a word that looks like a filter value is never silently ignored.
        proper_nouns = {w.lower() for w in re.findall(r"\b[A-Z][\w]+", q.original)}
        ignored: list[str] = []
        consumed = set(skip)
        for sm in scanned:
            consumed |= set(range(sm.start_token, sm.end_token))
        for n in q.numbers:
            lo = len(text[: n.start].split())
            consumed |= set(range(lo, lo + len(n.text.split())))
        for i, tok in enumerate(tokens):
            known = tok in known_words or (tok.endswith("s") and tok[:-1] in known_words)
            if i in consumed or not tok.isalpha() or len(tok) < 4 or known:
                continue
            options = (
                values.suggest(tenant_id, tok, value_dims, allowed_keys=allowed_keys)
                if values is not None and value_dims
                else ()
            )
            if options:
                u.clarification = Clarification(
                    "entity",
                    f"I could not find '{tok}'. Did you mean one of these?",
                    tuple(
                        (f"{m.value} ({self._label(m.dimension)})", m.dimension) for m in options
                    ),
                )
                return u
            prev = tokens[i - 1] if i > 0 else ""
            if tok in proper_nouns or prev in ("for", "of", "in", "at", "from", "ka", "ki", "ke"):
                u.unknown_terms.append(tok)  # looks like a value we cannot ground (ACC-M04)
            else:
                ignored.append(tok)
        if ignored:
            u.assumptions.append("ignored words: " + ", ".join(ignored[:5]))
            u.metric_confidence *= 0.9

        filters: list[Filter] = []
        for dim, (vals, neg) in by_dim.items():
            lits = tuple(TypedLiteral(type="string", value=v) for v in dict.fromkeys(vals))
            op = ("ne" if neg else "eq") if len(lits) == 1 else ("not_in" if neg else "in")
            filters.append(Filter(field=FieldRef(kind="dimension", id=dim), op=op, values=lits))
            if len(lits) > 1 and not neg and dim not in breakdown and "compare" in cues:
                breakdown.append(dim)  # P12 member comparison: X vs Y -> filtered breakdown
        u.filters = filters
        u.dimensions = breakdown

        if not metrics:
            return u

        # Time (explicit, else persona default, else clarify).
        time_ranges = [t.range for t in q.times]
        for t in q.times:
            u.assumptions.extend(t.notes)
        if not time_ranges:
            default = _PERSONA_TIME.get(persona)
            if default is None:
                u.clarification = Clarification(
                    "time",
                    "which period should I use?",
                    (
                        ("Today", "today"),
                        ("This week", "this_week"),
                        ("This month", "this_month"),
                        ("Last month", "last_month"),
                    ),
                )
                return u
            time_ranges = [default]
            u.assumptions.append(f"time: {default.phrase}")

        grain = "none"
        if "trend" in cues:
            grain = next((g for w, g in _GRAIN_WORDS.items() if re.search(rf"\b{w}\b", text)), "")
            if not grain:
                unit = getattr(time_ranges[0], "unit", "month")
                grain = (
                    "day"
                    if unit in ("day", "week", "month")
                    else ("week" if "quarter" in unit else "month")
                )
                u.assumptions.append(f"trend shown by {grain}")

        # Ranking and threshold.
        order: tuple[OrderBy, ...] = ()
        limit = None
        numbers = [
            n
            for n in q.numbers
            if n.value == n.value.to_integral_value()
            and 0 < n.value <= 1000
            and not n.scaled
            and n.currency is None
        ]
        if cues & {"top", "bottom"} and breakdown:
            desc = "top" in cues and not (
                "bottom" in cues and text.index("bottom") < text.index("top")
            )
            order = (
                OrderBy(
                    field=FieldRef(kind="metric", id=metrics[0]), dir="desc" if desc else "asc"
                ),
            )
            if numbers:
                limit = int(numbers[0].value)
            else:
                plural = any(
                    tokens[pos].endswith("s") for pos, did in dims_mentioned if did in breakdown
                )
                limit = 5 if plural else 1
                u.assumptions.append(f"showing the {'top' if desc else 'bottom'} {limit}")
        metric_filters: list[Filter] = []
        thr = [n for n in q.numbers if n.scaled or n.currency or n.value > 1000] or (
            [n for n in q.numbers if numbers and n is not numbers[0]] if limit else list(q.numbers)
        )
        for rx, op in ((_GT, "gt"), (_LT, "lt")):
            m = rx.search(text)
            if m and thr and breakdown:
                value = next((n.value for n in thr if n.start > m.start()), None)
                if value is not None:
                    lit = parse_number_literal(value)
                    metric_filters.append(
                        Filter(field=FieldRef(kind="metric", id=metrics[0]), op=op, values=(lit,))
                    )

        def query(rng: Any) -> MetricQuery:
            return MetricQuery(
                metrics=tuple(metrics[:8]),
                dimensions=tuple(breakdown),
                filters=tuple(filters + metric_filters),
                time=TimeSpec(range=rng, grain=grain),
                order=order,
                limit=limit,
            )

        compare_mode = None
        if len(time_ranges) >= 2 and "compare" in cues:
            compare_mode = "pct"
            base_rng, other_rng = time_ranges[0], time_ranges[1]
            if (
                isinstance(base_rng, RelativeRange)
                and isinstance(other_rng, RelativeRange)
                and base_rng.unit == other_rng.unit
                and 0 in (base_rng.offset, other_rng.offset)
                and base_rng.unit not in ("hour", "day")
                and not (base_rng.to_date and other_rng.to_date)
            ):
                # ACC-M12: a running period is compared on equal elapsed time by default.
                base_rng = base_rng.model_copy(update={"to_date": True})
                other_rng = other_rng.model_copy(update={"to_date": True})
                u.assumptions.append("periods compared on equal elapsed time (to date)")
        elif (
            "growth" in cues and len(time_ranges) == 1 and isinstance(time_ranges[0], RelativeRange)
        ):
            compare_mode = "pct"
            r0 = time_ranges[0]
            running = r0.offset == 0 and r0.unit not in ("hour", "day") and not r0.to_date
            if running:  # ACC-M12: compare a running period on equal elapsed time
                r0 = r0.model_copy(update={"to_date": True})
                u.assumptions.append("periods compared on equal elapsed time (to date)")
            base_rng = r0
            other_rng = RelativeRange(
                unit=r0.unit,
                offset=r0.offset - r0.count,
                count=r0.count,
                to_date=r0.to_date,
                phrase="previous period",
            )
            u.assumptions.append("compared with the previous period of the same length")
        elif len(time_ranges) >= 2:
            u.clarification = Clarification(
                "time",
                "two periods were mentioned; compare them or use one?",
                (("Compare the two periods", "compare"), ("Use the first period", "first")),
            )
            return u
        if compare_mode:
            nodes: dict[str, Any] = {
                "n1": Compare(base="n2", other="n3", mode=compare_mode),
                "n2": query(base_rng),
                "n3": query(other_rng),
            }
            u.level = "L4"
        else:
            nodes = {"n1": query(time_ranges[0])}
            u.level = (
                "L5"
                if grain != "none"
                else "L3"
                if (order or metric_filters)
                else "L2"
                if breakdown
                else "L1"
            )
        doc = IRDocument(root="n1", nodes=nodes)
        check_invariants(doc)
        u.document = doc
        return u


def parse_number_literal(value: Decimal) -> TypedLiteral:
    if value == value.to_integral_value():
        return TypedLiteral(type="integer", value=int(value))
    return TypedLiteral(type="decimal", value=str(value))
