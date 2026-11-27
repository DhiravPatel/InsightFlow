"""Confidence calibration (IF-SYS-111-V02..V04, ACC-M16, XI.3).

Isotonic regression by pool-adjacent-violators (PAV), fitted per route on (raw score, correct)
pairs from golden-corpus runs. ``apply`` maps a raw score to the calibrated probability of being
correct; it returns ``None`` for a route with too little support, so callers fall back to the
uncalibrated, medium-capped band instead of pretending. Expected calibration error (ECE) is
reported for every fit, and re-fitting is recommended when ECE drifts above 0.05 (V04).
"""

from __future__ import annotations

import bisect
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field

MIN_SUPPORT = 30
#: A fit that has seen (almost) no wrong answers cannot say where errors happen; it would
#: rate every answer "high". Such a route stays uncalibrated (capped at medium, ADR-019/028).
MIN_FAILURES = 10


def pav(points: Sequence[tuple[float, int]]) -> list[tuple[float, float, int]]:
    """Isotonic fit. Returns blocks (upper score, calibrated value, count), increasing.

    Equal scores are pooled first: isotonic regression is a function of the score, so all
    outcomes at one score share one calibrated value (the heuristic score is coarse and ties
    are the common case).
    """
    agg: dict[float, list[float]] = {}
    for x, y in points:
        a = agg.setdefault(x, [0.0, 0.0])
        a[0] += float(y)
        a[1] += 1.0
    blocks: list[list[float]] = []  # [sum_y, count, max_x]
    for x in sorted(agg):
        blocks.append([agg[x][0], agg[x][1], x])
        while len(blocks) >= 2 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            s, c, mx = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += c
            blocks[-1][2] = mx
    return [(b[2], b[0] / b[1], int(b[1])) for b in blocks]


def ece(points: Sequence[tuple[float, int]], bins: int = 10) -> float:
    """Expected calibration error of (probability, outcome) pairs."""
    if not points:
        return 0.0
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(bins)]
    for p, y in points:
        buckets[min(int(p * bins), bins - 1)].append((p, y))
    total = len(points)
    return sum(
        abs(sum(p for p, _ in b) / len(b) - sum(y for _, y in b) / len(b)) * len(b) / total
        for b in buckets
        if b
    )


@dataclass
class Calibration:
    blocks: dict[str, list[tuple[float, float, int]]] = field(default_factory=dict)
    support: dict[str, int] = field(default_factory=dict)
    ece_by_route: dict[str, float] = field(default_factory=dict)

    @property
    def version(self) -> str:
        body = json.dumps({"b": self.blocks, "s": self.support}, sort_keys=True)
        return "iso-" + hashlib.sha256(body.encode()).hexdigest()[:10]

    @classmethod
    def fit(cls, samples: Sequence[tuple[str, float, int]]) -> Calibration:
        cal = cls()
        routes = sorted({r for r, _, _ in samples})
        for route in routes:
            pts = [(s, y) for r, s, y in samples if r == route]
            cal.support[route] = len(pts)
            if len(pts) < MIN_SUPPORT or sum(1 for _, y in pts if not y) < MIN_FAILURES:
                continue
            cal.blocks[route] = pav(pts)
            cal.ece_by_route[route] = round(ece([(cal._lookup(route, s), y) for s, y in pts]), 4)
        return cal

    def _lookup(self, route: str, score: float) -> float:
        blocks = self.blocks[route]
        idx = bisect.bisect_left([b[0] for b in blocks], score)
        return blocks[min(idx, len(blocks) - 1)][1]

    def apply(self, route: str, score: float) -> float | None:
        key = (
            "semantic"
            if route in ("cache", "verified_query") and "semantic" in self.blocks
            else route
        )
        if key not in self.blocks:
            return None
        return self._lookup(key, score)

    def to_json(self) -> str:
        return json.dumps(
            {"blocks": self.blocks, "support": self.support, "ece": self.ece_by_route},
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: str) -> Calibration:
        d = json.loads(text)
        return cls(
            {k: [tuple(b) for b in v] for k, v in d["blocks"].items()},
            d["support"],
            d.get("ece", {}),
        )
