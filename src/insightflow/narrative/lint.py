"""Narrative linguistic lint (IF-SYS-104-V05, LV-02).

Descriptive answers state what was observed; they never assert a cause. Causal wording is only
allowed inside a hypothesis explicitly labelled as such (L6 decomposition answers, M15).
"""

from __future__ import annotations

import re

CAUSAL = (
    "because",
    "due to",
    "caused by",
    "driven by",
    "as a result of",
    "led to",
    "leads to",
    "thanks to",
    "owing to",
    "the reason",
    "resulted in",
    "results in",
    "the cause",
)
_CAUSAL_RE = re.compile(r"(?<![\w])(" + "|".join(re.escape(c) for c in CAUSAL) + r")(?![\w])", re.I)
_HYPOTHESIS = re.compile(r"^\s*(?:hypothesis|possible explanation|to investigate)\b", re.I)


def causal_violations(text: str) -> list[str]:
    """Causal phrases used outside a sentence labelled as a hypothesis."""
    found: list[str] = []
    for line in re.split(r"(?<=[.!?])\s+|\n+", text):
        if _HYPOTHESIS.match(line):
            continue
        found += [m.group(1).lower() for m in _CAUSAL_RE.finditer(line)]
    return found
