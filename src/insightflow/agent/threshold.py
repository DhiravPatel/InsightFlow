"""Threshold and target extraction from cited clauses (§107, IF-SYS-106-V04).

Deterministic patterns first (IF-SYS-107-V01): a sentence that states a comparator
("must not exceed", "at most", "at least", "minimum of", ...), a number with a unit and,
optionally, a scope ("per outlet") and period ("per month", "in any week", "in a single day").
A model may be used later only to fill gaps; this module never asks one. Every extraction
keeps the exact quoted span so the threshold is cited, not paraphrased.

Unit reconciliation (V03): the threshold unit must match the metric unit (percent ↔ percent,
currency ↔ currency, count/quantity ↔ count); otherwise the caller abstains.
Conflicts (V02): different values from different documents (or versions) are all returned;
the caller shows them and never picks silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_MAX = (
    r"must not exceed|shall not exceed|should not exceed|not exceed|no more than|not more than"
    r"|at most|maximum of|max(?:imum)?|cap(?:ped)? at|up to|must not void more than"
    r"|may not void more than|more than"
)
_MIN = (
    r"at least|minimum of|no less than|not less than|must not fall below|not fall below"
    r"|min(?:imum)?"
)
_NUM = (
    r"(?P<cur>₹|rs\.?|inr)?\s?(?P<num>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\s?(?P<pct>%|percent)?"
)
_RULE = re.compile(rf"(?P<cmp>{_MAX}|{_MIN})\s+(?:a\s+|an\s+)?{_NUM}", re.IGNORECASE)
_PERIOD = [
    (re.compile(r"\b(?:per|each|every|in any|in a single|a)\s+day\b|\bdaily\b", re.I), "day"),
    (re.compile(r"\b(?:per|each|every|in any|in a single|a)\s+week\b|\bweekly\b", re.I), "week"),
    (re.compile(r"\b(?:per|each|every|in any|in a single|a)\s+month\b|\bmonthly\b", re.I), "month"),
    (
        re.compile(r"\b(?:per|each|every|in any|in a single|a)\s+quarter\b|\bquarterly\b", re.I),
        "quarter",
    ),
    (
        re.compile(r"\b(?:per|each|every|in any|in a single|a)\s+year\b|\bannual(?:ly)?\b", re.I),
        "year",
    ),
]
_TARGET_PERIOD = [
    (re.compile(r"\b(?:fy|financial year)\s*\d{4}\s*[-\u2013]\s*\d{2,4}\b", re.I), "fiscal_year"),
    (re.compile(r"\bquarter\b", re.I), "quarter"),
    (
        re.compile(
            r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{4}\b",
            re.I,
        ),
        "month",
    ),
]


@dataclass(frozen=True, slots=True)
class Threshold:
    value: Decimal
    unit: str  # percent | currency | count
    comparator: str  # lte (a maximum) | gte (a minimum)
    period: str | None
    scope_words: str
    quote: str


def _unit(m: re.Match[str], sentence: str) -> str:
    if m.group("pct"):
        return "percent"
    if m.group("cur"):
        return "currency"
    tail = sentence[m.end() : m.end() + 24].lower()
    return "currency" if re.match(r"\s*(rupees|inr)", tail) else "count"


def extract_thresholds(sentence: str) -> list[Threshold]:
    out = []
    for m in _RULE.finditer(sentence):
        try:
            value = Decimal(m.group("num").replace(",", ""))
        except InvalidOperation:
            continue
        cmp_text = m.group("cmp").lower()
        comparator = "gte" if re.fullmatch(_MIN, cmp_text, re.I) else "lte"
        period = next((p for rx, p in _PERIOD if rx.search(sentence)), None)
        scope = re.findall(
            r"\b(?:per|of (?:an?|every|each)|every|each)\s+([a-z]+)", sentence.lower()
        )
        out.append(
            Threshold(
                value, _unit(m, sentence), comparator, period, " ".join(scope), sentence.strip()
            )
        )
    return out


def target_period(sentence: str) -> str | None:
    return next((p for rx, p in _TARGET_PERIOD if rx.search(sentence)), None)


_TARGET_VALUE = re.compile(
    rf"target[^:]*:\s*(?P<cmp>at most|at least|up to|no more than)?\s*{_NUM}", re.IGNORECASE
)


def extract_target(sentence: str) -> Threshold | None:
    m = _TARGET_VALUE.search(sentence)
    if not m:
        return None
    value = Decimal(m.group("num").replace(",", ""))
    cmp_ = (m.group("cmp") or "").lower()
    comparator = "lte" if cmp_ in ("at most", "up to", "no more than") else "gte"
    return Threshold(
        value, _unit(m, sentence), comparator, target_period(sentence), "", sentence.strip()
    )


def units_compatible(threshold_unit: str, metric_unit: str | None) -> bool:
    if threshold_unit == "percent":
        return metric_unit == "percent"
    if threshold_unit == "currency":
        return metric_unit == "currency"
    return metric_unit in ("count", "quantity", "ratio", "duration")
