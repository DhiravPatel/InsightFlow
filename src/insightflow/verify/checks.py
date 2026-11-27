"""Result verification (IF-SYS-040, ACC-M09/M10/M13/M14, IX.4 "never hide a failed check").

* **Reconciliation (ACC-M09):** for an additive atomic metric broken down by dimensions reachable
  without fan-out, with no top-N cut, no HAVING filter, no suppressed cell and no truncation, the
  sum of the parts must equal an independently computed total within tolerance.
* **Sanity bounds (ACC-M10):** every value must sit inside the metric's ``plausible_range``.
* **Freshness (ACC-M13):** when the metric declares ``freshness_sla`` and its base table has a
  watermark, a lag above the SLA makes the answer ``partial`` with the lag stated.
* **Coverage (ACC-M14):** an empty or all-zero scalar answer is re-checked with a row count of
  the base entity in the window: zero rows means "no data loaded", otherwise "no activity".
* **Null share:** a breakdown whose blank member carries more than 20% of the total is flagged.

Checks never raise; each returns a :class:`CheckResult` and the caller decides the status.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from insightflow.evidence.bundle import CheckResult, to_decimal
from insightflow.execute.coordinator import TabularResult
from insightflow.ir.nodes import MetricQuery
from insightflow.semantic.lint import ResolvedModel

RECON_REL_TOL = Decimal("1e-6")  # SQLite sums carry binary float error (ADR-016)

RunQuery = Callable[[MetricQuery], TabularResult]
RunCoverage = Callable[[MetricQuery], int | None]


def _fanout_free(model: ResolvedModel, metric_id: str, dims: tuple[str, ...]) -> bool:
    r = model.metrics.get(metric_id)
    if r is None or not r.atomic or r.base_entity is None:
        return False
    for d in dims:
        dim = model.model.dimension(d)
        if dim is None:
            return False
        entity = dim.column.split(".")[0]
        path = model.graph.path(r.base_entity, entity)
        if path is None or path.fanout:
            return False
    return True


def reconciliation(
    q: MetricQuery, res: TabularResult, model: ResolvedModel, run: RunQuery
) -> list[CheckResult]:
    out: list[CheckResult] = []
    if not q.dimensions and not (q.time and q.time.grain != "none"):
        return out
    reasons = []
    if q.limit is not None:
        reasons.append("top-N cut")
    if any(f.field.kind == "metric" for f in q.filters):
        reasons.append("metric filter")
    if res.truncated:
        reasons.append("truncated result")
    if res.suppressed_cells:
        reasons.append("suppressed cells")
    candidates = []
    for m in q.metrics:
        metric = model.model.metric(m)
        over_time = q.time is not None and q.time.grain != "none"
        if metric is not None and metric.snapshot is not None and over_time:
            # A point-in-time level summed over periods means nothing (MRR in July + August).
            out.append(
                CheckResult("reconciliation", "skip", "point-in-time value across periods", m)
            )
            continue
        if metric is None or not metric.additive or not _fanout_free(model, m, q.dimensions):
            out.append(
                CheckResult(
                    "reconciliation", "skip", "not an additive metric for this breakdown", m
                )
            )
        else:
            candidates.append(m)
    if reasons:
        out += [CheckResult("reconciliation", "skip", ", ".join(reasons), m) for m in candidates]
        return out
    if not candidates:
        return out
    total_q = q.model_copy(
        update={
            "metrics": tuple(candidates),
            "dimensions": (),
            "order": (),
            "limit": None,
            "time": q.time.model_copy(update={"grain": "none"}) if q.time else None,
        }
    )
    try:
        total = run(total_q).records()
    except Exception as exc:  # a failed check is reported, never hidden
        return out + [
            CheckResult(
                "reconciliation", "warn", f"total query failed: {getattr(exc, 'code', exc)}", m
            )
            for m in candidates
        ]
    for m in candidates:
        parts = sum((to_decimal(r.get(m)) or Decimal(0)) for r in res.records())
        whole = to_decimal(total[0].get(m)) if total else None
        whole = whole if whole is not None else Decimal(0)
        tol = max(abs(whole) * RECON_REL_TOL, Decimal("1e-9"))
        ok = abs(parts - whole) <= tol
        out.append(
            CheckResult(
                "reconciliation",
                "pass" if ok else "fail",
                f"sum of parts {parts} vs total {whole}",
                m,
            )
        )
    return out


def sanity(res: TabularResult, model: ResolvedModel) -> list[CheckResult]:
    out = []
    for m in res.metric_columns:
        metric = model.model.metric(m)
        rng = metric.plausible_range if metric else None
        if rng is None:
            continue
        bad = []
        for r in res.records():
            v = to_decimal(r.get(m))
            if v is None:
                continue
            if (rng.min is not None and v < Decimal(str(rng.min))) or (
                rng.max is not None and v > Decimal(str(rng.max))
            ):
                bad.append(v)
        out.append(
            CheckResult(
                "sanity",
                "fail" if bad else "pass",
                f"{len(bad)} value(s) outside plausible range {rng.min}..{rng.max}"
                if bad
                else "all values inside the plausible range",
                m,
            )
        )
    return out


def _duration(iso: str) -> timedelta:
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso)
    if not m:
        raise ValueError(iso)
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return timedelta(days=d, hours=h, minutes=mi, seconds=s)


def freshness(
    q: MetricQuery, model: ResolvedModel, watermarks: Mapping[str, str], now: datetime
) -> list[CheckResult]:
    """``watermarks`` maps physical table -> latest watermark value (as text)."""
    out = []
    for m in q.metrics:
        metric = model.model.metric(m)
        r = model.metrics.get(m)
        if metric is None or metric.freshness_sla is None or r is None or r.time_column is None:
            continue
        ent = model.model.entity(r.time_column.entity)
        raw = watermarks.get(ent.table) if ent else None
        if raw in (None, "None"):
            out.append(CheckResult("freshness", "skip", "no watermark configured", m))
            continue
        try:
            latest = datetime.fromisoformat(str(raw))
        except ValueError:
            out.append(CheckResult("freshness", "warn", f"unreadable watermark {raw!r}", m))
            continue
        tz = ZoneInfo(metric.time.timezone if metric.time else "UTC")
        local_now = now.astimezone(tz).replace(tzinfo=None)
        lag = local_now - latest
        sla = _duration(metric.freshness_sla)
        status = "fail" if lag > sla else "pass"
        hours = round(lag.total_seconds() / 3600, 1)
        out.append(
            CheckResult(
                "freshness", status, f"data is {hours} h old (SLA {metric.freshness_sla})", m
            )
        )
    return out


def coverage(q: MetricQuery, res: TabularResult, run_coverage: RunCoverage) -> list[CheckResult]:
    if (q.dimensions or (q.time and q.time.grain != "none")) and res.rows:
        return []
    vals = [to_decimal(v) for r in res.records() for k, v in r.items() if k in res.metric_columns]
    if res.rows and any(v not in (None, Decimal(0)) for v in vals):
        return []
    n = run_coverage(q)
    if n is None:
        return [CheckResult("coverage", "warn", "coverage could not be checked")]
    if n == 0:
        return [
            CheckResult(
                "coverage", "warn", "no data is loaded for this period (not a confirmed zero)"
            )
        ]
    return [
        CheckResult(
            "coverage",
            "pass",
            f"{n} source rows exist in the period; the zero/empty result is real",
        )
    ]


def null_share(res: TabularResult) -> list[CheckResult]:
    dims = [c.name for c in res.output if c.role == "dimension"]
    if not dims or not res.metric_columns:
        return []
    m = res.metric_columns[0]
    total = sum((to_decimal(r.get(m)) or Decimal(0)) for r in res.records())
    blank = sum(
        (to_decimal(r.get(m)) or Decimal(0))
        for r in res.records()
        if any(r[d] is None for d in dims)
    )
    if total and blank / total > Decimal("0.2"):
        return [
            CheckResult(
                "null_share", "warn", f"{blank / total:.0%} of {m} has a blank {dims[0]}", m
            )
        ]
    return []


def summarize(checks: list[CheckResult]) -> dict[str, Any]:
    return {
        "failed": [c for c in checks if c.status == "fail"],
        "warnings": [c for c in checks if c.status == "warn"],
    }
