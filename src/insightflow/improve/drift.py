"""Drift monitoring (ACC-M19) and calibration drift (IF-SYS-111-V04).

``insightflow corpus replay`` is scheduled by the host (weekly). It replays the active
adopter corpus in a sandbox (fresh computation, no answer cache), compares the result with
the previous drift run and raises alerts for:

* ``regression``: accuracy dropped by more than ``improvement.max_drop_pts`` points;
* ``confident_wrong``: a case is now wrong while the engine was highly confident, and it was
  not already confident-wrong last time;
* ``calibration_drift``: the expected calibration error of confidence scores against
  outcomes exceeds ``improvement.ece_limit``. This is judged only with at least
  ``min_cases_for_ece`` cases. ``refit=True`` then fits and installs a new calibration from
  the replay.

Alerts are returned, recorded in ``replay_runs`` and appended to the audit chain; the CLI
exits non-zero so the host scheduler can page someone.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.audit.log import AuditEvent
from insightflow.confidence.calibration import Calibration, ece
from insightflow.context.user_context import UserContext
from insightflow.improve.replay import Outcome, evaluate, sandbox, summarize


def assess(
    outcomes: Sequence[Outcome],
    previous: dict[str, Any] | None,
    *,
    max_drop_pts: float,
    ece_limit: float,
    min_cases_for_ece: int,
) -> dict[str, Any]:
    """Pure: the drift summary and alerts for ``outcomes`` against the previous run."""
    s = summarize(outcomes)
    alerts: list[dict[str, Any]] = []
    if previous and previous.get("accuracy") is not None and s["accuracy"] is not None:
        drop = (previous["accuracy"] - s["accuracy"]) * 100
        if drop > max_drop_pts:
            alerts.append({"kind": "regression", "drop_pts": round(drop, 2)})
    before = set((previous or {}).get("confident_wrong", []))
    new_cw = sorted(set(s["confident_wrong"]) - before)
    if new_cw:
        alerts.append({"kind": "confident_wrong", "cases": new_cw})
    s["ece"] = None
    if len(outcomes) >= min_cases_for_ece:
        s["ece"] = round(ece([(o.score, int(o.passed)) for o in outcomes]), 4)
        if s["ece"] > ece_limit:
            alerts.append({"kind": "calibration_drift", "ece": s["ece"], "limit": ece_limit})
    s["alerts"] = alerts
    return s


def run(
    engine: InsightFlow,
    ctx: UserContext,
    *,
    now: datetime | None = None,
    refit: bool = False,
) -> dict[str, Any]:
    engine.require_governance(ctx)
    cfg = engine.config.config.improvement
    cases = engine.store().cases(ctx.tenant_id, "active")
    with sandbox(engine) as sb:
        outcomes = evaluate(sb, cases, now=now)
    prev = engine.store().replays(ctx.tenant_id, "drift", 1)
    report = assess(
        outcomes,
        prev[0] if prev else None,
        max_drop_pts=cfg.max_drop_pts,
        ece_limit=cfg.ece_limit,
        min_cases_for_ece=cfg.min_cases_for_ece,
    )
    if refit and any(a["kind"] == "calibration_drift" for a in report["alerts"]):
        cal = Calibration.fit([(o.route, o.score, int(o.passed)) for o in outcomes])
        report["refit_version"] = engine.install_calibration(ctx, cal, source="drift replay")
    engine.store().put_replay(ctx.tenant_id, "drift_" + uuid.uuid4().hex[:12], "drift", report)
    if engine.alerts is not None:  # ZC-OPS-04
        for a in report["alerts"]:
            engine.alerts.emit(
                f"drift.{a['kind']}",
                "warning",
                f"drift replay alert: {a['kind']}",
                {"tenant_id": ctx.tenant_id, **{k: v for k, v in a.items() if k != "kind"}},
                dedupe_key=f"drift:{ctx.tenant_id}:{a['kind']}:{report['accuracy']}",
            )
    engine.audit_log().append(
        AuditEvent(
            ctx.tenant_id,
            ctx.user_id,
            "drift.replay",
            "alert" if report["alerts"] else "ok",
            None,
            {"cases": report["cases"], "accuracy": report["accuracy"], "alerts": report["alerts"]},
        )
    )
    return report
