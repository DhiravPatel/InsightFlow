"""Anonymized peer benchmarks (OH-05): "how does my store rank?".

Only metrics the semantic model publishes with ``peer_benchmark: anonymized`` qualify, and the
principal must be granted the metric. The metric is computed for every member of the
org-bound dimension (for example every outlet), which is the one place InsightFlow reads
beyond the principal's row scope, so what leaves is restricted:

* the principal's **own** members, each with its own value (which they may already see) and
  a **rank bucket** (top 10%, top 25%, above median, below median, bottom 25%) instead of a
  rank or a peer's identity;
* the group size and the peer **median and quartiles**, never a single other member's value,
  name or exact rank;
* nothing at all when fewer than ``max(5, privacy.min_group_size)`` members have a value.

Direction follows the metric (``down_good``: lower ranks higher). Small-cell suppression still
applies inside the query. Every request is audited (``peer.benchmark``, buckets only, no
values), and the narrative goes through the claim checker like every other answer.
"""

from __future__ import annotations

import statistics
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict

from insightflow.audit.log import AuditEvent
from insightflow.claims.checker import check as check_claims
from insightflow.context.user_context import UserContext
from insightflow.errors import AuthError, RequestError
from insightflow.evidence.bundle import EvidenceBundle
from insightflow.execute.coordinator import TabularResult
from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import MetricQuery, RelativeRange, TimeSpec
from insightflow.policy.engine import GENERIC_DENIAL

if TYPE_CHECKING:
    from insightflow.api.ask import AskService

Bucket = Literal["top 10%", "top 25%", "above median", "below median", "bottom 25%"]
PERIODS: dict[str, tuple[RelativeRange, str]] = {
    "today": (RelativeRange(unit="day", offset=0), "today"),
    "yesterday": (RelativeRange(unit="day", offset=-1), "yesterday"),
    "this_week": (RelativeRange(unit="week", to_date=True), "this week"),
    "last_week": (RelativeRange(unit="week", offset=-1), "last week"),
    "this_month": (RelativeRange(unit="month", to_date=True), "this month"),
    "last_month": (RelativeRange(unit="month", offset=-1), "last month"),
    "last_quarter": (RelativeRange(unit="quarter", offset=-1), "last quarter"),
}
MIN_PEERS = 5


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PeerStanding(_M):
    member: str
    value: Decimal
    bucket: Bucket


class PeerBenchmark(_M):
    metric_id: str
    period: str
    dimension: str
    peers: int
    median: Decimal
    lower_quartile: Decimal
    upper_quartile: Decimal
    standings: tuple[PeerStanding, ...]
    answer: str


def bucket(position: int, n: int) -> Bucket:
    """``position`` 1 = best of ``n``."""
    share = position / n
    if share <= 0.10:
        return "top 10%"
    if share <= 0.25:
        return "top 25%"
    if share <= 0.50:
        return "above median"
    if share <= 0.75:
        return "below median"
    return "bottom 25%"


def benchmark(
    svc: AskService,
    ctx: UserContext,
    metric_id: str,
    *,
    period: str,
    source_id: str,
    now: datetime | None,
) -> PeerBenchmark:
    now = now or datetime.now(UTC)
    if period not in PERIODS:
        raise RequestError(f"period must be one of {sorted(PERIODS)}")
    p = svc.plan("peer benchmark", ctx, now)
    model = p.model
    metric = model.model.metric(metric_id)

    def audit(outcome: str, **extra: Any) -> None:
        svc.audit.append(
            AuditEvent(
                ctx.tenant_id,
                ctx.user_id,
                "peer.benchmark",
                outcome,
                p.request_id,
                {"metric": metric_id, "period": period, **extra},
            )
        )

    if (
        metric is None
        or metric_id not in p.decision.metrics
        or metric.peer_benchmark != "anonymized"
    ):
        audit("denied")
        raise AuthError(GENERIC_DENIAL, code="IF-AUTH-PEER")
    bound = [b.dimension for b in svc.policy.policy.org.bindings]
    dim = next((d.id for d in model.model.dimensions if d.id in bound), None)
    if dim is None:
        raise RequestError(
            "no org-bound dimension to compare peers on", code="IF-REQUEST-PEER-UNSUPPORTED"
        )
    rng, label = PERIODS[period]
    q = MetricQuery(metrics=(metric_id,), dimensions=(dim,), time=TimeSpec(range=rng))
    doc = IRDocument(root="n1", nodes={"n1": q})
    # The one governed read beyond the principal's scope: every member, then only aggregates
    # and the principal's own buckets leave this function.
    peer_decision = replace(
        p.decision, unscoped=True, row_filters=(), fingerprint=p.decision.fingerprint + ":peers"
    )
    executor = svc._executor(source_id, ctx)
    result = executor.run(doc, model, peer_decision, svc._opts(p, source_id, now))
    res = result.nodes["n1"]
    assert isinstance(res, TabularResult)
    key_col = (
        next(c.name for c in res.output if c.role == "dimension_key")
        if any(c.role == "dimension_key" for c in res.output)
        else dim
    )
    rows: list[tuple[Any, Any, Decimal]] = [
        (r.get(key_col, r.get(dim)), r.get(dim), Decimal(str(r[metric_id])))
        for r in res.records()
        if r.get(metric_id) is not None
    ]
    n = len(rows)
    need = max(MIN_PEERS, svc.config.config.privacy.min_group_size)
    if n < need:
        audit("too_small", peers=n)
        raise RequestError(
            f"fewer than {need} peers have a value, so no benchmark is shown",
            code="IF-REQUEST-PEER-GROUP",
        )
    best_first = sorted(rows, key=lambda r: r[2], reverse=metric.direction != "down_good")
    mine = {str(v) for f in p.decision.row_filters if f.dimension == dim for v in f.values}
    standings = []
    for pos, (k, name, v) in enumerate(best_first, start=1):
        if p.decision.unscoped or str(k) in mine or str(name) in mine:
            standings.append(PeerStanding(member=str(name), value=v, bucket=bucket(pos, n)))
    values = [r[2] for r in rows]
    qs = statistics.quantiles(values, n=4, method="inclusive")
    median, lq, uq = (
        Decimal(str(statistics.median(values))),
        Decimal(str(qs[0])),
        Decimal(str(qs[2])),
    )
    ev = EvidenceBundle()
    for s in standings:
        ev.add("peer", s.member, s.value, metric.unit, "cell")
        ev.entities.add(s.member)
    for name_, v in (
        ("median", median),
        ("lower_quartile", lq),
        ("upper_quartile", uq),
        ("peers", Decimal(n)),
    ):
        ev.add("peer", name_, v, metric.unit if name_ != "peers" else None, "cell")
    from insightflow.narrative.templates import fmt

    def show(v: Decimal) -> str:
        return fmt(v, metric.unit, metric.currency, ctx.locale)

    parts = [
        f"{s.member} is in the {s.bucket} of {n} {dim}s for {metric.label.lower()} {label} "
        f"({show(s.value)})"
        for s in standings[:5]
    ]
    text = ("; ".join(parts) + ". " if parts else "") + f"The peer median is {show(median)}."
    checked = check_claims(text, ev).text
    audit("ok", peers=n, buckets=[s.bucket for s in standings])
    return PeerBenchmark(
        metric_id=metric_id,
        period=period,
        dimension=dim,
        peers=n,
        median=median,
        lower_quartile=lq,
        upper_quartile=uq,
        standings=tuple(standings),
        answer=checked,
    )
