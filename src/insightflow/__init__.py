"""InsightFlow: embeddable, zero-cost "ask your business data" framework.

Status: Phase 1 (deterministic embedded core). See docs/PROGRESS.md for what is implemented.
"""

__version__ = "0.1.0"

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext

__all__ = ["InsightFlow", "UserContext", "__version__"]
