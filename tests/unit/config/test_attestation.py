"""ZC-CFG-02 / IF-SYS-115-V04: `doctor --zero-cost` attestation content and hash."""

from __future__ import annotations

import json

from insightflow.config.attestation import build_attestation, render_text, sqlite_fts5_status
from insightflow.config.loader import default_config, load_mapping


def test_default_attestation_passes_and_lists_core() -> None:
    att = build_attestation(default_config())
    ids = {c.id for c in att.components}
    assert {"python", "sqlite", "sqlite_fts5", "sqlglot", "duckdb", "pydantic"} <= ids
    assert att.zero_cost_ok, att.problems
    assert all(c.network == "none" for c in att.components)
    assert all(c.licence_verdict == "allowed" for c in att.components)
    # Installed Python distributions are verified from metadata, not just declared.
    assert next(c for c in att.components if c.id == "sqlglot").licence_source == "metadata"


def test_attestation_json_has_required_fields() -> None:
    body = json.loads(build_attestation(default_config()).to_json())
    assert body["schema"] == "insightflow.zero_cost_attestation/1"
    assert len(body["attestation_hash"]) == 64
    for comp in body["components"]:
        assert {"id", "licence", "licence_source", "network"} <= comp.keys()


def test_hash_is_deterministic() -> None:
    a = build_attestation(default_config())
    b = build_attestation(default_config())
    assert a.attestation_hash == b.attestation_hash


def test_hash_changes_with_config_and_components() -> None:
    base = build_attestation(default_config()).attestation_hash
    other = load_mapping({"insightflow": {"runtime": {"max_result_rows": 5}}})
    assert build_attestation(other).attestation_hash != base
    vec = load_mapping({"insightflow": {"retrieval": {"vector": {"engine": "sqlite_vec"}}}})
    att = build_attestation(vec)
    assert "sqlite_vec" in {c.id for c in att.components}
    assert att.attestation_hash != base


def test_disabled_retrieval_drops_fts5() -> None:
    att = build_attestation(load_mapping({"insightflow": {"retrieval": {"enabled": False}}}))
    assert "sqlite_fts5" not in {c.id for c in att.components}


def test_ollama_is_loopback_component() -> None:
    cfg = load_mapping(
        {"insightflow": {"models": {"tiers": {"tier1": {"provider": "ollama", "enabled": True}}}}}
    )
    att = build_attestation(cfg)
    ollama = next(c for c in att.components if c.id == "ollama")
    assert ollama.network == "loopback"
    assert att.zero_cost_ok


def test_extended_remote_model_fails_attestation() -> None:
    cfg = load_mapping(
        {
            "insightflow": {
                "profile": "extended",
                "privacy": {"offline_only": False, "external_model_calls": True},
                "models": {"default_provider": "openai"},
            }
        }
    )
    att = build_attestation(cfg)
    assert not att.zero_cost_ok
    assert any("outbound" in p for p in att.problems)
    assert any("profile is 'extended'" in p for p in att.problems)
    assert att.outside_zero_cost
    assert "FAIL" in render_text(att)


def test_enabled_but_missing_distribution_is_a_problem() -> None:
    cfg = load_mapping({"insightflow": {"retrieval": {"vector": {"engine": "hnswlib"}}}})
    att = build_attestation(cfg, lookup=lambda name: None)
    assert any("not installed" in p for p in att.problems)
    assert not att.zero_cost_ok


def test_sqlite_has_fts5_trigram() -> None:
    # VI-02 needs the FTS5 trigram tokenizer; the attestation flags it when absent.
    assert sqlite_fts5_status() == (True, True)
