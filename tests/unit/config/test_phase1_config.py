"""Phase 1 config additions: IR limits (IR-V2-02), connectors, personas, sizing (ZC-HW-04)."""

from __future__ import annotations

import pytest

from insightflow.config import sizing
from insightflow.config.loader import load_mapping
from insightflow.errors import ConfigError


def test_ir_limits_can_be_lowered_not_raised_under_zero_cost() -> None:
    assert (
        load_mapping({"insightflow": {"ir": {"max_depth": 3, "max_nodes": 8}}}).config.ir.max_depth
        == 3
    )
    with pytest.raises(ConfigError, match="lowered but not raised"):
        load_mapping({"insightflow": {"ir": {"max_nodes": 25}}})
    ext = load_mapping({"insightflow": {"profile": "extended", "ir": {"max_nodes": 40}}})
    assert ext.config.ir.max_nodes == 40


def test_duplicate_connector_ids_rejected() -> None:
    c = {"id": "a", "kind": "sqlite", "dsn": "x.db"}
    with pytest.raises(ConfigError, match="duplicate connector"):
        load_mapping({"insightflow": {"connectors": [c, c]}})


def test_persona_role_map_values_are_checked() -> None:
    ok = load_mapping({"insightflow": {"personas": {"role_map": {"cfo": "finance"}}}})
    assert ok.config.personas.role_map == {"cfo": "finance"}
    with pytest.raises(ConfigError, match="role_map"):
        load_mapping({"insightflow": {"personas": {"role_map": {"cfo": "god_mode"}}}})


@pytest.mark.parametrize(
    ("cpu", "ram_gb", "profile"),
    [(2, 8, "S"), (4, 2, "S"), (4, 4, "M"), (8, 8, "M"), (8, 16, "L"), (16, None, "S")],
)
def test_sizing_classification(cpu: int, ram_gb: int | None, profile: str) -> None:
    ram = None if ram_gb is None else ram_gb * 1024**3
    assert sizing.classify(cpu, ram) == profile


def test_sizing_measure_and_tier_gate() -> None:
    report = sizing.measure(bench_rows=10_000, bench_seconds=0.05)
    assert report.cpu_count >= 1
    assert report.duckdb_agg_ms >= 0 and report.sqlglot_roundtrips_per_s > 0
    assert 0 in report.allowed_tiers
    ok, why = sizing.tier_allowed(report, 7)
    assert not ok and "refused" in why
    assert "host profile" in sizing.render(report)
