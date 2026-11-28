"""The adopter corpus (ACC-M19): golden cases owners add by hand, alongside fix cases.

A case joins the corpus as ``active`` only when it passes right now (replayed in a sandbox).
A corpus describes behaviour the owner has confirmed, so a case that already fails is kept as
a ``candidate`` with the reason, for the owner to fix or correct. ``revalidate`` re-checks
quarantined or candidate cases after a schema change or a fix.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext
from insightflow.improve.replay import GoldenCase, evaluate, sandbox


def case_id(case: GoldenCase) -> str:
    body = json.dumps(case.model_dump(mode="json"), sort_keys=True)
    return "case_" + hashlib.sha256(body.encode()).hexdigest()[:16]


def add(
    engine: InsightFlow,
    ctx: UserContext,
    cases: Sequence[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    engine.require_governance(ctx)
    parsed = [GoldenCase.model_validate(c) for c in cases]
    rows: list[dict[str, Any]] = [
        {
            "case_id": case_id(g),
            "question": g.question,
            "principal": g.principal.model_dump(mode="json"),
            "expect": g.expect.model_dump(mode="json"),
            "source": "manual",
            "added_by": ctx.user_id,
        }
        for g in parsed
    ]
    with sandbox(engine) as sb:
        outcomes = {o.case_id: o for o in evaluate(sb, rows, now=now)}
    out = []
    for r in rows:
        o = outcomes[r["case_id"]]
        engine.store().put_case(
            ctx.tenant_id, {**r, "status": "active" if o.passed else "candidate"}
        )
        out.append(
            {
                "case_id": r["case_id"],
                "status": "active" if o.passed else "candidate",
                "detail": o.detail,
            }
        )
    return out


def revalidate(
    engine: InsightFlow, ctx: UserContext, *, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Re-check every quarantined or candidate case; passing ones become active again."""
    engine.require_governance(ctx)
    store = engine.store()
    # Quarantined cases of any source; candidates only when owner-written (a fix's candidate
    # case becomes active only with its fix).
    todo = [
        c
        for c in store.cases(ctx.tenant_id)
        if c["status"] == "quarantined" or (c["status"] == "candidate" and c["source"] == "manual")
    ]
    if not todo:
        return []
    with sandbox(engine) as sb:
        outcomes = {o.case_id: o for o in evaluate(sb, todo, now=now)}
    out = []
    for c in todo:
        o = outcomes[c["case_id"]]
        if o.passed:
            store.put_case(ctx.tenant_id, {**c, "status": "active"})
            store.release(ctx.tenant_id, "case", c["case_id"])
        out.append({"case_id": c["case_id"], "passed": o.passed, "detail": o.detail})
    return out
