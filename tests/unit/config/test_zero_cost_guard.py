"""ZC-CFG-01 / IF-SYS-115-V03: zero-cost guard rejects remote-dependency keys, naming the key."""

from __future__ import annotations

from typing import Any

import pytest

from insightflow.config.loader import load_mapping
from insightflow.config.zero_cost import ZeroCostViolationError, is_loopback_host, scan


def _load(raw: dict[str, Any]) -> Any:
    return load_mapping({"insightflow": raw})


def _violation(raw: dict[str, Any]) -> ZeroCostViolationError:
    with pytest.raises(ZeroCostViolationError) as info:
        _load(raw)
    return info.value


def test_default_profile_passes() -> None:
    loaded = _load({})
    assert loaded.config.profile == "zero_cost"
    assert loaded.outside_zero_cost == ()
    assert loaded.banner is None


@pytest.mark.parametrize(
    ("raw", "key", "rule"),
    [
        ({"privacy": {"offline_only": False}}, "privacy.offline_only", "ZC-R1"),
        ({"privacy": {"external_model_calls": True}}, "privacy.external_model_calls", "ZC-R2"),
        ({"models": {"allow_remote_fallback": True}}, "models.allow_remote_fallback", "ZC-R3"),
        ({"models": {"default_provider": "openai"}}, "models.default_provider", "ZC-R4"),
        (
            {"models": {"tiers": {"tier1": {"provider": "anthropic"}}}},
            "models.tiers.tier1.provider",
            "ZC-R4",
        ),
        (
            {"retrieval": {"embeddings": {"provider": "remote"}}},
            "retrieval.embeddings.provider",
            "ZC-R5",
        ),
        ({"retrieval": {"vector": {"engine": "pinecone"}}}, "retrieval.vector.engine", "ZC-R6"),
        ({"cache": {"engine": "redis"}}, "cache.engine", "ZC-R7"),
        ({"metadata": {"store": "postgres"}}, "metadata.store", "ZC-R7"),
        (
            {
                "models": {
                    "tiers": {
                        "tier1": {"provider": "ollama", "base_url": "http://gpu.example.com:11434"}
                    }
                }
            },
            "models.tiers.tier1.base_url",
            "ZC-R8",
        ),
        (
            {"observability": {"traces": "otlp", "otlp_endpoint": "https://otel.vendor.io:4318"}},
            "observability.otlp_endpoint",
            "ZC-R8",
        ),
        (
            {"models": {"tiers": {"tier1": {"api_key": "sk-live-123"}}}},
            "models.tiers.tier1.api_key",
            "ZC-R9",
        ),
    ],
)
def test_each_rule_names_the_offending_key(raw: dict[str, Any], key: str, rule: str) -> None:
    err = _violation(raw)
    assert err.code == "IF-CFG-ZC-VIOLATION"
    assert str(err).startswith("IF-CFG-ZC-VIOLATION: ")
    assert key in str(err)
    assert (key, rule) in {(f.key, f.rule) for f in err.findings}


def test_violation_lists_every_offending_key() -> None:
    err = _violation(
        {"privacy": {"external_model_calls": True}, "models": {"default_provider": "openai"}}
    )
    assert {f.key for f in err.findings} == {
        "privacy.external_model_calls",
        "models.default_provider",
    }


def test_credentials_are_redacted_in_the_error() -> None:
    err = _violation({"models": {"tiers": {"tier1": {"api_key": "sk-live-SECRET"}}}})
    assert "sk-live-SECRET" not in str(err)
    assert "<redacted>" in str(err)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434",
        "http://localhost:11434",
        "http://[::1]:11434",
        "unix:///run/ollama.sock",
    ],
)
def test_loopback_urls_are_allowed(url: str) -> None:
    loaded = _load(
        {"models": {"tiers": {"tier1": {"provider": "ollama", "base_url": url, "enabled": True}}}}
    )
    assert loaded.outside_zero_cost == ()


def test_connectors_are_exempt_from_remote_url_scan() -> None:
    # Querying the adopter's existing database in place is not new spend (ZC-06).
    loaded = _load(
        {"connectors": [{"id": "pos", "kind": "postgres", "dsn": "postgresql://db.internal/pos"}]}
    )
    assert loaded.config.connectors[0].dsn == "postgresql://db.internal/pos"


def test_guard_runs_before_schema_so_unknown_remote_keys_are_named() -> None:
    err = _violation({"retrieval": {"vector": {"hosted_url": "https://vectors.example.net"}}})
    assert "retrieval.vector.hosted_url" in str(err)


def test_extended_profile_allows_with_banner() -> None:
    loaded = _load(
        {
            "profile": "extended",
            "privacy": {"offline_only": False, "external_model_calls": True},
            "models": {"default_provider": "openai"},
        }
    )
    assert {f.key for f in loaded.outside_zero_cost} == {
        "privacy.offline_only",
        "privacy.external_model_calls",
        "models.default_provider",
    }
    assert loaded.banner is not None
    assert loaded.banner.startswith("OUTSIDE ZERO-COST PROFILE")


def test_scan_is_deterministic_and_sorted() -> None:
    raw = {"models": {"default_provider": "x"}, "cache": {"engine": "redis"}}
    assert scan(raw) == scan(dict(reversed(list(raw.items()))))
    assert [f.key for f in scan(raw)] == sorted(f.key for f in scan(raw))


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("127.8.9.10", True),
        ("::1", True),
        ("[::1]", True),
        ("localhost", True),
        (None, True),
        ("10.0.0.5", False),
        ("192.168.1.2", False),
        ("api.openai.com", False),
        ("localhost.evil.com", False),
    ],
)
def test_is_loopback_host(host: str | None, expected: bool) -> None:
    assert is_loopback_host(host) is expected
