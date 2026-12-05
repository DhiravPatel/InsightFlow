"""Slot-level and result-level scoring of one case phrasing (EV-03, XI.4 ACC-T*)."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from insightflow.ir.document import IRDocument

REL_TOL = 1e-9  # ACC-T02: numeric tolerance 1e-9 relative
SLOTS = ("node", "metrics", "dimensions", "filters", "time", "grain", "limit", "order")


def _range(rng: Any) -> tuple[Any, ...] | None:
    if rng is None:
        return None
    if rng.kind == "relative":
        return ("rel", rng.unit, rng.offset, rng.count, rng.to_date)
    return ("abs", str(rng.start), str(rng.end))


def _mq_slots(n: Any) -> dict[str, Any]:
    order = [(o.field.kind, o.field.id, o.dir) for o in n.order]
    return {
        "metrics": tuple(sorted(n.metrics)),
        "dimensions": tuple(sorted(n.dimensions)),
        "filters": tuple(
            sorted(
                (f.field.id, f.op, tuple(str(v.value).lower() for v in f.values)) for f in n.filters
            )
        ),
        "time": _range(n.time.range) if n.time else None,
        "grain": n.time.grain if n.time else "none",
        "limit": n.limit,
        "order": order[0] if order else None,
    }


def slots(doc: IRDocument | None) -> dict[str, Any]:
    if doc is None:
        return {"node": None}
    root = doc.nodes[doc.root]
    if root.node == "MetricQuery":
        return {"node": "MetricQuery", **_mq_slots(root)}
    if root.node == "Compare":
        b, o = _mq_slots(doc.nodes[root.base]), _mq_slots(doc.nodes[root.other])
        return {"node": "Compare", **{k: (b[k], o[k]) for k in b}}
    return {"node": root.node}


def compare_slots(expected: dict[str, Any], actual: dict[str, Any]) -> dict[str, bool]:
    """Per-slot equality. ``order`` is scored only when the case states one (its primary key)."""
    out = {"node": expected.get("node") == actual.get("node")}
    if not out["node"] or expected.get("node") not in ("MetricQuery", "Compare"):
        return out
    for s in SLOTS[1:]:
        e, a = expected.get(s), actual.get(s)
        if s == "order":
            if expected["node"] == "Compare":
                continue
            if e is None:
                continue
        out[s] = e == a
    return out


def _norm(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, int | float | Decimal):
        f = float(v)
        return None if math.isnan(f) else f
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def _close(a: Any, b: Any) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= max(REL_TOL * max(abs(a), abs(b)), 1e-9)
    return bool(a == b)


def rows_equal(actual: list[list[Any]], expected: list[list[Any]], ordered: bool) -> bool:
    a = [[_norm(x) for x in r] for r in actual]
    e = [[_norm(x) for x in r] for r in expected]
    if len(a) != len(e):
        return False
    if not ordered:

        def key(r: list[Any]) -> str:
            return repr([(x is None, round(x, 6) if isinstance(x, float) else x) for x in r])

        a, e = sorted(a, key=key), sorted(e, key=key)
    return all(
        len(x) == len(y) and all(_close(p, q) for p, q in zip(x, y, strict=True))
        for x, y in zip(a, e, strict=True)
    )


#: Compare columns that depend on the comparison mode convention (relative % change vs
#: percentage points, CHF-03); results are scored on base, other and delta.
_MODE_COLUMNS = ("__delta_pct", "__share_point")


def response_rows(resp: Any) -> list[list[Any]] | None:
    if resp is None or resp.status not in ("answered", "partial"):
        return None
    if resp.data is not None:
        keep = [i for i, c in enumerate(resp.data.columns) if not str(c).endswith(_MODE_COLUMNS)]
        return [[r[i] for i in keep] for r in resp.data.rows]
    if resp.kpis:
        return [[k.value for k in resp.kpis]]
    return []


@dataclass
class Score:
    case_id: str
    domain: str
    level: str
    persona: str
    language: str
    expected_route: str
    question: str
    status: str
    route: str
    route_ok: bool
    status_ok: bool
    slot_ok: bool | None
    slots: dict[str, bool]
    result_ok: bool | None
    chart: str
    chart_ok: bool
    correct: bool
    confidence: float | None
    band: str | None
    calibrated: bool
    queries: int
    paid_calls: int
    wall_ms: float
    claims: int
    claims_verified: int
    scope_violation: bool
    certified: bool
    notes: list[str] = field(default_factory=list)
    template: str | None = None
    agentic: dict[str, Any] | None = None
    origin: str = "spec"  # the phrasing's source: Part XVII ("spec") or paraphrases.yaml
    fixture: str = ""  # "SEED:SIZE" of the fixture database the case ran on

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def chart_of(resp: Any) -> str:
    vis = getattr(resp, "visualizations", ()) or ()
    return str(vis[0].get("shape")) if vis else "none"


def chart_ok(expected: tuple[str, ...], actual: str) -> bool:
    if not expected:
        return actual == "none"
    return actual in expected
