"""UI-01 input suggestions: verified queries and the persona's KPI set, policy-filtered.

A suggestion is offered only when every metric and dimension it uses is granted to the
principal, so the list never reveals a metric the principal cannot ask about (R1). KPI
suggestions come from metrics whose ``persona_default`` lists the resolved persona and that
are certified; verified queries must be active (approved and not quarantined, IF-SYS-100).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime
from typing import TYPE_CHECKING, Any

from insightflow.context.personas import resolve_persona
from insightflow.context.user_context import UserContext
from insightflow.errors import AuthError, RequestError

if TYPE_CHECKING:
    from insightflow.api.ask import AskService

MAX_PREFIX = 200
MAX_LIMIT = 20
_SLOT = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def _walk(node: Any) -> Iterator[tuple[str, str]]:
    """Yield ("metric"|"dimension", id) for every reference inside a raw IR dict."""
    if isinstance(node, dict):
        if node.get("kind") in ("metric", "dimension") and isinstance(node.get("id"), str):
            yield node["kind"], node["id"]
        for key, value in node.items():
            if key in ("metrics", "dimensions", "candidate_dims") and isinstance(value, list):
                kind = "metric" if key == "metrics" else "dimension"
                yield from ((kind, v) for v in value if isinstance(v, str))
            elif key == "metric" and isinstance(value, str):
                yield "metric", value
            else:
                yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _render(text: str, slots: dict[str, Any]) -> str | None:
    """Fill ``{slot}`` placeholders with display defaults; ``None`` if one cannot be."""
    out = text
    for name in _SLOT.findall(text):
        slot = slots.get(name)
        kind = getattr(slot, "type", None)
        if kind == "time":
            value = "this month"
        elif kind == "integer":
            value = str(slot.default if slot.default is not None else 5)  # type: ignore[union-attr]
        else:
            return None  # a member value we cannot pick on the user's behalf
        out = out.replace("{" + name + "}", value)
    return " ".join(out.split())


def _matches(text: str, prefix: str) -> bool:
    if not prefix:
        return True
    t, p = text.lower(), prefix.lower().strip()
    return p in t or all(any(w.startswith(q) for w in t.split()) for q in p.split())


def suggestions(
    svc: AskService, ctx: UserContext, *, prefix: str = "", limit: int = 8, now: datetime
) -> list[dict[str, Any]]:
    if len(prefix) > MAX_PREFIX:
        raise RequestError(f"prefix is longer than {MAX_PREFIX} characters")
    if not 1 <= limit <= MAX_LIMIT:
        raise RequestError(f"limit must be between 1 and {MAX_LIMIT}")
    model = svc.model_for(ctx)
    decision = svc.policy.decide(ctx, model, now=now)
    if not decision.sees_anything or not decision.metrics:
        return []
    try:
        persona = resolve_persona(ctx, svc.config.config.personas.role_map).persona
    except AuthError:
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(text: str, kind: str, metric_ids: list[str]) -> None:
        key = text.lower()
        if key not in seen and _matches(text, prefix):
            seen.add(key)
            out.append({"text": text, "kind": kind, "metric_ids": metric_ids})

    for entry in svc.vql.active_entries(ctx.tenant_id):
        refs = set(_walk(entry.ir))
        metrics = sorted(i for k, i in refs if k == "metric")
        dims = {i for k, i in refs if k == "dimension"}
        if not set(metrics) <= decision.metrics or not dims <= decision.dimensions:
            continue
        text = _render(entry.canonical, dict(entry.slots))
        if text:
            add(text[:1].upper() + text[1:], "verified_query", metrics)
    approved = svc.approved_for(ctx.tenant_id)
    for m in model.model.metrics:
        if (
            persona in m.persona_default
            and m.id in decision.metrics
            and (m.id, m.version) in approved
        ):
            add(f"{m.label} this month", "kpi", [m.id])
    return out[:limit]
