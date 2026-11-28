"""Zero-cost configuration guard (ZC-CFG-01, IF-SYS-115-V03, ZC-08).

The guard runs on the *raw* configuration mapping, before schema validation, so that it can
name the exact offending key even when the key is unknown to the schema (for example a
``models.tiers.tier1.api_key`` someone pasted in).

Under ``profile: zero_cost`` every finding is a violation and startup fails with
``IF-CFG-ZC-VIOLATION``. Under ``profile: extended`` the same findings are allowed but are
returned as "Outside Zero-Cost profile" notices that the loader prints as a startup banner.

What counts as a remote dependency is decided in docs/DECISIONS.md ADR-007.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from insightflow.config.schema import (
    LOCAL_CACHE_ENGINES,
    LOCAL_EMBEDDING_PROVIDERS,
    LOCAL_METADATA_STORES,
    LOCAL_MODEL_PROVIDERS,
    LOCAL_VECTOR_ENGINES,
)
from insightflow.errors import ConfigError

#: Subtrees exempt from the generic remote-URL and credential scans. Connectors point at the
#: adopter's *existing* databases, which is querying data in place (ZC-06), not new spend.
_EXEMPT_SUBTREES: tuple[str, ...] = ("connectors",)

_URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_CREDENTIAL_KEY_RE = re.compile(
    r"(^|_)(api_?key|access_?key|secret_?key|auth_?token|bearer_?token|license_?key|licence_?key)$",
    re.IGNORECASE,
)
_LOOPBACK_NAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost"})


@dataclass(frozen=True, slots=True)
class Finding:
    """One configuration key that introduces (or may introduce) a remote dependency."""

    key: str
    value: str
    rule: str
    reason: str

    def describe(self) -> str:
        return f"{self.key}={self.value} [{self.rule}] {self.reason}"


class ZeroCostViolationError(ConfigError):
    """Raised at startup when ``profile: zero_cost`` config introduces a remote dependency."""

    code = "IF-CFG-ZC-VIOLATION"

    def __init__(self, findings: tuple[Finding, ...]) -> None:
        self.findings = findings
        lines = "; ".join(f.describe() for f in findings)
        super().__init__(
            f"profile 'zero_cost' forbids {len(findings)} key(s): {lines}. "
            "Remove the key(s), or set 'profile: extended' to accept Outside-Zero-Cost features."
        )


def is_loopback_host(host: str | None) -> bool:
    """True for loopback hosts and Unix-socket style URLs (no host)."""
    if host is None or host == "":
        return True  # e.g. unix:///run/ollama.sock or file:///...
    h = host.strip("[]").lower()
    if h in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _redact(key: str, value: object) -> str:
    if _CREDENTIAL_KEY_RE.search(key.rsplit(".", 1)[-1]):
        return "'<redacted>'"
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "...'"


def _walk(node: Any, prefix: str) -> Iterator[tuple[str, Any]]:
    if isinstance(node, Mapping):
        for k, v in node.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            yield path, v
            yield from _walk(v, path)
    elif isinstance(node, list | tuple):
        for i, v in enumerate(node):
            path = f"{prefix}[{i}]"
            yield path, v
            yield from _walk(v, path)


def _get(raw: Mapping[str, Any], dotted: str) -> Any:
    cur: Any = raw
    for part in dotted.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _exempt(path: str) -> bool:
    return any(path == s or path.startswith((s + ".", s + "[")) for s in _EXEMPT_SUBTREES)


def scan(raw: Mapping[str, Any]) -> tuple[Finding, ...]:
    """Return every key in ``raw`` (the mapping under ``insightflow:``) that is remote.

    Profile-independent: the caller decides whether findings are fatal (zero_cost) or
    banner-worthy (extended).
    """
    findings: list[Finding] = []

    def add(key: str, value: object, rule: str, reason: str) -> None:
        findings.append(Finding(key, _redact(key, value), rule, reason))

    # ZC-R1/ZC-R2: privacy switches.
    if _get(raw, "privacy.offline_only") is False:
        add("privacy.offline_only", False, "ZC-R1", "permits outbound network calls")
    if _get(raw, "privacy.external_model_calls") is True:
        add("privacy.external_model_calls", True, "ZC-R2", "enables remote model APIs (Tier X)")

    # ZC-R3/ZC-R4: models.
    if _get(raw, "models.allow_remote_fallback") is True:
        add("models.allow_remote_fallback", True, "ZC-R3", "falls back to a remote model")
    provider = _get(raw, "models.default_provider")
    if isinstance(provider, str) and provider not in LOCAL_MODEL_PROVIDERS:
        add("models.default_provider", provider, "ZC-R4", "is not a local model provider")
    tiers = _get(raw, "models.tiers")
    if isinstance(tiers, Mapping):
        for name, tier in tiers.items():
            if isinstance(tier, Mapping):
                p = tier.get("provider")
                if isinstance(p, str) and p not in LOCAL_MODEL_PROVIDERS:
                    add(f"models.tiers.{name}.provider", p, "ZC-R4", "is not a local provider")

    # ZC-R5..ZC-R7: storage and retrieval engines must be embedded.
    for key, allowed, rule in (
        ("retrieval.embeddings.provider", LOCAL_EMBEDDING_PROVIDERS, "ZC-R5"),
        ("retrieval.vector.engine", LOCAL_VECTOR_ENGINES, "ZC-R6"),
        ("cache.engine", LOCAL_CACHE_ENGINES, "ZC-R7"),
        ("metadata.store", LOCAL_METADATA_STORES, "ZC-R7"),
    ):
        value = _get(raw, key)
        if isinstance(value, str) and value not in allowed:
            add(key, value, rule, f"is not an embedded engine (allowed: {sorted(allowed)})")

    # ZC-R10: plugin tools with side effects (writes, outbound network) are not zero cost.
    effects = _get(raw, "plugins.allow_side_effects")
    if isinstance(effects, list | tuple) and effects:
        add(
            "plugins.allow_side_effects",
            list(effects),
            "ZC-R10",
            "permits plugin tools with side effects",
        )

    # ZC-R8/ZC-R9: generic scans outside connector definitions.
    for path, value in _walk(raw, ""):
        if _exempt(path):
            continue
        leaf = path.rsplit(".", 1)[-1]
        if _CREDENTIAL_KEY_RE.search(leaf) and value not in (None, ""):
            add(path, value, "ZC-R9", "is a credential for a remote service")
        elif isinstance(value, str) and _URL_RE.match(value):
            host = urlsplit(value).hostname
            if not is_loopback_host(host):
                add(path, value, "ZC-R8", f"points at non-loopback host {host!r}")

    # Stable order: by key then rule, de-duplicated.
    unique = {(f.key, f.rule): f for f in findings}
    return tuple(sorted(unique.values(), key=lambda f: (f.key, f.rule)))


def enforce(raw: Mapping[str, Any]) -> tuple[Finding, ...]:
    """Apply the profile rule. Raises under zero_cost; returns notices under extended."""
    findings = scan(raw)
    profile = raw.get("profile", "zero_cost")
    if findings and profile != "extended":
        raise ZeroCostViolationError(findings)
    return findings
