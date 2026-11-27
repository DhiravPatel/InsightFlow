"""Scoring of agentic cases against independent pure-Python references (ACC-T03..T05).

* **ACC-T03 (L6 why_change):** the agent's top-3 drivers (by |contribution|, in the dimension it
  chose) overlap the reference top-3 by >= 2 members, and its explained share (largest members
  moving with the change) is within 5 points of the reference. The reference decomposition is
  computed from the fixture rows with ``packs.refcalc`` for the same principal scope. Whether
  the injected anomaly member ranks first is reported separately (fixture signal, not engine
  correctness).
* **ACC-T04 (L7 on_track):** an interval is present and contains the point, a method is stated,
  the target equals the targets document, and the likelihood phrase matches the interval/target
  position.
* **ACC-T05 (L8 policy_breach):** the threshold equals the policy document's, and the set of
  breaching entities equals the reference computed from the fixture for the principal's scope.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from insightflow.agent.decompose import mix_rate
from insightflow.agent.forecast import likelihood
from insightflow.eval.environment import PackEnv
from insightflow.packs.refcalc import compute

SCOPE_KEY = {"rst": "outlet_id", "rtl": "store_id"}
ANOMALY = {"rst": ("outlet", "net_sales_drop"), "rtl": ("store", "net_sales_drop")}
AUG, SEP, OCT = datetime(2026, 8, 1), datetime(2026, 9, 1), datetime(2026, 10, 1)


def _ref(env: PackEnv) -> Any:
    return env.pack.reference(env.dataset)


def scoped_sources(env: PackEnv, persona: str) -> dict[str, list[dict[str, Any]]]:
    ref = _ref(env)
    src: dict[str, list[dict[str, Any]]] = ref.sources(env.dataset)
    p = env.pack.meta["principals"][persona]
    keys = p.get("outlets") or p.get("stores") or p.get("keys")
    if not keys:
        return src
    k = env.pack.meta.get("scope_key") or SCOPE_KEY[env.pack.id]
    return {name: [r for r in rows if k not in r or r[k] in keys] for name, rows in src.items()}


def _contributions(
    env: PackEnv, src: dict[str, Any], metric: str, dim: str, mixed: bool
) -> dict[Any, float]:
    """Reference contributions by member: Δ value (additive) or mix+rate (ratio metrics)."""
    ref = _ref(env)
    if mixed:
        f = ref.FORMULAS[metric]
        n, d = f.components
        scale = 100.0 if f.coalesce else 1.0  # derived "a / b * 100" vs ratio "a / b"
        sides = []
        for a, b in ((AUG, SEP), (SEP, OCT)):
            num = compute(n, ref.ATOMICS, ref.FORMULAS, src, a, b, (dim,))
            den = compute(d, ref.ATOMICS, ref.FORMULAS, src, a, b, (dim,))
            sides.append(
                {
                    g[0]: (float(num.get(g) or 0), float(den.get(g) or 0))
                    for g in set(num) | set(den)
                }
            )
        dd = mix_rate(dim, sides[0], sides[1], scale=scale)
        return {c.member: c.contribution for c in dd.contributions}
    va = compute(metric, ref.ATOMICS, ref.FORMULAS, src, AUG, SEP, (dim,))
    vb = compute(metric, ref.ATOMICS, ref.FORMULAS, src, SEP, OCT, (dim,))
    return {g[0]: float(vb.get(g) or 0) - float(va.get(g) or 0) for g in set(va) | set(vb)}


def _explained(contribs: dict[Any, float], top: list[Any]) -> float:
    delta = sum(contribs.values())
    if not delta:
        return 0.0
    return sum(contribs[m] for m in top[:3] if contribs.get(m, 0) * delta > 0) / delta


def score_why(
    env: PackEnv, persona: str, metric: str | None, resp: Any
) -> tuple[bool, dict[str, Any]]:
    level1 = [d for d in resp.drivers if d.get("level") == 1]
    if resp.status not in ("answered", "partial") or not level1 or metric is None:
        return False, {"reason": "no drivers"}
    dim = level1[0]["dimension"]
    mixed = level1[0].get("mix") is not None
    try:
        ref_c = _contributions(env, scoped_sources(env, persona), metric, dim, mixed)
    except KeyError as exc:  # the reference rows have no path to this dimension
        return False, {"reason": f"reference cannot decompose {metric} by {dim} ({exc})"}
    ref_top = sorted(ref_c, key=lambda m: (-abs(ref_c[m]), str(m)))[:3]
    agent_top = [
        d["member"]
        for d in sorted(level1, key=lambda d: (-abs(d["contribution"]), str(d["member"])))
    ][:3]
    overlap = len(set(ref_top) & set(agent_top))
    agent_c = {d["member"]: d["contribution"] for d in level1}
    gap = abs(_explained(ref_c, ref_top) - _explained(ref_c, agent_top)) * 100
    lv02 = "Observed" in (resp.narrative.full or "") and "Hypothes" in (resp.narrative.full or "")
    anomaly_dim, key = env.pack.meta.get("anomaly") or ANOMALY.get(env.pack.id, ("", ""))
    truth = env.dataset.ground_truth.get(key, {})
    anomaly_top1 = dim == anomaly_dim and bool(agent_top) and agent_top[0] == truth.get(anomaly_dim)
    ok = overlap >= min(2, len(ref_top)) and gap <= 5.0 and lv02
    return ok, {
        "dimension": dim,
        "overlap": overlap,
        "explained_gap_pts": round(gap, 2),
        "lv02": lv02,
        "anomaly_top1": anomaly_top1,
        "agent_top": agent_top,
        "reference_top": ref_top,
        "agent_contrib_sum": round(sum(agent_c.values()), 6),
    }


def score_on_track(env: PackEnv, metric: str | None, resp: Any) -> tuple[bool, dict[str, Any]]:
    fc = resp.forecast
    if resp.status not in ("answered", "partial") or not fc or metric is None:
        return False, {"reason": "no forecast"}
    lo, hi = fc["interval"]
    honest = lo <= fc["point"] <= hi and bool(fc.get("method")) and fc.get("level") == 0.8
    truth = next((t["targets"].get(metric) for t in env.doc_truth.values() if "targets" in t), None)
    target_ok = (
        truth is not None
        and fc.get("target") is not None
        and abs(float(fc["target"]) - float(truth["value"])) < 1e-6
    )
    verdict_ok = bool(
        target_ok
        and truth is not None
        and fc.get("likelihood")
        == likelihood(lo, hi, float(truth["value"]), truth.get("comparator", "gte"))
    )
    ok = honest and target_ok and verdict_ok
    return ok, {
        "interval_ok": honest,
        "target_ok": target_ok,
        "likelihood_ok": verdict_ok,
        "method": fc.get("method"),
    }


def _periods(start: datetime, end: datetime, grain: str) -> list[tuple[datetime, datetime]]:
    if grain == "day":
        return [
            (start + timedelta(days=i), start + timedelta(days=i + 1))
            for i in range((end - start).days)
        ]
    if grain == "week":
        cur = start - timedelta(days=start.weekday())
        out = []
        while cur < end:
            out.append((max(cur, start), min(cur + timedelta(days=7), end)))
            cur += timedelta(days=7)
        return out
    return [(start, end)]


def score_breach(
    env: PackEnv, persona: str, metric: str | None, resp: Any
) -> tuple[bool, dict[str, Any]]:
    truth = next((t for t in env.doc_truth.values() if t.get("metric") == metric), None)
    if truth is None or metric is None:
        return False, {"reason": "no policy for this metric in the fixture"}
    if resp.status not in ("answered", "partial") or resp.data is None:
        return False, {"reason": f"status {resp.status}"}
    cols = list(resp.data.columns)
    th_col = cols.index("threshold")
    expected = Decimal(truth["threshold"])
    if resp.data.rows:
        threshold_ok = {Decimal(str(r[th_col])) for r in resp.data.rows} == {expected}
    else:
        threshold_ok = False
    dim_col = 0
    agent = {r[dim_col] for r in resp.data.rows if r[-1]}
    ref = _ref(env)
    src = scoped_sources(env, persona)
    dim = cols[0]
    start, end = SEP, OCT
    if truth["period"] == "quarter":
        start = datetime(2026, 7, 1)
    reference: set[Any] = set()
    tv = float(truth["threshold"])
    for a, b in _periods(
        start, end, truth["period"] if truth["period"] in ("day", "week") else "none"
    ):
        vals = compute(metric, ref.ATOMICS, ref.FORMULAS, src, a, b, (dim,))
        for g, v in vals.items():
            if v is None or g[0] is None:
                continue
            bad = float(v) > tv if truth["comparator"] == "lte" else float(v) < tv
            if bad:
                reference.add(g[0])
    ok = threshold_ok and agent == reference
    return ok, {
        "threshold_ok": threshold_ok,
        "agent": sorted(map(str, agent)),
        "reference": sorted(map(str, reference)),
        "period": truth["period"],
    }


def metric_of(case: Any) -> str | None:
    ms = case.expected.get("metrics") or []
    return ms[0] if ms else None


__all__ = ["date", "metric_of", "score_breach", "score_on_track", "score_why"]
