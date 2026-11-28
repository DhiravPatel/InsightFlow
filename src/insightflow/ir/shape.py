"""IR shape signatures for feedback triage (IF-SYS-118-V02).

Two questions with the same *shape* exercise the same part of the system: same node types,
same number of dimensions and filters, same grain, ranking or not. The signature ignores the
concrete metric, member values and dates, so feedback clusters by shape, metric and error type.
"""

from __future__ import annotations

from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import MetricQuery, TableQuery


def node_shape(n: object) -> str:
    if isinstance(n, MetricQuery):
        bits = [f"m{len(n.metrics)}", f"d{len(n.dimensions)}", f"f{len(n.filters)}"]
        if n.time is not None and n.time.grain != "none":
            bits.append(f"g:{n.time.grain}")
        if n.order and n.limit:
            bits.append("top")
        if n.scope == "company":
            bits.append("company")
        return "MetricQuery(" + ",".join(bits) + ")"
    if isinstance(n, TableQuery):
        return f"TableQuery(t{len(n.tables)},a{len(n.aggregations)})"
    return getattr(n, "node", type(n).__name__)


def shape(doc: IRDocument | None) -> str:
    """Root node shape plus the sorted shapes of the other nodes, e.g.
    ``Compare[MetricQuery(m1,d0,f0)+MetricQuery(m1,d0,f0)]``."""
    if doc is None:
        return "none"
    root = doc.nodes[doc.root]
    others = sorted(node_shape(n) for nid, n in doc.nodes.items() if nid != doc.root)
    head = node_shape(root)
    return f"{head}[{'+'.join(others)}]" if others else head


def metric_ids(doc: IRDocument | None) -> list[str]:
    if doc is None:
        return []
    out: list[str] = []
    for n in doc.nodes.values():
        for m in getattr(n, "metrics", ()) or ():
            if m not in out:
                out.append(m)
        m = getattr(n, "metric", None)
        if isinstance(m, str) and m not in out:
            out.append(m)
    return sorted(out)
