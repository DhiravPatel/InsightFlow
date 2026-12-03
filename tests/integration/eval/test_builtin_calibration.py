"""M28 ACC-M16: the golden-corpus calibration shipped with the release is opt-in.

Off (the default), answers stay uncalibrated and capped at medium (ADR-019/028). On, with no
calibration installed for the deployment, answers are calibrated by the shipped fit and say
so; an installed calibration always wins over the shipped one, and cached answers never keep
the band of a calibration that is no longer active.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow import InsightFlow
from insightflow.confidence.calibration import Calibration


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path_factory.mktemp("builtin") / "env")
    yield e
    e.close()


def _client(env: Any, tmp_path: Path, builtin: bool) -> InsightFlow:
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    doc["insightflow"]["confidence"] = {"builtin_calibration": builtin}
    doc["insightflow"]["metadata"]["path"] = str(tmp_path / "c.db")
    env.client.backup(tmp_path / "c.db")
    (tmp_path / "b.yaml").write_text(yaml.safe_dump(doc))
    return InsightFlow.from_config(tmp_path / "b.yaml").open()


def _ask(client: InsightFlow, env: Any) -> Any:
    return client.ask("net sales by outlet last month", env.principal("vp"), now=env.now)


def test_default_is_uncalibrated(env: Any, tmp_path: Path) -> None:
    c = _client(env, tmp_path, builtin=False)
    try:
        r = _ask(c, env)
        assert r.status == "answered" and r.confidence.calibrated is False
        assert r.confidence.band in ("medium", "low")
    finally:
        c.close()


def test_opt_in_uses_the_shipped_fit_and_says_so(env: Any, tmp_path: Path) -> None:
    c = _client(env, tmp_path, builtin=True)
    try:
        r = _ask(c, env)
        assert r.status == "answered" and r.confidence.calibrated is True
        assert "golden corpus (builtin)" in r.confidence.reasons[0]
    finally:
        c.close()


def test_an_installed_calibration_wins_over_the_shipped_one(env: Any, tmp_path: Path) -> None:
    c = _client(env, tmp_path, builtin=True)
    try:
        mine = Calibration.fit([("semantic", 0.9, 1)] * 40 + [("semantic", 0.1, 0)] * 12)
        mine.source = "acme replay"
        c.install_calibration(env.certifier(), mine, source="test")
    finally:
        c.close()
    again = InsightFlow.from_config(tmp_path / "b.yaml").open()
    try:
        r = _ask(again, env)
        assert r.confidence.calibrated is True
        assert "golden corpus" not in r.confidence.reasons[0]
        assert mine.version in r.confidence.reasons[0]
    finally:
        again.close()
