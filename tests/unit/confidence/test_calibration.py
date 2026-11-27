"""Isotonic confidence calibration (IF-SYS-111-V02..V04, ACC-M16)."""

from __future__ import annotations

import random

from hypothesis import given
from hypothesis import strategies as st

from insightflow.confidence.calibration import MIN_FAILURES, MIN_SUPPORT, Calibration, ece, pav


def test_pav_pools_violators() -> None:
    blocks = pav([(0.1, 0), (0.2, 1), (0.3, 0), (0.4, 1)])
    assert blocks == [(0.1, 0.0, 1), (0.3, 0.5, 2), (0.4, 1.0, 1)]


def test_tied_scores_share_one_value() -> None:
    """Regression: unpooled ties produced several blocks at one score and lookups used the
    first (lowest) one, so 89%-correct answers were calibrated to 0.23 (found by the harness)."""
    points = [(0.807, 0)] * 14 + [(0.807, 1)] * 141 + [(0.85, 1)] * 223
    blocks = pav(points)
    assert [(x, n) for x, _, n in blocks] == [(0.807, 155), (0.85, 223)]
    cal = Calibration.fit([("semantic", x, y) for x, y in points])
    assert cal.apply("semantic", 0.807) == 141 / 155 and cal.apply("semantic", 0.85) == 1.0
    assert cal.ece_by_route["semantic"] == 0.0


@given(st.lists(st.tuples(st.floats(0, 1), st.integers(0, 1)), min_size=1, max_size=200))
def test_pav_is_monotone_and_preserves_mass(points: list[tuple[float, int]]) -> None:
    blocks = pav(points)
    values = [v for _, v, _ in blocks]
    assert values == sorted(values)
    assert sum(n for *_, n in blocks) == len(points)
    assert abs(sum(v * n for _, v, n in blocks) - sum(y for _, y in points)) < 1e-9


def test_ece_known_values() -> None:
    assert ece([(0.9, 0)] * 10) == 0.9
    assert ece([(0.5, 0), (0.5, 1)]) == 0.0
    assert ece([]) == 0.0


def test_min_support_means_uncalibrated() -> None:
    samples = [("semantic", i / 40, int(i > 20)) for i in range(40)]
    samples += [("text_to_sql", 0.5, 1)] * (MIN_SUPPORT - 1)
    cal = Calibration.fit(samples)
    assert cal.apply("text_to_sql", 0.5) is None
    assert cal.support == {"semantic": 40, "text_to_sql": MIN_SUPPORT - 1}
    assert cal.apply("semantic", 0.9) == 1.0 and cal.apply("semantic", 0.1) == 0.0
    assert cal.apply("cache", 0.9) == cal.apply("semantic", 0.9)  # cache answers reuse semantic
    assert cal.apply("agentic", 0.9) is None


def test_a_fit_without_enough_wrong_answers_stays_uncalibrated() -> None:
    """A development set the system mostly gets right would otherwise rate everything 'high'."""
    few = [("semantic", 0.8, 1)] * 200 + [("semantic", 0.8, 0)] * (MIN_FAILURES - 1)
    assert Calibration.fit(few).apply("semantic", 0.8) is None
    enough = [("semantic", 0.8, 1)] * 200 + [("semantic", 0.4, 0)] * MIN_FAILURES
    assert Calibration.fit(enough).apply("semantic", 0.8) == 1.0


def test_calibration_reduces_ece_on_held_out_data() -> None:
    """Over-confident raw scores (truth = score**2) are corrected on unseen samples."""
    rng = random.Random(7)

    def draw(n: int) -> list[tuple[str, float, int]]:
        out = []
        for _ in range(n):
            s = rng.random()
            out.append(("semantic", s, int(rng.random() < s * s)))
        return out

    train, test = draw(2000), draw(2000)
    cal = Calibration.fit(train)
    raw = ece([(s, y) for _, s, y in test])
    fitted = ece([(cal.apply("semantic", s) or 0.0, y) for _, s, y in test])
    assert raw > 0.1 and fitted < 0.05 and fitted < raw / 3
    assert cal.ece_by_route["semantic"] < 0.05


def test_json_round_trip_and_stable_version() -> None:
    cal = Calibration.fit([("semantic", i / 50, int(i > 25)) for i in range(50)])
    again = Calibration.from_json(cal.to_json())
    assert again.version == cal.version and again.version.startswith("iso-")
    assert again.apply("semantic", 0.8) == cal.apply("semantic", 0.8)
    assert Calibration.fit([("semantic", 0.1, 0)] * 40).version != cal.version
