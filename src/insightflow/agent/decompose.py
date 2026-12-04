"""Change decomposition (§105).

* **Additive** (IF-SYS-105-V01): contribution of member *i* = value_after(i) - value_before(i);
  shares are of the total change; the unexplained remainder is the independently measured
  total change minus the sum of contributions (non-zero only when members do not partition
  the total, e.g. NULL keys excluded by the breakdown).
* **Mix-rate** (IF-SYS-105-V02) for ratio metrics R = k * sum(N_i) / sum(D_i): with weights
  w_i = D_i / D and rates r_i = N_i / D_i, the midpoint split
  ``mix_i = (w_i' - w_i) * (r_i + r_i') / 2`` and ``rate_i = (r_i' - r_i) * (w_i + w_i') / 2``
  satisfies ``mix_i + rate_i = w_i' r_i' - w_i r_i`` exactly, so the members sum to ΔR.
  A member absent in one period takes the other period's rate (its change is pure mix).
* **Ranking** (IF-SYS-105-V03): dimensions are ranked by the Gini coefficient of absolute
  contributions (concentration) and, as tie-break, the share of Δ explained by the top 3.
* **Small-base guard** (IF-SYS-105-V04): members whose before-value is under ``min_base``
  get no percentage change and are flagged.
* **Hidden values** (OH-07): a member whose value was withheld by small-cell suppression
  (``hidden``, from the executor) is not a zero. It gets no contribution; its change stays in
  the unexplained remainder and the member is listed in ``Decomposition.hidden``.
* **Reconciliation** (ACC-M09): the caller measures the total change independently and records
  how much of it the members fail to add up to (``unreconciled``, a share of |delta|). Ranking
  puts decompositions that reconcile first.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

MIN_BASE = 5.0
TOP_K = 5
EXPLAINED_STOP = 0.8  # IF-SYS-104-V04
MIN_GAIN_PTS = 5.0
#: A decomposition reconciles when its members add up to the measured change within 5%.
RECONCILE_TOL = 0.05


@dataclass(frozen=True, slots=True)
class Contribution:
    member: Any
    before: float | None
    after: float | None
    contribution: float
    share: float | None  # of the total change
    pct_change: float | None
    small_base: bool
    mix: float | None = None
    rate: float | None = None


@dataclass
class Decomposition:
    dimension: str
    method: str
    total_before: float
    total_after: float
    contributions: list[Contribution] = field(default_factory=list)
    remainder: float = 0.0
    gini: float = 0.0
    note: str | None = None
    #: members present in a period with a NULL (hidden) value: not attributed
    hidden: list[Any] = field(default_factory=list)
    #: |measured change - sum of contributions| / |measured change| (set by the caller)
    unreconciled: float = 0.0

    @property
    def reconciles(self) -> bool:
        return self.unreconciled <= RECONCILE_TOL

    @property
    def delta(self) -> float:
        return self.total_after - self.total_before

    def top(self, k: int = TOP_K) -> list[Contribution]:
        return sorted(self.contributions, key=lambda c: (-abs(c.contribution), str(c.member)))[:k]

    def explained_share(self, k: int = 3) -> float:
        """Share of Δ explained by the top-k contributors moving in Δ's direction."""
        if self.delta == 0:
            return 0.0
        same = [c.contribution for c in self.top(k) if c.contribution * self.delta > 0]
        return min(1.0, sum(same) / self.delta)


def _f(v: Any) -> float:
    return float(v) if v is not None else 0.0


def gini(values: list[float]) -> float:
    xs = sorted(abs(v) for v in values)
    n, total = len(xs), sum(xs)
    if n < 2 or total == 0:
        return 0.0
    cum = sum((i + 1) * x for i, x in enumerate(xs))
    return (2 * cum) / (n * total) - (n + 1) / n


