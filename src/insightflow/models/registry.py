"""Model routing (§62) and the sizing gate (ZC-HW-04).

A tier is used only when it is enabled in config, its provider is local, and the host sizing
profile allows it; otherwise the tier is refused with a logged reason and the deterministic
path answers alone. The tier actually used is always reported (``provenance.model``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from insightflow.config.schema import ModelsConfig, ModelTierConfig
from insightflow.models.base import ModelError, Provider
from insightflow.models.providers import LlamaCppProvider, OllamaProvider


@dataclass
class ModelRegistry:
    providers: dict[int, Provider] = field(default_factory=dict)
    refused: dict[int, str] = field(default_factory=dict)
    max_tokens: dict[int, int] = field(default_factory=dict)

    def provider(self, tier: int) -> Provider | None:
        return self.providers.get(tier)

    @property
    def enabled(self) -> bool:
        return bool(self.providers)


def _build(cfg: ModelTierConfig, models: ModelsConfig, resolve: Any) -> Provider:
    if cfg.provider == "ollama":
        if not cfg.base_url:
            raise ModelError("ollama tier needs base_url (loopback)", code="IF-MODEL-CONFIG")
        return OllamaProvider(cfg.base_url, cfg.model or "llama3.2:3b")
    if cfg.provider == "llamacpp":
        if not cfg.model_path:
            raise ModelError("llamacpp tier needs model_path", code="IF-MODEL-CONFIG")
        return LlamaCppProvider(
            Path(resolve(cfg.model_path)),
            cfg.model_sha256,
            idle_unload_s=models.idle_unload_seconds,
        )
    raise ModelError(f"unknown model provider {cfg.provider!r}", code="IF-MODEL-CONFIG")


def build_registry(
    models: ModelsConfig, resolve: Any, allowed_tiers: tuple[int, ...] | None
) -> ModelRegistry:
    """``allowed_tiers`` comes from the sizing check; ``None`` skips it (tests, explicit
    opt-in)."""
    reg = ModelRegistry()
    for name, cfg in models.tiers.items():
        tier = 1 if name == "tier1" else 2
        if not cfg.enabled:
            continue
        if allowed_tiers is not None and tier not in allowed_tiers:
            reg.refused[tier] = f"tier {tier} refused by the host sizing check (ZC-HW-04)"
            continue
        try:
            reg.providers[tier] = _build(cfg, models, resolve)
            reg.max_tokens[tier] = cfg.max_tokens
        except ModelError as exc:
            reg.refused[tier] = exc.detail
    return reg
