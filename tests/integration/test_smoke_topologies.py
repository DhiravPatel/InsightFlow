"""T1-T4 smoke tests against the profile S budget (VIII.8, M20 exit criterion)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

pytest.importorskip("uvicorn")
pytest.importorskip("starlette")

import smoke_topologies as smoke  # noqa: E402


def test_t1_to_t4_pass_within_the_profile_s_budget() -> None:
    rep = smoke.run(None)
    for name, r in rep["results"].items():
        assert r["ok"], (name, r)
        assert r["rss_mb"] is not None and 0 < r["rss_mb"] <= smoke.RSS_BUDGET_MB, (name, r)
        assert r["p95_ok"], (name, r)
    assert len(rep["results"]["T4"]["delivered"]) == 3  # one digest per recipient
    assert rep["pass"] is True