def additive(
    dimension: str,
    before: Mapping[Any, Any],
    after: Mapping[Any, Any],
    total_before: Any,
    total_after: Any,
    *,
    min_base: float = MIN_BASE,
    hidden: Collection[Any] = (),
) -> Decomposition:
    tb, ta = _f(total_before), _f(total_after)
    d = Decomposition(dimension, "additive", tb, ta)
    delta = ta - tb
    for m in sorted(set(before) | set(after), key=lambda x: (x is None, str(x))):
        b, a = before.get(m), after.get(m)
        if m in hidden:
            d.hidden.append(m)
            continue
        c = _f(a) - _f(b)
        small = b is None or abs(_f(b)) < min_base
        d.contributions.append(
            Contribution(
                m,
                None if b is None else _f(b),
                None if a is None else _f(a),
                c,
                c / delta if delta else None,
                None if small else (_f(a) - _f(b)) / abs(_f(b)) * 100,
                small,
            )
        )
    d.remainder = delta - sum(c.contribution for c in d.contributions)
    d.gini = gini([c.contribution for c in d.contributions])
    return d


def mix_rate(
    dimension: str,
    before: Mapping[Any, tuple[Any, Any]],
    after: Mapping[Any, tuple[Any, Any]],
    *,
    scale: float = 1.0,
    min_base: float = MIN_BASE,
    hidden: Collection[Any] = (),
) -> Decomposition:
    """``before``/``after`` map member -> (numerator, denominator)."""
    gone = sorted((set(before) | set(after)) & set(hidden), key=lambda x: (x is None, str(x)))
    before = {m: v for m, v in before.items() if m not in gone}
    after = {m: v for m, v in after.items() if m not in gone}
    nb = sum(_f(n) for n, _ in before.values())
    db = sum(_f(x) for _, x in before.values())
    na = sum(_f(n) for n, _ in after.values())
    da = sum(_f(x) for _, x in after.values())
    rb = scale * nb / db if db else 0.0
    ra = scale * na / da if da else 0.0
    d = Decomposition(dimension, "mix_rate", rb, ra, hidden=gone)
    delta = ra - rb
    for m in sorted(set(before) | set(after), key=lambda x: (x is None, str(x))):
        n0, d0 = (_f(v) for v in before.get(m, (0, 0)))
        n1, d1 = (_f(v) for v in after.get(m, (0, 0)))
        w0 = d0 / db if db else 0.0
        w1 = d1 / da if da else 0.0
        r0 = scale * n0 / d0 if d0 else None
        r1 = scale * n1 / d1 if d1 else None
        if r0 is None and r1 is None:
            continue
        r0v = r0 if r0 is not None else r1
        r1v = r1 if r1 is not None else r0
        assert r0v is not None
        assert r1v is not None
        mix = (w1 - w0) * (r0v + r1v) / 2
        rate = (r1v - r0v) * (w0 + w1) / 2
        c = mix + rate
        small = d0 < min_base
        d.contributions.append(
            Contribution(
                m,
                r0,
                r1,
                c,
                c / delta if delta else None,
                None if small or r0 in (None, 0) else (r1v - r0v) / abs(r0v) * 100,
                small,
                mix=mix,
                rate=rate,
            )
        )
    d.remainder = delta - sum(c.contribution for c in d.contributions)
    d.gini = gini([c.contribution for c in d.contributions])
    return d


def rank(decompositions: list[Decomposition]) -> list[Decomposition]:
    usable = [d for d in decompositions if d.note is None and d.contributions]
    return sorted(
        usable, key=lambda d: (not d.reconciles, -d.gini, -d.explained_share(), d.dimension)
    )


def unreconciled(contributions_sum: float, delta: float, before: float, after: float) -> float:
    """Share of the measured change the members do not add up to (0 = exact)."""
    gap = abs(delta - contributions_sum)
    if gap <= 1e-9 * max(abs(before), abs(after), 1.0):
        return 0.0
    return gap / abs(delta) if delta else float("inf")
