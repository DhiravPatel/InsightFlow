"""M30 semantic confidence: signals found by the confident-wrong study (ACC-T06, ACC-M16)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest


@pytest.fixture(scope="module")
def inv(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("inv"), tmp_path_factory.mktemp("inv") / "env")
    yield env
    env.close()


def test_a_role_default_metric_is_a_stated_lower_confidence(inv: Any) -> None:
    """GC-INV-0005 Hinglish: "stock" was read as Stock value for a VP (the reference meant
    units) at the same score as an answer that named its metric."""
    vp = inv.principal("vp")
    guessed = inv.client.ask("stock ka trend dikhao, pichle 12 hafte, weekly", vp, now=inv.now)
    named = inv.client.ask("Stock on hand (units) trend weekly for the last 12 weeks", vp,
                           now=inv.now)  # fmt: skip
    assert guessed.status == named.status == "answered"
    assert "the metric was inferred, not named exactly (see assumptions)" in (
        guessed.confidence.reasons
    )
    assert not any("inferred" in r for r in named.confidence.reasons)
    assert guessed.confidence.score == pytest.approx(named.confidence.score * 0.9, abs=1e-3)
