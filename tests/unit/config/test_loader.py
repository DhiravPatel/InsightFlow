"""Config loader: VIII.7 profile, defaults, validation errors (IF-SYS-006, ZC-CFG-01)."""

from __future__ import annotations

from pathlib import Path

import pytest

from insightflow.config.loader import (
    MAX_CONFIG_BYTES,
    config_fingerprint,
    default_config,
    load_config,
    load_mapping,
)
from insightflow.config.schema import InsightFlowConfig
from insightflow.config.zero_cost import ZeroCostViolationError, scan
from insightflow.errors import ConfigError

# Verbatim from spec VIII.7.
SPEC_VIII_7 = """
insightflow:
  profile: zero_cost            # zero_cost | extended ; extended unlocks Outside-Zero-Cost features
  mode: embedded                # embedded | sidecar | studio | batch | browser
  privacy:
    offline_only: true
    external_model_calls: false
    persist_conversations: true # local SQLite only
  models:
    default_provider: none      # none | llamacpp | ollama
    tiers:
      tier1: {provider: llamacpp, model_path: ./models/small-instruct-q4.gguf, max_tokens: 512, enabled: false}
      tier2: {provider: llamacpp, model_path: ./models/7b-instruct-q4.gguf, max_tokens: 1024, enabled: false}
    idle_unload_seconds: 600
  retrieval:
    enabled: true
    lexical: {engine: sqlite_fts5}
    vector: {engine: none}      # none | sqlite_vec | duckdb_vss | hnswlib | lancedb
    embeddings: {provider: none}
  cache: {engine: duckdb, path: ./.insightflow/cache.duckdb, max_mb: 512}
  charts: {spec: vega_lite, renderer_hint: echarts}
  observability: {logs: json, metrics_endpoint: false, traces: file}
"""


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "insightflow.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_spec_viii7_profile_loads_and_equals_defaults(tmp_path: Path) -> None:
    loaded = load_config(_write(tmp_path, SPEC_VIII_7))
    assert loaded.config == InsightFlowConfig()
    assert loaded.fingerprint == default_config().fingerprint


def test_no_default_points_at_a_remote_service() -> None:
    # VIII.8: "No new config key defaults to a remote service."
    dumped = InsightFlowConfig().model_dump(mode="json")
    assert scan(dumped) == ()


def test_security_defaults_are_deny() -> None:
    cfg = default_config().config
    assert cfg.security.default_policy == "deny"
    assert cfg.security.require_trusted_user_context is True
    assert cfg.models.default_provider == "none"  # ZC-04: no LLM by default


def test_allow_policy_is_not_configurable() -> None:
    with pytest.raises(ConfigError, match=r"security\.default_policy"):
        load_mapping({"insightflow": {"security": {"default_policy": "allow"}}})


def test_unknown_key_is_rejected_with_its_path() -> None:
    with pytest.raises(ConfigError, match=r"IF-CFG-INVALID: .*runtime\.max_qeury_seconds"):
        load_mapping({"insightflow": {"runtime": {"max_qeury_seconds": 5}}})


def test_missing_root_key() -> None:
    with pytest.raises(ConfigError, match="top-level 'insightflow:'"):
        load_mapping({"mode": "embedded"})


def test_extra_root_key() -> None:
    with pytest.raises(ConfigError, match="unknown top-level"):
        load_mapping({"insightflow": {}, "other": {}})


def test_empty_root_means_defaults(tmp_path: Path) -> None:
    assert load_config(_write(tmp_path, "insightflow:\n")).config == InsightFlowConfig()


def test_invalid_yaml(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(_write(tmp_path, "insightflow: [unclosed\n"))


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read config file"):
        load_config(tmp_path / "nope.yaml")


def test_oversized_file_rejected(tmp_path: Path) -> None:
    p = _write(tmp_path, "insightflow: {}\n#" + "x" * MAX_CONFIG_BYTES)
    with pytest.raises(ConfigError, match="limit"):
        load_config(p)


def test_yaml_file_violation_names_key(tmp_path: Path) -> None:
    p = _write(tmp_path, "insightflow:\n  models:\n    default_provider: openai\n")
    with pytest.raises(ZeroCostViolationError, match=r"models\.default_provider"):
        load_config(p)


def test_extended_remote_provider_requires_external_calls_flag() -> None:
    with pytest.raises(ConfigError, match="external_model_calls: true"):
        load_mapping({"insightflow": {"profile": "extended", "models": {"default_provider": "x"}}})


def test_external_calls_contradict_offline_only() -> None:
    with pytest.raises(ConfigError, match="contradicts"):
        load_mapping(
            {"insightflow": {"profile": "extended", "privacy": {"external_model_calls": True}}}
        )


def test_fingerprint_is_stable_and_sensitive() -> None:
    a = InsightFlowConfig()
    b = InsightFlowConfig.model_validate({"runtime": {"max_result_rows": 99}})
    assert config_fingerprint(a) == config_fingerprint(InsightFlowConfig())
    assert config_fingerprint(a) != config_fingerprint(b)


def test_model_sha256_shape_checked() -> None:
    with pytest.raises(ConfigError, match="model_sha256"):
        load_mapping({"insightflow": {"models": {"tiers": {"tier1": {"model_sha256": "abc"}}}}})


def test_connector_must_be_read_only() -> None:
    with pytest.raises(ConfigError, match="read_only"):
        load_mapping(
            {
                "insightflow": {
                    "connectors": [{"id": "a", "kind": "sqlite", "dsn": "x.db", "read_only": False}]
                }
            }
        )
