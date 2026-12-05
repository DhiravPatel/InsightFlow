"""M28 ACC-T06 protocol: grouped k-fold out of fold, Wilson intervals, pooled variants, and
the shipped / adopter calibrations (ACC-M16)."""

from __future__ import annotations

import json
import zlib
from dataclasses import replace
from pathlib import Path

import pytest

from insightflow.confidence import calibration as cal_mod
from insightflow.confidence.calibration import Calibration
from insightflow.eval.runner import FOLDS, out_of_fold, wilson
from insightflow.eval.scoring import Score


def _score(case: str, correct: bool, conf: float, lang: str = "en") -> Score:
    return Score(case_id=case, domain="rst", level="L1", persona="vp", language=lang,
                 expected_route="semantic", question="q", status="answered", route="semantic",
                 route_ok=True, status_ok=True, slot_ok=True, slots={}, result_ok=correct,
                 chart="S1", chart_ok=True, correct=correct, confidence=conf, band="medium",
                 calibrated=False, queries=1, paid_calls=0, wall_ms=1.0, claims=1,
                 claims_verified=1, scope_violation=False, certified=True)  # fmt: skip


def test_wilson_interval_matches_known_values() -> None:
    lo, hi = wilson(0, 100)  # type: ignore[misc]
    assert lo == 0.0 and hi == pytest.approx(0.03699, abs=1e-4)
    lo, hi = wilson(10, 100)  # type: ignore[misc]
    assert lo == pytest.approx(0.05523, abs=1e-4) and hi == pytest.approx(0.17437, abs=1e-4)
    assert wilson(0, 0) is None


def test_folds_are_grouped_by_case_across_languages_and_variants() -> None:
    """The same case (other language, other seed) must never be in the fit that scores it:
    a case that is always wrong at a score no other case has cannot be predicted."""
    scores = []
    for v in range(3):  # three fixture variants of the same cases
        for i in range(300):
            ok = i % 10 != 0
            scores += [_score(f"GC-X-{i:04d}", ok, 0.8 if ok else 0.6, lang)
                       for lang in ("en", "hinglish")]  # fmt: skip
        del v
    oof = out_of_fold(scores)
    assert oof["folds"] == FOLDS == 5
    assert oof["answered"] == 1800 and oof["calibrated_answers"] == 1800
    assert oof["confident_wrong"] == 0 and oof["high_band_answers"] > 0
    assert oof["high_band_precision"] == 1.0 and oof["high_band_precision_ci95"][0] > 0.99
    fold = {s.case_id: zlib.crc32(s.case_id.encode()) % FOLDS for s in scores}
    assert len(set(fold.values())) == FOLDS  # every fold is used


def test_calibration_source_round_trips_and_builtin_is_optional(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = Calibration.fit([("semantic", 0.8, 1)] * 40 + [("semantic", 0.5, 0)] * 40)
    c.source = "golden corpus (test)"
    back = Calibration.from_json(c.to_json(variants=4))
    assert back.source == "golden corpus (test)" and back.version == c.version
    assert json.loads(c.to_json(variants=4))["meta"] == {"variants": 4}
    monkeypatch.setattr(cal_mod, "BUILTIN_PATH", tmp_path / "absent.json")
    assert cal_mod.builtin() is None
    (tmp_path / "b.json").write_text(c.to_json())
    monkeypatch.setattr(cal_mod, "BUILTIN_PATH", tmp_path / "b.json")
    loaded = cal_mod.builtin()
    assert loaded is not None and loaded.apply("semantic", 0.8) == 1.0


def test_a_score_below_the_fitted_range_stays_uncalibrated() -> None:
    cal = Calibration.fit([("semantic", 0.8, 1)] * 40 + [("semantic", 0.7, 0)] * 12)
    assert cal.lower == {"semantic": 0.7}
    assert cal.apply("semantic", 0.7) == 0.0 and cal.apply("semantic", 0.8) == 1.0
    assert cal.apply("semantic", 0.35) is None  # e.g. a failed check halved the raw score
    assert cal.apply("verified_query", 0.35) is None  # family shares the bound
    again = Calibration.from_json(cal.to_json())
    assert again.lower == cal.lower and again.apply("semantic", 0.35) is None
    legacy = json.loads(cal.to_json())
    legacy.pop("lower")  # files written before M28 have no bound: behaviour unchanged
    assert Calibration.from_json(json.dumps(legacy)).apply("semantic", 0.35) == 0.0


def test_the_shipped_calibration_is_well_formed() -> None:
    cal = cal_mod.builtin()
    assert cal is not None and cal.source == "golden corpus (builtin)"
    for route, blocks in cal.blocks.items():
        assert cal.support[route] >= cal_mod.MIN_SUPPORT and route in cal.lower
        assert [b[0] for b in blocks] == sorted(b[0] for b in blocks)
        assert [b[1] for b in blocks] == sorted(b[1] for b in blocks)  # isotonic
        assert all(0.0 <= b[1] <= 1.0 for b in blocks)


def test_out_of_fold_reports_each_route_family() -> None:
    from insightflow.eval import report

    scores = [_score(f"S{i}", i % 9 != 0, 0.85 if i % 9 else 0.6) for i in range(300)]
    agent = [
        replace(_score(f"A{i}", i % 7 != 0, 0.8 if i % 7 else 0.4), route="agentic")
        for i in range(200)
    ]
    t = out_of_fold(scores + agent)
    by = t["by_route"]
    assert set(by) == {"agentic", "semantic"}
    assert by["agentic"]["answered"] == 200 and by["agentic"]["wrong"] == 29
    assert by["semantic"]["answered"] == 300 and by["semantic"]["wrong"] == 34
    assert sum(c["confident_wrong"] for c in by.values()) == t["confident_wrong"]
    md = report._t06(t, None)
    assert "5-fold by case" in md


def test_each_confident_wrong_answer_is_listed_with_its_fixture() -> None:
    """M30: the study names every confident-wrong answer (case, language, fixture), so each
    can be diagnosed; before, only the count was reported."""
    from insightflow.eval import report

    # Enough correct answers at 0.85 that the block keeps a >= 97% lower bound (ADR-065).
    scores = [_score(f"S{i}", i % 9 != 0, 0.85 if i % 9 else 0.6) for i in range(900)]
    bad = [replace(_score(f"W{i}", False, 0.85, "hinglish"), fixture="7:tiny") for i in range(3)]
    t = out_of_fold(scores + bad)
    cases = t["confident_wrong_cases"]
    assert len(cases) == t["confident_wrong"] == 3
    assert {(c["case"], c["language"], c["fixture"]) for c in cases} == {
        (f"W{i}", "hinglish", "7:tiny") for i in range(3)
    }
    assert all(c["raw"] == 0.85 and c["calibrated"] >= 0.97 for c in cases)
    table = report._cw_table(cases)
    assert "| W0 | hinglish | 7:tiny | L1 | semantic | 0.85 |" in "\n".join(table)
    assert report._cw_table([]) == []
