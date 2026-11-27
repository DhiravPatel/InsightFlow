"""Claim extraction recall on the hand-labelled corpus (M10 exit; target >= 99.5%).

The corpus was written in the same change as the extractor fixes it exposed, so it is a
development set, not an independent held-out set (disclosed in docs/PROGRESS.md).
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from pathlib import Path

import yaml

from insightflow.claims.checker import extract

CORPUS = Path(__file__).parents[2] / "fixtures" / "claims" / "extraction_corpus.yaml"


def _norm(v: object) -> str:
    return str(Decimal(str(v)).normalize())


def test_extraction_recall_and_precision() -> None:
    cases = yaml.safe_load(CORPUS.read_text(encoding="utf-8"))["cases"]
    expected = found = false_pos = 0
    misses = []
    for case in cases:
        claims = extract(case["text"])
        got = Counter(_norm(c.value) for c in claims if c.kind == "number")
        want = Counter(_norm(v) for v in case["numbers"])
        expected += sum(want.values())
        found += sum((got & want).values())
        false_pos += sum((got - want).values())
        if got != want:
            misses.append((case["text"], dict(want), dict(got)))
        dates = sorted(str(c.value) for c in claims if c.kind == "date")
        assert dates == sorted(case.get("dates", [])), case["text"]
    recall = found / expected
    assert len(cases) >= 70 and expected >= 90
    assert recall >= 0.995, misses
    assert false_pos == 0, misses
