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
from pathlib import Path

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
    return [(hi, v, n) for _, hi, v, n in _pav(points)]


def _pav(points: Sequence[tuple[float, int]]) -> list[tuple[float, float, float, int]]:
    """``pav`` with each block's lowest score too: (lowest, upper, calibrated value, count)."""
    agg: dict[float, list[float]] = {}
    for x, y in points:
        a = agg.setdefault(x, [0.0, 0.0])
        a[0] += float(y)
        a[1] += 1.0
    blocks: list[list[float]] = []  # [sum_y, count, max_x, min_x]
    for x in sorted(agg):
        blocks.append([agg[x][0], agg[x][1], x, x])
        while len(blocks) >= 2 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            s, c, mx, _ = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += c
            blocks[-1][2] = mx
    return [(b[3], b[2], b[0] / b[1], int(b[1])) for b in blocks]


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
    #: Where the fit came from (shown in confidence reasons): e.g. "golden corpus (builtin)".
    source: str = ""
    #: Lowest raw score seen per route. Isotonic regression says nothing below it (a score
    #: no fitted answer had, e.g. after a failed check), so such a score stays uncalibrated
    #: instead of inheriting the first block's probability. Absent in older files: no bound.
    lower: dict[str, float] = field(default_factory=dict)
    #: Lowest raw score seen in each block, per route. A score between two blocks (above one
    #: block's highest score, below the next block's lowest) was never seen by the fit; it
    #: takes the lower block's value, the conservative end of what a monotone fit allows
    #: (ADR-063). Absent in older files: such a score takes the upper block, as before.
    starts: dict[str, list[float]] = field(default_factory=dict)

    @property
    def version(self) -> str:
        doc: dict[str, object] = {"b": self.blocks, "s": self.support}
        if self.starts:  # older files keep their version
            doc["g"] = self.starts
        body = json.dumps(doc, sort_keys=True)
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
            fitted = _pav(pts)
            cal.blocks[route] = [(hi, v, n) for _, hi, v, n in fitted]
            cal.starts[route] = [lo for lo, *_ in fitted]
            cal.lower[route] = min(s for s, _ in pts)
            cal.ece_by_route[route] = round(ece([(cal._lookup(route, s), y) for s, y in pts]), 4)
        return cal

    def _lookup(self, route: str, score: float) -> float:
        blocks = self.blocks[route]
        idx = min(bisect.bisect_left([b[0] for b in blocks], score), len(blocks) - 1)
        starts = self.starts.get(route)
        if starts and idx > 0 and score < starts[idx]:  # a gap the fit never saw
            idx -= 1
        return blocks[idx][1]

    def apply(self, route: str, score: float) -> float | None:
        key = (
            "semantic"
            if route in ("cache", "verified_query") and "semantic" in self.blocks
            else route
        )
        if key not in self.blocks or score < self.lower.get(key, float("-inf")):
            return None
        return self._lookup(key, score)

    def to_json(self, **meta: object) -> str:
        doc: dict[str, object] = {
            "blocks": self.blocks,
            "support": self.support,
            "ece": self.ece_by_route,
        }
        if self.source:
            doc["source"] = self.source
        if self.lower:
            doc["lower"] = self.lower
        if self.starts:
            doc["starts"] = self.starts
        if meta:
            doc["meta"] = meta
        return json.dumps(doc, sort_keys=True, indent=1)

    @classmethod
    def from_json(cls, text: str) -> Calibration:
        d = json.loads(text)
        return cls(
            {k: [tuple(b) for b in v] for k, v in d["blocks"].items()},
            d["support"],
            d.get("ece", {}),
            str(d.get("source", "")),
            {k: float(v) for k, v in d.get("lower", {}).items()},
            {k: [float(x) for x in v] for k, v in d.get("starts", {}).items()},
        )


BUILTIN_PATH = Path(__file__).with_name("builtin_calibration.json")


def builtin() -> Calibration | None:
    """The calibration fitted on the golden corpus that ships with this release (ACC-M16),
    or None when the file is absent. Used only when ``confidence.builtin_calibration`` is on
    and no calibration was installed for the deployment."""
    if not BUILTIN_PATH.is_file():
        return None
    cal = Calibration.from_json(BUILTIN_PATH.read_text(encoding="utf-8"))
    cal.source = cal.source or "golden corpus (builtin)"
    return cal
