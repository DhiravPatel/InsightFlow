"""Schema-change impact (ACC-M20).

After a discovery that produced a new catalog snapshot, the two latest snapshots are diffed
(tables and columns removed, column types changed). Affected items are quarantined until
they are re-validated:

* **metrics** whose definition reads an affected column, directly or through the metrics
  they are built from. They stay out of the approved set (answers are uncertified) until
  their golden tests pass and an owner certifies them again;
* **verified queries** using an affected metric. They are not served until re-approved;
* **corpus cases** naming an affected metric. They are excluded from replays until
  re-validated.
"""

from __future__ import annotations

import re
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.audit.log import AuditEvent
from insightflow.catalog.connectors.base import CatalogSnapshot
from insightflow.context.user_context import UserContext

_REF = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b")
_WORD = re.compile(r"\b[a-z_][a-z0-9_]*\b")


def diff(old: CatalogSnapshot, new: CatalogSnapshot) -> dict[str, Any]:
    o = {t.name: {c.name: c.data_type for c in t.columns} for t in old.tables}
    n = {t.name: {c.name: c.data_type for c in t.columns} for t in new.tables}
    removed_tables = sorted(set(o) - set(n))
    removed_cols, changed_cols = [], []
    for t in sorted(set(o) & set(n)):
        for c, typ in o[t].items():
            if c not in n[t]:
                removed_cols.append(f"{t}.{c}")
            elif n[t][c] != typ:
                changed_cols.append(f"{t}.{c}")
    added_tables = sorted(set(n) - set(o))
    return {
        "removed_tables": removed_tables,
        "removed_columns": removed_cols,
        "changed_columns": changed_cols,
        "added_tables": added_tables,
    }


def _strings(node: Any) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [
            s
            for k, v in node.items()
            if k not in ("label", "description", "synonyms", "id")
            for s in _strings(v)
        ]
    if isinstance(node, list):
        return [s for v in node for s in _strings(v)]
    return []


def schema_impact(engine: InsightFlow, ctx: UserContext, source_id: str) -> dict[str, Any]:
    store = engine.store()
    snaps = store.snapshots(ctx.tenant_id, source_id, 2)
    if len(snaps) < 2:
        return {"changed": False, "metrics": [], "verified_queries": [], "cases": []}
    (new_v, new), (old_v, old) = snaps[0], snaps[1]
    d = diff(old, new)
    broken_tables = set(d["removed_tables"])
    broken_cols = set(d["removed_columns"]) | set(d["changed_columns"])
    model = engine.semantic_model(ctx).model
    table_of = {e.id: e.table for e in model.entities}
    affected: dict[str, str] = {}
    for m in model.metrics:
        for s in _strings(m.model_dump(mode="json")):
            for ref in _REF.finditer(s):
                ent, col = ref.group(1), ref.group(2)
                table = table_of.get(ent)
                if table is None:
                    continue
                if table in broken_tables:
                    affected[m.id] = f"table {table} was removed"
                elif f"{table}.{col}" in broken_cols:
                    affected[m.id] = f"column {table}.{col} was removed or changed type"
    ids = {m.id for m in model.metrics}
    changed = True
    while changed:  # metrics built from affected metrics are affected too
        changed = False
        for m in model.metrics:
            if m.id in affected:
                continue
            words = {w for s in _strings(m.model_dump(mode="json")) for w in _WORD.findall(s)}
            hit = sorted((words & ids & set(affected)) - {m.id})
            if hit:
                affected[m.id] = f"built on affected metric {hit[0]}"
                changed = True
    vqs = []
    for e in engine.active_verified_queries(ctx):
        hit = sorted(set(e.metric_versions) & set(affected))
        if hit:
            vqs.append(e.id)
    cases = [
        c["case_id"]
        for c in store.cases(ctx.tenant_id, "active")
        if set(c["expect"].get("metric_ids") or ()) & set(affected)
    ]
    for mid, why in affected.items():
        store.quarantine(
            ctx.tenant_id, "metric", mid, f"schema change (catalog v{old_v} -> v{new_v}): {why}"
        )
    for vid in vqs:
        store.quarantine(
            ctx.tenant_id, "verified_query", vid, "uses a metric affected by a schema change"
        )
    engine.quarantine_verified_queries(ctx, vqs)
    for cid in cases:
        store.quarantine(ctx.tenant_id, "case", cid, "names a metric affected by a schema change")
        case = next(c for c in store.cases(ctx.tenant_id) if c["case_id"] == cid)
        store.put_case(ctx.tenant_id, {**case, "status": "quarantined"})
    report = {
        "changed": True,
        "from_version": old_v,
        "to_version": new_v,
        "diff": d,
        "metrics": sorted(affected),
        "reasons": affected,
        "verified_queries": sorted(vqs),
        "cases": sorted(cases),
    }
    if affected or vqs or cases:
        engine.audit_log().append(
            AuditEvent(
                ctx.tenant_id,
                ctx.user_id,
                "schema.impact",
                "quarantined",
                None,
                {k: report[k] for k in ("metrics", "verified_queries", "cases")},
            )
        )
    return report
