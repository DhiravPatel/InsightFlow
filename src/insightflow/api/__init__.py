"""Public API. Phase 1: lifecycle, discovery, semantic model, compile, golden tests.
``ask`` / ``ask_stream`` / ``explain`` and response contract v2 arrive in M9 (ADR-006)."""

from insightflow.api.client import DiscoveryResult, InsightFlow, State

__all__ = ["DiscoveryResult", "InsightFlow", "State"]
