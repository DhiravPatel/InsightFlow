"""``insightflow suggest --pack``: map a domain pack's model onto discovered tables (XIII.2 step
5, SM-03).

1. Apply the adopter's mapping (table renames and column renames) to every physical
   reference (``table.column``) in the pack model.
2. Check each entity, join, dimension and metric against the catalog snapshot of the
   source. Anything that references a missing table or column is dropped. So is everything
   that depends on something dropped: metrics built from dropped metrics, joins and
   dimensions over dropped entities, glossary entries naming dropped items.
3. Force every metric to a draft (``certified: false``). Nothing is certified until an
   owner approves it (SM-03).
4. Lint the result against the catalog with the normal loader. The report lists what was
   kept and what was dropped, and why.

Golden tests: an adopter's golden tests are written by the metric owner. For a database
that *is* a pack fixture (pilots, demos, this repository's adoption-path run),
``golden_from_fixture`` attaches the pack's reference expectations computed by the
pure-Python reference. On any other data they fail, so they can never certify a metric
by accident.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

import yaml

from insightflow.catalog.connectors.base import CatalogSnapshot
from insightflow.packs.framework import Pack

_REF = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b")
_WORD = re.compile(r"\b[a-z_][a-z0-9_]*\b")
#: Metric fields that never reference tables, columns or other metrics.
_PROSE = {
    "id", "label", "description", "synonyms", "owner", "unit", "currency", "direction", "type",
    "visibility", "peer_benchmark", "freshness_sla", "persona_default", "golden_tests",
    "calendar", "certified", "version", "additive", "plausible_range",
}  # fmt: skip


@dataclass
class SuggestReport:
    model_text: str
    kept: dict[str, list[str]] = field(default_factory=dict)
    dropped: dict[str, dict[str, str]] = field(default_factory=dict)
    lint_errors: tuple[str, ...] = ()
    lint_warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.lint_errors

    def render(self) -> str:
        lines = []
        for kind in ("entities", "joins", "dimensions", "metrics"):
            k, d = self.kept.get(kind, []), self.dropped.get(kind, {})
            lines.append(f"{kind}: {len(k)} mapped, {len(d)} dropped")
            for item, why in sorted(d.items()):
                lines.append(f"  dropped {item}: {why}")
        for e in self.lint_errors:
            lines.append(f"  LINT ERROR: {e}")
        lines.append(f"lint: {len(self.lint_errors)} errors, {len(self.lint_warnings)} warnings")
        return "\n".join(lines)


def _strings(node: Any, skip: set[str] | frozenset[str] = frozenset()) -> list[str]:
    out: list[str] = []
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for k, v in node.items():
            if k not in skip:
                out.extend(_strings(v))
    elif isinstance(node, list):
        for v in node:
            out.extend(_strings(v))
    return out


def _rewrite(node: Any, columns: dict[str, str], entities: set[str]) -> Any:
    """Rename columns in ``entity.column`` references (the entity id never changes)."""
    if isinstance(node, str):

        def sub(m: re.Match[str]) -> str:
            ref = f"{m.group(1)}.{m.group(2)}"
            if m.group(1) in entities and ref in columns:
                new = columns[ref]
                return f"{m.group(1)}.{new.rsplit('.', 1)[-1]}"
            return ref

        return _REF.sub(sub, node)
    if isinstance(node, dict):
        return {k: _rewrite(v, columns, entities) for k, v in node.items()}
    if isinstance(node, list):
        return [_rewrite(v, columns, entities) for v in node]
    return node


def suggest(
    pack: Pack,
    catalog: CatalogSnapshot,
    mapping: dict[str, Any] | None = None,
    *,
    golden_from_fixture: tuple[int, str] | None = None,
) -> SuggestReport:
    from insightflow.errors import SemanticModelError
    from insightflow.semantic.loader import load_model_text

    mapping = mapping or {}
    tables_map: dict[str, str] = dict(mapping.get("tables") or {})
    columns_map: dict[str, str] = dict(mapping.get("columns") or {})
    doc = yaml.safe_load(pack.model_text)
    if golden_from_fixture is not None:
        seed, size = golden_from_fixture
        doc = yaml.safe_load(pack.model_with_golden_tests(pack.generate(seed=seed, size=size)))
    pack_entities = {e["id"] for e in doc.get("entities", [])}
    doc = _rewrite(doc, columns_map, pack_entities)
    for e in doc.get("entities", []):
        e["table"] = tables_map.get(e["table"], e["table"])
        if e.get("key") and f"{e['id']}.{e['key']}" in columns_map:
            e["key"] = columns_map[f"{e['id']}.{e['key']}"].rsplit(".", 1)[-1]

    have = {t.name: {c.name for c in t.columns} for t in catalog.tables}

    report = SuggestReport(model_text="")
    dropped: dict[str, dict[str, str]] = {
        k: {} for k in ("entities", "joins", "dimensions", "metrics")
    }

    entities = []
    for e in doc.get("entities", []):
        if e["table"] not in have:
            dropped["entities"][e["id"]] = f"table {e['table']} not found"
        elif e.get("key") and e["key"] not in have[e["table"]]:
            dropped["entities"][e["id"]] = f"key column {e['table']}.{e['key']} not found"
        else:
            entities.append(e)
    entity_ids = {e["id"] for e in entities}
    entity_table = {e["id"]: e["table"] for e in entities}

    def table_ok(strings: list[str]) -> str | None:
        """References are ``entity.column``: the entity must be mapped and the column must
        exist in the entity's (possibly renamed) table."""
        for text in strings:
            for m in _REF.finditer(text):
                ent, col = m.group(1), m.group(2)
                if ent not in pack_entities:
                    continue
                if ent not in entity_ids:
                    return f"entity {ent} not mapped ({dropped['entities'][ent]})"
                if col not in have[entity_table[ent]]:
                    return f"column {entity_table[ent]}.{col} not found"
        return None

    joins = []
    for j in doc.get("joins", []):
        why = table_ok([j["left"], j["right"]])
        if why:
            dropped["joins"][j["id"]] = why
        else:
            joins.append(j)

    dims = []
    for d in doc.get("dimensions", []):
        why = table_ok(
            _strings(
                d, {"id", "label", "synonyms", "values_alias", "value_synonyms", "description"}
            )
        )
        if why:
            dropped["dimensions"][d["id"]] = why
        else:
            dims.append(d)
    dim_ids = {d["id"] for d in dims}

    metrics = list(doc.get("metrics", []))
    all_ids = {m["id"] for m in metrics}
    optional_ids = set(pack.meta.get("optional_metrics", ()))

    def refs(strings: list[str]) -> set[str]:
        return {f"{x.group(1)}.{x.group(2)}" for t in strings for x in _REF.finditer(t)}

    # Columns only optional metrics read (TDS, IRN): their absence is expected, and is the
    # only case labelled "optional field absent"; a missing core column keeps its own reason.
    core_refs = {
        r for m in metrics if m["id"] not in optional_ids for r in refs(_strings(m, _PROSE))
    }
    for part in (*doc.get("dimensions", []), *doc.get("joins", [])):
        core_refs |= refs(_strings(part, {"id", "label", "synonyms", "description"}))
    for m in metrics:
        if m.get("entity") and m["entity"] not in entity_ids:
            dropped["metrics"][m["id"]] = f"entity {m['entity']} not mapped"
            continue
        why = table_ok(_strings(m, _PROSE))
        if why:
            missing = {
                r
                for r in refs(_strings(m, _PROSE))
                if r.split(".")[0] in entity_ids
                and r.split(".")[1] not in have[entity_table[r.split(".")[0]]]
            }
            core_missing = sorted(missing & core_refs)
            if core_missing:  # name the column that matters, not the optional one
                ent, col = core_missing[0].split(".", 1)
                why = f"column {entity_table[ent]}.{col} not found"
            optional = m["id"] in optional_ids and bool(missing) and not core_missing
            dropped["metrics"][m["id"]] = f"optional field absent: {why}" if optional else why
    changed = True
    while changed:  # metrics built from dropped metrics go too
        changed = False
        for m in metrics:
            if m["id"] in dropped["metrics"]:
                continue
            words = {w for s in _strings(m, _PROSE) for w in _WORD.findall(s)}
            gone = sorted((words & all_ids & set(dropped["metrics"])) - {m["id"]})
            if gone:
                dropped["metrics"][m["id"]] = f"depends on dropped metric {gone[0]}"
                changed = True
    kept_metrics = []
    for m in metrics:
        if m["id"] in dropped["metrics"]:
            continue
        m = copy.deepcopy(m)
        m["certified"] = False  # SM-03: drafts until an owner approves
        kept_metrics.append(m)
    kept_ids = {m["id"] for m in kept_metrics}

    out = dict(doc)
    out["entities"], out["joins"], out["dimensions"], out["metrics"] = (
        entities,
        joins,
        dims,
        kept_metrics,
    )
    out["glossary"] = [
        g for g in doc.get("glossary", [])
        if (g["maps_to"].get("metric") in kept_ids) or (g["maps_to"].get("dimension") in dim_ids)
    ]  # fmt: skip
    if "golden_tests" in out:
        out["golden_tests"] = [t for t in out["golden_tests"] if t["metric"] in kept_ids]
    header = (
        f"# Draft semantic model suggested from domain pack {pack.id!r} v{pack.version}\n"
        f"# for source {catalog.source_id!r}. Every metric is a DRAFT: review the definitions,\n"
        "# set real owners, add golden tests, then certify (insightflow certify).\n"
    )
    text = header + yaml.safe_dump(out, sort_keys=False, allow_unicode=True)
    report.model_text = text
    report.kept = {
        "entities": sorted(entity_ids),
        "joins": sorted(j["id"] for j in joins),
        "dimensions": sorted(dim_ids),
        "metrics": sorted(kept_ids),
    }
    report.dropped = dropped
    try:
        resolved = load_model_text(text, catalog)
        report.lint_warnings = tuple(str(w) for w in resolved.warnings)
    except SemanticModelError as exc:
        report.lint_errors = tuple(str(i) for i in exc.issues) or (exc.detail,)
    return report
