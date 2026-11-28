"""Feedback-to-fix workflow (IF-SYS-118-V03/V04, ACC-M18, SEC2-14).

``propose`` → ``approve`` (replay in a sandbox, activate only if clean) or ``reject``.

* **Fix types (V03).** ``synonym`` (a term for a metric or dimension), ``value_alias`` (a
  member alias in the value index), ``verified_query`` (an approved question template),
  ``metric_version`` (a versioned definition change; uncertified until re-certified) and
  ``clarification_rule`` (a term that must always ask which metric was meant).
* **Golden cases.** Every fix carries one, which becomes part of the adopter corpus once the
  fix is active.
* **Feedback never auto-promotes (SEC2-14).** Proposing and approving are governance
  actions. With ``improvement.four_eyes`` (default on), the approver must not be the
  proposer.
* **Regression guard (V04).** Approval replays the whole active corpus, plus the fix's own
  case, before and after applying the fix inside a sandbox copy of the store. The fix
  activates only when no case regresses and its own case passes. Otherwise it is
  ``blocked`` and nothing changes. For a ``metric_version`` fix, the new version's golden
  metric tests must also pass in the sandbox.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.audit.log import AuditEvent
from insightflow.context.user_context import UserContext
from insightflow.errors import RequestError
from insightflow.improve.overlays import METRIC_FIELDS, OVERLAY_KINDS
from insightflow.improve.replay import GoldenCase, evaluate, sandbox, summarize

KINDS = ("synonym", "value_alias", "verified_query", "metric_version", "clarification_rule")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _validate(
    engine: InsightFlow, ctx: UserContext, kind: str, payload: dict[str, Any]
) -> dict[str, Any]:
    model = engine.semantic_model(ctx)
    m = model.model

    def need(keys: tuple[str, ...]) -> None:
        missing = [k for k in keys if not isinstance(payload.get(k), str) or not payload[k].strip()]
        if missing:
            raise RequestError(f"{kind} fix needs {', '.join(missing)}")

    if kind == "synonym":
        need(("target_kind", "target_id", "term"))
        if payload["target_kind"] not in ("metric", "dimension"):
            raise RequestError("target_kind must be metric or dimension")
        found = (
            m.metric(payload["target_id"])
            if payload["target_kind"] == "metric"
            else m.dimension(payload["target_id"])
        )
        if found is None:
            raise RequestError(f"unknown {payload['target_kind']} {payload['target_id']!r}")
        term = payload["term"].strip().lower()
        owner = model.vocabulary.get(term)
        if owner is not None and owner != payload["target_id"]:
            # SM-02: a collision becomes a clarification rule, never a silent winner.
            raise RequestError(
                f"{term!r} already means {owner!r}; propose a clarification_rule instead"
            )
        return {
            "target_kind": payload["target_kind"],
            "target_id": payload["target_id"],
            "term": term,
        }
    if kind == "clarification_rule":
        # SM-02: a term is ambiguous only between named metrics; the rule makes it mean all of
        # them, so the engine asks which one instead of picking.
        need(("term",))
        options = sorted({str(o) for o in payload.get("options") or ()})
        if len(options) < 2:
            raise RequestError("a clarification_rule needs at least two metric options")
        unknown = [o for o in options if m.metric(o) is None]
        if unknown:
            raise RequestError(f"unknown metric(s) {unknown}")
        return {"term": payload["term"].strip().lower(), "options": options}
    if kind == "value_alias":
        need(("dimension", "alias", "value"))
        if m.dimension(payload["dimension"]) is None:
            raise RequestError(f"unknown dimension {payload['dimension']!r}")
        return {k: payload[k].strip() for k in ("dimension", "alias", "value")}
    if kind == "verified_query":
        from insightflow.vql.library import validate_entry

        entry = dict(payload.get("entry") or {})
        entry.setdefault("owner", ctx.user_id)
        entry.setdefault("test_result_hash", "0" * 64)  # replaced by the replay hash on approval
        validate_entry(entry, model)
        return {"entry": entry}
    if kind == "metric_version":
        need(("metric_id",))
        metric = m.metric(payload["metric_id"])
        if metric is None:
            raise RequestError(f"unknown metric {payload['metric_id']!r}")
        changes = dict(payload.get("changes") or {})
        bad = sorted(set(changes) - METRIC_FIELDS)
        if not changes or bad:
            raise RequestError(f"changes must be a non-empty subset of {sorted(METRIC_FIELDS)}")
        return {"metric_id": metric.id, "changes": changes, "version": metric.version + 1}
    raise RequestError(f"kind must be one of {list(KINDS)}")


def propose(
    engine: InsightFlow,
    ctx: UserContext,
    kind: str,
    payload: dict[str, Any],
    case: dict[str, Any],
    *,
    cluster_key: str | None = None,
    request_ids: tuple[str, ...] = (),
) -> dict[str, Any]:
    engine.require_governance(ctx)
    clean = _validate(engine, ctx, kind, payload)
    golden = GoldenCase.model_validate(case)
    store = engine.store()
    fix_id = "fix_" + uuid.uuid4().hex[:12]
    case_id = "case_" + fix_id[4:]
    store.put_case(
        ctx.tenant_id,
        {
            "case_id": case_id,
            "question": golden.question,
            "principal": golden.principal.model_dump(mode="json"),
            "expect": golden.expect.model_dump(mode="json"),
            "source": f"fix:{fix_id}",
            "added_by": ctx.user_id,
            "status": "candidate",
        },
    )
    fix = {
        "fix_id": fix_id,
        "kind": kind,
        "payload": clean,
        "case_id": case_id,
        "cluster_key": cluster_key,
        "proposed_by": ctx.user_id,
        "proposed_at": _now(),
        "status": "proposed",
        "request_ids": list(request_ids),
    }
    store.put_fix(ctx.tenant_id, {**fix, "payload": {**clean, "_request_ids": list(request_ids)}})
    _audit(engine, ctx, "fix.propose", "proposed", {"fix_id": fix_id, "kind": kind})
    return fix


def _get(engine: InsightFlow, ctx: UserContext, fix_id: str) -> dict[str, Any]:
    for f in engine.store().fixes(ctx.tenant_id):
        if f["fix_id"] == fix_id:
            return f
    raise RequestError(f"unknown fix {fix_id!r}", code="IF-REQUEST-UNKNOWN")


def _apply(engine: InsightFlow, ctx: UserContext, fix: dict[str, Any], replay_hash: str) -> None:
    """Make ``fix`` active in ``engine``'s store (live or sandbox) with its side effects."""
    store = engine.store()
    p = {k: v for k, v in fix["payload"].items() if not k.startswith("_")}
    if fix["kind"] == "value_alias":
        engine.set_value_alias(ctx, p["dimension"], p["alias"], p["value"])
    elif fix["kind"] == "verified_query":
        entry = {**p["entry"], "approved_at": _now(), "test_result_hash": replay_hash}
        engine.add_verified_queries(ctx, [entry])
    store.put_fix(
        ctx.tenant_id,
        {**fix, "status": "active", "reviewed_by": ctx.user_id, "reviewed_at": _now()},
    )
    case = next((c for c in store.cases(ctx.tenant_id) if c["case_id"] == fix["case_id"]), None)
    if case is not None:
        store.put_case(ctx.tenant_id, {**case, "status": "active"})
    if fix["kind"] in OVERLAY_KINDS:
        engine.reload_semantic_model(ctx)


