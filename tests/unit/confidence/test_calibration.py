"""Isotonic confidence calibration (IF-SYS-111-V02..V04, ACC-M16)."""

from __future__ import annotations

import json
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


def test_a_score_between_blocks_takes_the_lower_block() -> None:
    """ADR-063: a raw score the fit never saw, between two blocks, is not rounded up. Before,
    an agentic plan penalised to 0.72 (uncertified metric) was calibrated like the 0.8 plans,
    erasing the penalty."""
    pts = [("agentic", 0.384, 0)] * 18 + [("agentic", 0.8, 1)] * 200 + [("agentic", 0.8, 0)]
    cal = Calibration.fit(pts)
    assert cal.starts == {"agentic": [0.384, 0.8]}
    assert cal.apply("agentic", 0.8) == 200 / 201 and cal.apply("agentic", 0.9) == 200 / 201
    assert cal.apply("agentic", 0.72) == 0.0 and cal.apply("agentic", 0.384) == 0.0
    again = Calibration.from_json(cal.to_json())
    assert again.version == cal.version and again.apply("agentic", 0.72) == 0.0
    legacy = json.loads(cal.to_json())
    legacy.pop("starts")  # files written before M29 round up, as they did
    old = Calibration.from_json(json.dumps(legacy))
    assert old.apply("agentic", 0.72) == 200 / 201 and old.version != cal.version


def test_a_score_inside_a_pooled_block_keeps_that_block() -> None:
    pts = [(0.3, 0)] * 10 + [(0.6, 1)] * 5 + [(0.7, 0)] + [(0.8, 1)] * 30
    cal = Calibration.fit([("semantic", x, y) for x, y in pts])
    assert cal.blocks["semantic"] == [(0.3, 0.0, 10), (0.7, 5 / 6, 6), (0.8, 1.0, 30)]
    assert cal.starts["semantic"] == [0.3, 0.6, 0.8]
    assert cal.apply("semantic", 0.65) == 5 / 6  # seen range of the pooled block
    assert cal.apply("semantic", 0.5) == 0.0  # gap below it: the block below
    assert cal.apply("semantic", 0.75) == 5 / 6  # gap below the top block


@given(st.lists(st.tuples(st.floats(0, 1), st.integers(0, 1)), min_size=40, max_size=200))
def test_calibrated_value_is_monotone_in_the_score(points: list[tuple[float, int]]) -> None:
    pts = [("semantic", x, y) for x, y in points] + [("semantic", 0.0, 0)] * MIN_FAILURES
    cal = Calibration.fit(pts)
    grid = [i / 100 for i in range(101)]
    values = [cal.apply("semantic", g) for g in grid]
    known = [v for v in values if v is not None]
    assert len(known) == len(grid) and known == sorted(known)
