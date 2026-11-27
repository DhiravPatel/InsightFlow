"""Retail pack documents (XVI.RTL "Policy and target document templates", FX-03)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from insightflow.packs.docs import FixtureDoc
from insightflow.packs.framework import Dataset
from insightflow.packs.refcalc import compute
from insightflow.packs.rst.documents import _between, _r, _weeks
from insightflow.packs.rtl.reference import ATOMICS, FORMULAS, sources

JUL, SEP, OCT = datetime(2026, 7, 1), datetime(2026, 9, 1), datetime(2026, 10, 1)


def build(ds: Dataset) -> list[FixtureDoc]:
    src = sources(ds)

    def by(metric: str, dim: str, a: datetime = SEP, b: datetime = OCT) -> dict[Any, Any]:
        return {g[0]: v for g, v in compute(metric, ATOMICS, FORMULAS, src, a, b, (dim,)).items()}

    def scalar(metric: str, a: datetime, b: datetime) -> Any:
        return compute(metric, ATOMICS, FORMULAS, src, a, b, ())[()]

    docs: list[FixtureDoc] = []
    rr = by("return_rate", "store")
    t_rr = _between(list(rr.values()), 2)
    docs.append(
        FixtureDoc(
            "returns-policy",
            {
                "id": "returns_policy",
                "title": "Returns policy",
                "collection": "policy",
                "effective_from": "2026-04-01",
            },
            f"""# Returns policy

## §4 Return rate audit

The return rate of a store must not exceed {t_rr}% of gross sales in any month; a store above it is audited within 10 days.

## §5 Refund method

Refunds go back to the original tender.
""",
            truth={
                "metric": "return_rate",
                "threshold": str(t_rr),
                "unit": "percent",
                "comparator": "lte",
                "period": "month",
                "scope": "store",
                "section": "§4 Return rate audit",
                "breaching": sorted(k for k, v in rr.items() if v is not None and v > t_rr),
            },
        )
    )

    weekly: dict[tuple[Any, str], float] = {}
    for a, b in _weeks(SEP, OCT):
        for k, v in by("markdown_amount", "department", a, b).items():
            if k is not None and v is not None:
                weekly[(k, a.date().isoformat())] = float(v)
    t_md = _r(float(_between(list(weekly.values()), 3)), "1")
    docs.append(
        FixtureDoc(
            "pricing-policy",
            {
                "id": "pricing_policy",
                "title": "Pricing policy",
                "collection": "policy",
                "effective_from": "2026-04-01",
            },
            f"""# Pricing policy

## §2.3 Markdown cap

Markdown value per department must not exceed ₹{t_md:,} in any week. Category heads approve exceptions.
""",
            truth={
                "metric": "markdown_amount",
                "threshold": str(t_md),
                "unit": "currency",
                "comparator": "lte",
                "period": "week",
                "scope": "department",
                "section": "§2.3 Markdown cap",
                "breaching": sorted({k for (k, _w), v in weekly.items() if v > t_md}),
            },
        )
    )

    shrink = by("shrinkage_value", "store", JUL, OCT)
    t_sh = _r(float(_between(list(shrink.values()), 2)), "1")
    docs.append(
        FixtureDoc(
            "loss-prevention-policy",
            {
                "id": "lp_policy",
                "title": "Loss-prevention policy",
                "collection": "policy",
                "effective_from": "2026-04-01",
            },
            f"""# Loss-prevention policy

## §1 Shrinkage tolerance

Shrinkage per store must not exceed ₹{t_sh:,} per quarter. Stock is counted at every month end.
""",
            truth={
                "metric": "shrinkage_value",
                "threshold": str(t_sh),
                "unit": "currency",
                "comparator": "lte",
                "period": "quarter",
                "scope": "store",
                "section": "§1 Shrinkage tolerance",
                "breaching": sorted(k for k, v in shrink.items() if v is not None and v > t_sh),
            },
        )
    )

    gm = by("gross_margin_pct", "brand")
    vals = sorted(v for v in gm.values() if v is not None)
    t_gm = _r((vals[1] + vals[2]) / 2) if len(vals) > 2 else _r(vals[0] * 0.9)
    docs.append(
        FixtureDoc(
            "category-policy",
            {
                "id": "category_policy",
                "title": "Category policy",
                "collection": "policy",
                "effective_from": "2026-04-01",
            },
            f"""# Category policy

## §6 Margin floor

Gross margin of every brand must be at least {t_gm}% of net sales each month. Brands below the floor are reviewed with the supplier.
""",
            truth={
                "metric": "gross_margin_pct",
                "threshold": str(t_gm),
                "unit": "percent",
                "comparator": "gte",
                "period": "month",
                "scope": "brand",
                "section": "§6 Margin floor",
                "breaching": sorted(k for k, v in gm.items() if v is not None and v < t_gm),
            },
        )
    )

    ns_sep = scalar("net_sales", SEP, OCT)
    t_ns = (Decimal(str(ns_sep)) * Decimal("1.08")).quantize(Decimal("1000"))
    gm_fy = scalar("gross_margin", datetime(2026, 4, 1), ds.now)
    t_gmv = (Decimal(str(gm_fy)) * Decimal("2.1")).quantize(Decimal("1000"))
    sh_sep = scalar("shrinkage_value", SEP, OCT)
    t_shv = (Decimal(str(sh_sep or 0)) * Decimal("0.9")).quantize(Decimal("10"))
    docs.append(
        FixtureDoc(
            "targets-fy2026-27",
            {
                "id": "targets_fy27",
                "title": "Targets FY 2026-27",
                "collection": "targets",
                "effective_from": "2026-04-01",
            },
            f"""# Targets FY 2026-27

Owner: finance. Targets are for the whole company.

## Monthly targets

Net sales target for October 2026: ₹{t_ns:,}.
Shrinkage value target for October 2026: at most ₹{t_shv:,}.

## Quarterly targets

Like-for-like sales growth target for the quarter October–December 2026: 6%.

## Annual targets

Gross margin target for FY 2026-27: ₹{t_gmv:,}.
""",
            pdf=True,
            truth={
                "targets": {
                    "net_sales": {"period": "month", "value": str(t_ns), "unit": "currency"},
                    "shrinkage_value": {
                        "period": "month",
                        "value": str(t_shv),
                        "unit": "currency",
                        "comparator": "lte",
                    },
                    "gross_margin": {
                        "period": "fiscal_year",
                        "value": str(t_gmv),
                        "unit": "currency",
                    },
                    "like_for_like_growth": {"period": "quarter", "value": "6", "unit": "percent"},
                }
            },
        )
    )
    return docs
