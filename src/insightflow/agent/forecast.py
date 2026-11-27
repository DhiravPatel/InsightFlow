"""Forecast and target tracking (§106).

Daily history in, total for the rest of the period out, always with an interval.

* **Method ladder** (V01): run-rate (any history), linear trend (>= 14 days), seasonal naive
  by weekday (>= 28 days), ETS (>= 28 days, only when the ``[forecast]`` extra provides
  statsmodels). The method with the lowest backtest MAPE on the last 7 held-out days wins;
  the choice and every candidate's error are recorded.
* **Intervals** (V02): 80% by default, from the held-out daily errors of the chosen method:
  ``point ± z * sigma * sqrt(h)``; never a bare point.
* **Backtest disclosure** (V03): MAPE of the chosen method on the held-out week.
* **Likelihood** (V05): ``likely`` when the whole interval is on the target's good side,
  ``unlikely`` when it is entirely on the bad side, otherwise ``uncertain``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from statistics import NormalDist, mean, pstdev

HOLDOUT = 7

Method = Callable[[Sequence[float], int, Sequence[int], Sequence[int]], list[float]]


def _run_rate(hist: Sequence[float], h: int, _hw: Sequence[int], _fw: Sequence[int]) -> list[float]:
    window = list(hist[-28:]) or [0.0]
    return [mean(window)] * h


def _linear(hist: Sequence[float], h: int, _hw: Sequence[int], _fw: Sequence[int]) -> list[float]:
    ys = list(hist[-56:])
    n = len(ys)
    xm, ym = (n - 1) / 2, mean(ys)
    sxx = sum((i - xm) ** 2 for i in range(n)) or 1.0
    slope = sum((i - xm) * (y - ym) for i, y in enumerate(ys)) / sxx
    return [ym + slope * (n + k - xm) for k in range(h)]


def _seasonal(hist: Sequence[float], h: int, hw: Sequence[int], fw: Sequence[int]) -> list[float]:
    by_day: dict[int, list[float]] = {}
    for y, wd in list(zip(hist, hw, strict=True))[-28:]:
        by_day.setdefault(wd, []).append(y)
    fallback = mean(hist[-28:]) if hist else 0.0
    return [mean(by_day[wd]) if wd in by_day else fallback for wd in fw[:h]]


def _ets(hist: Sequence[float], h: int, _hw: Sequence[int], _fw: Sequence[int]) -> list[float]:
    from statsmodels.tsa.holtwinters import ExponentialSmoothing  # type: ignore[import-untyped]

    fit = ExponentialSmoothing(list(hist), trend="add", initialization_method="estimated").fit()
    return [float(v) for v in fit.forecast(h)]


def _ets_available() -> bool:
    try:
        import statsmodels.tsa.holtwinters  # type: ignore[import-untyped]  # noqa: F401
    except ImportError:
        return False
    return True


LADDER: list[tuple[str, Method, int]] = [
    ("run_rate", _run_rate, 1),
    ("linear", _linear, 14),
    ("seasonal_naive", _seasonal, 28),
    ("ets", _ets, 28),
]


@dataclass
class Forecast:
    method: str
    point: float  # forecast total for the remaining days
    lo: float
    hi: float
    interval: float
    horizon_days: int
    backtest_mape: float | None
    candidates: dict[str, float | None] = field(default_factory=dict)
    sigma_daily: float = 0.0


def _mape(actual: Sequence[float], pred: Sequence[float]) -> float | None:
    pairs = [(a, p) for a, p in zip(actual, pred, strict=True) if a != 0]
    if not pairs:
        return None
    return mean(abs(a - p) / abs(a) for a, p in pairs) * 100


def forecast_remaining(
    history: Sequence[float],
    history_weekdays: Sequence[int],
    future_weekdays: Sequence[int],
    *,
    interval: float = 0.8,
    method: str = "auto",
    nonnegative: bool = True,
) -> Forecast:
    """Forecast the total of the remaining days. ``nonnegative`` (flows such as sales) clamps
    daily values and the interval at zero; changes of a level (a stock) can be negative."""
    h = len(future_weekdays)
    z = NormalDist().inv_cdf(0.5 + interval / 2)
    hist = [float(x) for x in history]
    if h == 0:
        return Forecast("none", 0.0, 0.0, 0.0, interval, 0, None)
    candidates: dict[str, float | None] = {}
    errors: dict[str, list[float]] = {}
    eligible = [
        (name, fn)
        for name, fn, need in LADDER
        if len(hist) >= need + (HOLDOUT if name != "run_rate" else 0)
        and (name != "ets" or _ets_available())
        and (method in ("auto", name))
    ] or [("run_rate", _run_rate)]
    for name, fn in eligible:
        if len(hist) > HOLDOUT + 1:
            train, test = hist[:-HOLDOUT], hist[-HOLDOUT:]
            try:
                pred = fn(train, HOLDOUT, history_weekdays[:-HOLDOUT], history_weekdays[-HOLDOUT:])
                if nonnegative:
                    pred = [max(0.0, v) for v in pred]
            except Exception:  # statsmodels can fail on degenerate series: skip the method
                candidates[name] = None
                continue
            candidates[name] = _mape(test, pred)
            errors[name] = [a - p for a, p in zip(test, pred, strict=True)]
        else:
            candidates[name] = None
    scored = [(m, candidates[m]) for m, _ in eligible if candidates.get(m) is not None]
    chosen = (
        min(scored, key=lambda t: (t[1], [n for n, _ in eligible].index(t[0])))[0]
        if scored
        else eligible[0][0]
    )
    fn = dict(eligible)[chosen]
    pred = fn(hist, h, history_weekdays, future_weekdays)
    if nonnegative:
        pred = [max(0.0, v) for v in pred]
    point = sum(pred)
    resid = errors.get(chosen) or [y - mean(hist) for y in hist[-28:]] or [0.0]
    sigma = pstdev(resid) if len(resid) > 1 else abs(resid[0])
    half = z * sigma * math.sqrt(h)
    return Forecast(
        chosen,
        point,
        max(0.0, point - half) if nonnegative else point - half,
        point + half,
        interval,
        h,
        candidates.get(chosen),
        candidates,
        sigma,
    )


def likelihood(lo: float, hi: float, target: float, comparator: str) -> str:
    """IF-SYS-106-V05. ``comparator`` is ``gte`` (reach at least) or ``lte`` (stay at most)."""
    if comparator == "lte":
        return "likely" if hi <= target else ("unlikely" if lo > target else "uncertain")
    return "likely" if lo >= target else ("unlikely" if hi < target else "uncertain")
