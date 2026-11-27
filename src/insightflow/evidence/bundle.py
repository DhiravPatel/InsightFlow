"""Evidence bundle (U-05, IX.4, IF-SYS-092): everything an answer may state.

Built from an :class:`ExecutionResult` after verification. Narrative text may only use:

* **cells** - every metric value in every result row (with its unit and the row's keys);
* **derivations** the executor computed deterministically (Compare deltas, % and share pts);
* **counts** - row counts of each result;
* **literals** the user supplied (limits, thresholds, filter values) and window bounds;
* **entities** - dimension members present in the results or filters.

The claim checker (``insightflow.claims``) verifies narrative text against this bundle.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from insightflow.execute.coordinator import CompareResult, ExecutionResult, TabularResult
from insightflow.ir.document import IRDocument
from insightflow.semantic.lint import ResolvedModel


@dataclass(frozen=True, slots=True)
class Cell:
    id: str
    node_id: str
    column: str
    value: Decimal
    unit: str | None
    kind: str  # cell | delta | delta_pct | share_point | count | literal


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str  # reconciliation | sanity | freshness | coverage | null_share
    status: str  # pass | fail | warn | skip
    detail: str
    metric_id: str | None = None


@dataclass(slots=True)
class EvidenceBundle:
    cells: list[Cell] = field(default_factory=list)
    entities: set[str] = field(default_factory=set)
    dates: set[str] = field(default_factory=set)
    windows: dict[str, tuple[str, str]] = field(default_factory=dict)
    checks: list[CheckResult] = field(default_factory=list)
    query_ids: list[str] = field(default_factory=list)

    def numbers(self) -> list[Decimal]:
        return [c.value for c in self.cells]

    def add(self, node: str, column: str, value: Any, unit: str | None, kind: str) -> None:
        d = to_decimal(value)
        if d is not None:
            self.cells.append(
                Cell(f"{node}.{column}.{len(self.cells)}", node, column, d, unit, kind)
            )


def to_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    return None


def _add_dates(bundle: EvidenceBundle, value: Any) -> None:
    if isinstance(value, datetime):
        bundle.dates.add(value.date().isoformat())
        bundle.dates.add(value.strftime("%Y-%m-%d %H:%M"))
    elif isinstance(value, date):
        bundle.dates.add(value.isoformat())


def _tabular(bundle: EvidenceBundle, res: TabularResult) -> None:
    units = {c.name: c.unit for c in res.output}
    roles = {c.name: c.role for c in res.output}
    for rec in res.records():
        for col, v in rec.items():
            role = roles.get(col)
            if role == "metric":
                bundle.add(res.node_id, col, v, units.get(col), "cell")
            elif role == "dimension" and v is not None:
                bundle.entities.add(str(v))
            elif role == "period":
                _add_dates(bundle, v)
    bundle.add(res.node_id, "__rows", len(res.rows), "count", "count")
    recs = res.records()
    for c in res.output:
        if c.role in ("dimension", "period"):
            distinct = len({r[c.name] for r in recs})
            bundle.add(res.node_id, f"__distinct.{c.name}", distinct, "count", "count")
    dims = [c.name for c in res.output if c.role == "dimension"]
    if len(dims) > 1:
        combos = len({tuple(r[d] for d in dims) for r in recs})
        bundle.add(res.node_id, "__distinct.dimensions", combos, "count", "count")
    if res.compiled.window:
        start, end = res.compiled.window
        bundle.windows[res.node_id] = (start, end)
        for v in (start, end):
            bundle.dates.add(v[:10])
            bundle.dates.add(v[:16])
    bundle.query_ids.append(res.compiled.fingerprint)


def build(result: ExecutionResult, doc: IRDocument, model: ResolvedModel) -> EvidenceBundle:
    bundle = EvidenceBundle()
    for nid, node in result.nodes.items():
        if isinstance(node, TabularResult):
            _tabular(bundle, node)
        elif isinstance(node, CompareResult):
            for row in node.rows:
                for k, v in row.keys.items():
                    if isinstance(v, date | datetime):
                        _add_dates(bundle, v)
                    elif v is not None and k != "other_period":
                        bundle.entities.add(str(v))
                for m, e in row.values.items():
                    metric = model.model.metric(m)
                    unit = metric.unit if metric else None
                    for kind in ("base", "other", "delta"):
                        bundle.add(
                            nid,
                            f"{m}.{kind}",
                            e.get(kind),
                            unit,
                            "delta" if kind == "delta" else "cell",
                        )
                    bundle.add(nid, f"{m}.delta_pct", e.get("delta_pct"), "percent", "delta_pct")
                    bundle.add(
                        nid, f"{m}.share_point", e.get("share_point"), "points", "share_point"
                    )
                    for kind in (
                        "delta",
                        "delta_pct",
                    ):  # magnitudes: "-5.7%" may be stated as "5.7% lower"
                        v = to_decimal(e.get(kind))
                        if v is not None and v < 0:
                            bundle.add(nid, f"{m}.{kind}.abs", -v, unit, kind)
    for nid, ir_node in doc.nodes.items():
        limit = getattr(ir_node, "limit", None)
        if limit:
            bundle.add(nid, "__limit", limit, "count", "literal")
        rng = getattr(getattr(ir_node, "time", None), "range", None)
        for attr in ("count", "offset"):  # "12 months ending with the 2 months ago" in labels
            n = getattr(rng, attr, None)
            if isinstance(n, int) and n:
                bundle.add(nid, f"__window_{attr}", abs(n), "count", "literal")
        for f in getattr(ir_node, "filters", ()):
            for lit in f.values:
                if f.field.kind == "dimension":
                    bundle.entities.add(str(lit.value))
                    d = model.model.dimension(f.field.id)
                    if d and str(lit.value) in d.values_alias:
                        bundle.entities.add(d.values_alias[str(lit.value)])
                else:
                    bundle.add(nid, "__threshold", lit.value, None, "literal")
    return bundle