def approve(
    engine: InsightFlow, ctx: UserContext, fix_id: str, *, now: datetime | None = None
) -> dict[str, Any]:
    engine.require_governance(ctx)
    fix = _get(engine, ctx, fix_id)
    if fix["status"] != "proposed":
        raise RequestError(f"fix {fix_id} is {fix['status']}, not proposed")
    if engine.config.config.improvement.four_eyes and fix["proposed_by"] == ctx.user_id:
        raise RequestError(
            "four-eyes: a fix cannot be approved by the person who proposed it",
            code="IF-REQUEST-FOUR-EYES",
        )
    tenant = ctx.tenant_id
    with sandbox(engine) as sb:
        corpus = sb.store().cases(tenant, "active")
        own = next(c for c in sb.store().cases(tenant) if c["case_id"] == fix["case_id"])
        before = evaluate(sb, corpus, now=now)
        _apply(sb, ctx, fix, "0" * 64)
        after = evaluate(sb, [*corpus, own], now=now)
        golden: list[dict[str, Any]] = []
        if fix["kind"] == "metric_version":
            mid = fix["payload"]["metric_id"]
            source = sb.config.config.connectors[0].id
            golden = [
                {"test_id": o.test_id, "passed": o.passed, "detail": o.detail}
                for o in sb.run_golden_tests(ctx, source, [mid])
            ]
    base = {o.case_id: o for o in before}
    regressions = [
        o.case_id for o in after if o.case_id in base and base[o.case_id].passed and not o.passed
    ]
    own_after = next(o for o in after if o.case_id == fix["case_id"])
    new_cw = [
        o.case_id
        for o in after
        if o.confident_wrong and not (o.case_id in base and base[o.case_id].confident_wrong)
    ]
    failed_golden = [g["test_id"] for g in golden if not g["passed"]]
    report = {
        "before": summarize(before),
        "after": summarize(after),
        "regressions": regressions,
        "new_confident_wrong": new_cw,
        "fix_case": {"passed": own_after.passed, "detail": own_after.detail},
        "golden_tests": golden,
        "ok": not regressions and own_after.passed and not failed_golden and not new_cw,
    }
    replay_hash = hashlib.sha256(
        json.dumps(report, sort_keys=True, default=str).encode()
    ).hexdigest()
    report["hash"] = replay_hash
    engine.store().put_replay(tenant, "fix_" + fix_id + "_" + uuid.uuid4().hex[:6], "fix", report)
    if report["ok"]:
        _apply(engine, ctx, {**fix, "replay": report}, replay_hash)
        rids = fix["payload"].get("_request_ids") or []
        if rids:
            engine.store().mark_feedback_triaged(tenant, rids, fix_id)
        status = "active"
    else:
        status = "blocked"
        engine.store().put_fix(
            tenant,
            {
                **fix,
                "status": "blocked",
                "reviewed_by": ctx.user_id,
                "reviewed_at": _now(),
                "replay": report,
            },
        )
    _audit(engine, ctx, "fix.approve", status, {"fix_id": fix_id, "regressions": regressions})
    return {**_get(engine, ctx, fix_id), "replay": report}


def reject(engine: InsightFlow, ctx: UserContext, fix_id: str) -> dict[str, Any]:
    engine.require_governance(ctx)
    fix = _get(engine, ctx, fix_id)
    if fix["status"] not in ("proposed", "blocked"):
        raise RequestError(f"fix {fix_id} is {fix['status']}")
    engine.store().put_fix(
        ctx.tenant_id,
        {**fix, "status": "rejected", "reviewed_by": ctx.user_id, "reviewed_at": _now()},
    )
    _audit(engine, ctx, "fix.reject", "rejected", {"fix_id": fix_id})
    return _get(engine, ctx, fix_id)


def _audit(
    engine: InsightFlow, ctx: UserContext, action: str, outcome: str, payload: dict[str, Any]
) -> None:
    engine.audit_log().append(
        AuditEvent(ctx.tenant_id, ctx.user_id, action, outcome, None, payload)
    )
