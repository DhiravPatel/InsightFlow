"""Configuration loader: YAML -> zero-cost guard -> typed schema -> cross-field checks."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from insightflow.config.schema import (
    IR_MAX_DEPTH,
    IR_MAX_NODES,
    LOCAL_MODEL_PROVIDERS,
    InsightFlowConfig,
)
from insightflow.config.zero_cost import Finding, enforce
from insightflow.errors import ConfigError

log = logging.getLogger("insightflow.config")

MAX_CONFIG_BYTES = 1_048_576
ROOT_KEY = "insightflow"


@dataclass(frozen=True, slots=True)
class LoadedConfig:
    config: InsightFlowConfig
    #: Outside-Zero-Cost notices (only non-empty under ``profile: extended``; ZC-08).
    outside_zero_cost: tuple[Finding, ...]
    #: SHA-256 of the canonical JSON of the fully-defaulted config.
    fingerprint: str
    #: The file the config was read from (None for in-memory configs).
    source_path: Path | None = None

    @property
    def base_dir(self) -> Path:
        """Directory that relative paths in the config are resolved against."""
        return self.source_path.parent if self.source_path is not None else Path.cwd()

    def resolve_path(self, value: str) -> Path:
        p = Path(value).expanduser()
        return p if p.is_absolute() else (self.base_dir / p)

    @property
    def banner(self) -> str | None:
        if not self.outside_zero_cost:
            return None
        items = "\n".join(f"  - {f.describe()}" for f in self.outside_zero_cost)
        return "OUTSIDE ZERO-COST PROFILE: the following features may add cost or egress:\n" + items


def config_fingerprint(config: InsightFlowConfig) -> str:
    canonical = json.dumps(config.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _cross_field_checks(cfg: InsightFlowConfig) -> None:
    remote_providers = [
        p
        for p in (
            cfg.models.default_provider,
            *(t.provider for t in cfg.models.tiers.values() if t.enabled),
        )
        if p not in LOCAL_MODEL_PROVIDERS
    ]
    if remote_providers and not cfg.privacy.external_model_calls:
        raise ConfigError(
            f"remote model provider(s) {sorted(set(remote_providers))} require "
            "privacy.external_model_calls: true (spec VIII.3 Tier X)"
        )
    if cfg.profile == "zero_cost" and (
        cfg.ir.max_depth > IR_MAX_DEPTH or cfg.ir.max_nodes > IR_MAX_NODES
    ):
        raise ConfigError(
            f"ir limits may be lowered but not raised under profile 'zero_cost' "
            f"(max_depth <= {IR_MAX_DEPTH}, max_nodes <= {IR_MAX_NODES}; IR-V2-02)"
        )
    if cfg.privacy.external_model_calls and cfg.privacy.offline_only:
        raise ConfigError(
            "privacy.external_model_calls: true contradicts privacy.offline_only: true"
        )


def load_mapping(document: Mapping[str, Any], source_path: Path | None = None) -> LoadedConfig:
    """Validate an already-parsed config document (must contain the ``insightflow`` root)."""
    if not isinstance(document, Mapping) or ROOT_KEY not in document:
        raise ConfigError(f"config must be a mapping with a top-level '{ROOT_KEY}:' key")
    extra_roots = set(document) - {ROOT_KEY}
    if extra_roots:
        raise ConfigError(f"unknown top-level key(s): {sorted(map(str, extra_roots))}")
    raw = document[ROOT_KEY]
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ConfigError(f"'{ROOT_KEY}:' must be a mapping")

    findings = enforce(raw)  # raises ZeroCostViolationError under zero_cost

    try:
        cfg = InsightFlowConfig.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise ConfigError(problems) from None

    _cross_field_checks(cfg)
    loaded = LoadedConfig(cfg, findings, config_fingerprint(cfg), source_path)
    if loaded.banner:
        log.warning(loaded.banner)
    return loaded


def load_config(path: str | Path) -> LoadedConfig:
    """Load and validate ``insightflow.yaml``."""
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError as exc:
        raise ConfigError(f"cannot read config file {p}: {exc.strerror}") from None
    if size > MAX_CONFIG_BYTES:
        raise ConfigError(f"config file {p} is {size} bytes (limit {MAX_CONFIG_BYTES})")
    try:
        document = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"config file {p} is not valid YAML: {exc}") from None
    return load_mapping(document, p.resolve())


def default_config() -> LoadedConfig:
    """The zero-cost profile with every default applied."""
    return load_mapping({ROOT_KEY: {}})
