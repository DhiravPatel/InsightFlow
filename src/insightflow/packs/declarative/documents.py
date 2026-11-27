"""Fixture documents for declarative packs (FX-03), from ``pack.yaml`` ``documents``.

Every policy template of the pack's XVI section becomes one document whose threshold is
derived from the fixture: it sits between the k-th and (k+1)-th worst entity value over the
evaluation window, so the L8 "which X breached" questions have a non-trivial answer. The
first policy also gets a superseded 2025 version (IF-SYS-107-V02). One targets document
(Markdown and PDF) states monthly, quarterly and annual targets derived from recent actuals.
Ground truth (threshold, unit, comparator, period, scope, section) is recorded for the eval.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from insightflow.packs.declarative.reference import by, reference_for, scalar
from insightflow.packs.docs import FixtureDoc
from insightflow.packs.framework import Dataset, Pack

SEP, OCT = datetime(2026, 9, 1), datetime(2026, 10, 1)
JUL = datetime(2026, 7, 1)


def _q(unit: str) -> str:
    return "1" if unit in ("currency", "count", "quantity") else "0.1"


def _fmt(v: Decimal, unit: str) -> str:
    if unit == "percent":
        return f"{v}%"
    if unit == "currency":
        return f"₹{int(v):,}"
    return f"{v}"


def _buckets(period: str) -> list[tuple[datetime, datetime]]:
    if period == "day":
        return [(SEP + timedelta(days=i), SEP + timedelta(days=i + 1)) for i in range(30)]
    if period == "week":
        cur, out = SEP - timedelta(days=SEP.weekday()), []
        while cur < OCT:
            out.append((max(cur, SEP), min(cur + timedelta(days=7), OCT)))
            cur += timedelta(days=7)
        return out
    if period == "quarter":
        return [(JUL, OCT)]
    return [(SEP, OCT)]


def _threshold(values: list[float], k: int, comparator: str, unit: str) -> Decimal:
    worst = sorted(values, reverse=comparator == "lte")
    if not worst:
        return Decimal(1)
    if len(worst) <= k:
        t = worst[-1] * (1.1 if comparator == "lte" else 0.9)
    else:
        t = (worst[k - 1] + worst[k]) / 2
    return Decimal(str(t)).quantize(Decimal(_q(unit)), rounding=ROUND_HALF_UP)


def build(pack: Pack, ds: Dataset) -> list[FixtureDoc]:
    spec = pack.meta.get("documents") or {}
    ref = reference_for(pack, ds)
    docs: list[FixtureDoc] = []
    for i, p in enumerate(spec.get("policies", [])):
        metric, dim, cmp_ = p["metric"], p["dimension"], p.get("comparator", "lte")
        unit = ref.model.model.metric(metric).unit  # type: ignore[union-attr]
        per_entity: dict[Any, float] = {}
        for a, b in _buckets(p.get("period", "month")):
            for k, v in by(pack, ds, metric, dim, a, b).items():
                if v is None or k is None:
                    continue
                cur = per_entity.get(k)
                per_entity[k] = (
                    v if cur is None else (max(cur, v) if cmp_ == "lte" else min(cur, v))
                )
        t = _threshold(list(per_entity.values()), int(p.get("breach", 2)), cmp_, unit)
        body = f"# {p['title']}\n\n{p.get('intro', '')}\n\n## {p['heading']}\n\n{p['rule']}\n"
        for extra in p.get("sections", []):
            body += f"\n## {extra['heading']}\n\n{extra['text']}\n"
        meta = {"id": p["id"], "title": p["title"], "collection": p.get("collection", "policy")}
        truth = {
            "metric": metric,
            "threshold": str(t),
            "unit": unit,
            "comparator": cmp_,
            "period": p.get("period", "month"),
            "scope": dim,
            "section": p["heading"],
        }
        if i == 0 and spec.get("superseded_first", True):
            old = (t * Decimal("1.5") if cmp_ == "lte" else t * Decimal("0.6")).quantize(
                Decimal(_q(unit)), rounding=ROUND_HALF_UP
            )
            if old == t:
                old = t + Decimal(_q(unit))
            docs.append(
                FixtureDoc(
                    f"{p['id']}-2025",
                    {**meta, "effective_from": "2025-04-01"},
                    body.format(threshold=_fmt(old, unit)),
                    truth={"superseded": True, "threshold": str(old)},
                )
            )
            meta = {**meta, "effective_from": "2026-04-01"}
        else:
            meta = {**meta, "effective_from": "2026-01-01"}
        docs.append(
            FixtureDoc(
                f"{p['id']}-current", meta, body.format(threshold=_fmt(t, unit)), truth=truth
            )
        )
    targets = spec.get("targets") or []
    if targets:
        lines: dict[str, list[str]] = {
            "Monthly targets": [],
            "Quarterly targets": [],
            "Annual targets": [],
        }
        truth_t: dict[str, Any] = {}
        for tg in targets:
            metric = tg["metric"]
            m = ref.model.model.metric(metric)
            assert m is not None, metric
            period, factor = tg.get("period", "month"), Decimal(str(tg.get("factor", 1.08)))
            base_a, base_b = {"month": (SEP, OCT), "quarter": (JUL, OCT)}.get(
                period, (datetime(2026, 4, 1), ds.now)
            )
            v = scalar(pack, ds, metric, base_a, base_b)
            if v is None:
                continue
            additive = (m.additive or (m.unit == "currency" and m.type == "sum")) and not (
                m.snapshot  # a point-in-time level is not annualised
            )
            if period == "fiscal_year" and additive:
                elapsed = max(1, (ds.now - datetime(2026, 4, 1)).days)
                v = v * 365 / elapsed
            val = (Decimal(str(v)) * factor).quantize(Decimal(_q(m.unit)), rounding=ROUND_HALF_UP)
            rel = "at most " if tg.get("comparator") == "lte" else ""
            when = {
                "month": "for October 2026",
                "quarter": "for the quarter October–December 2026",
                "fiscal_year": "for FY 2026-27",
            }[period]
            section = {"month": "Monthly targets", "quarter": "Quarterly targets"}.get(
                period, "Annual targets"
            )
            lines[section].append(f"{m.label} target {when}: {rel}{_fmt(val, m.unit)}.")
            truth_t[metric] = {
                "period": period,
                "value": str(val),
                "unit": m.unit,
                **({"comparator": "lte"} if tg.get("comparator") == "lte" else {}),
            }
        body = "# Targets FY 2026-27\n\nOwner: finance. Targets are for the whole company.\n"
        for section, ls in lines.items():
            if ls:
                body += f"\n## {section}\n\n" + "\n".join(ls) + "\n"
        docs.append(
            FixtureDoc(
                "targets-fy2026-27",
                {
                    "id": "targets_fy27",
                    "title": "Targets FY 2026-27",
                    "collection": "targets",
                    "effective_from": "2026-04-01",
                },
                body,
                pdf=True,
                truth={"targets": truth_t},
            )
        )
    return docs


def doc_questions(pack: Pack) -> list[dict[str, Any]]:
    """Template-generated document questions (ACC-T10 for declarative packs; ADR-045):
    one per policy clause and one per target period."""
    spec = pack.meta.get("documents") or {}
    out = []
    for p in spec.get("policies", []):
        out.append(
            {
                "q": f"What does the {p['title']} say about {p['ask']}?",
                "persona": p.get("persona", "manager"),
                "expect": [[p["id"], p["heading"]]],
            }
        )
    if spec.get("targets"):
        out.append(
            {
                "q": "According to the targets document, what are the monthly targets for October 2026?",
                "persona": "founder",
                "expect": [
                    ["targets_fy27", "Monthly targets"],
                    ["targets_fy27_pdf", "Targets FY 2026-27 (PDF)"],
                ],
            }
        )
    return out
