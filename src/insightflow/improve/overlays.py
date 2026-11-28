"""Model overlays from active fixes (IF-SYS-118-V03, ADR-051).

The adopter's semantic model YAML is never edited. Active fixes of kinds ``synonym``,
``clarification_rule`` and ``metric_version`` are applied on top of it whenever the model is
loaded, so a fix can be audited, replayed and rejected without touching the owner's files.
A ``metric_version`` overlay bumps the metric's version: the new definition is uncertified
until its golden tests pass and an owner certifies it (SM-01).
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from typing import Any

import yaml

OVERLAY_KINDS = frozenset({"synonym", "clarification_rule", "metric_version"})
#: Metric fields a definition fix may change. Ids, owners, units and certification may not.
METRIC_FIELDS = frozenset(
    {"label", "description", "expression", "filters", "numerator", "denominator", "synonyms"}
)


def apply(doc: dict[str, Any], fixes: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    for fix in fixes:
        kind, p = fix["kind"], fix["payload"]
        if kind == "synonym":
            items = out.get("metrics" if p["target_kind"] == "metric" else "dimensions", [])
            for item in items:
                if item["id"] == p["target_id"]:
                    syn = list(item.get("synonyms") or [])
                    if p["term"] not in syn:
                        syn.append(p["term"])
                    item["synonyms"] = syn
        elif kind == "clarification_rule":
            terms = list(out.get("ambiguous_terms") or [])
            if p["term"] not in terms:
                terms.append(p["term"])
            out["ambiguous_terms"] = terms
            for item in out.get("metrics", []):  # the term now names every option
                if item["id"] in p["options"]:
                    syn = list(item.get("synonyms") or [])
                    if p["term"] not in syn:
                        syn.append(p["term"])
                    item["synonyms"] = syn
            out["glossary"] = [  # a glossary entry would silently pick one option
                g for g in out.get("glossary") or [] if str(g.get("term", "")).lower() != p["term"]
            ]
        elif kind == "metric_version":
            for m in out.get("metrics", []):
                if m["id"] == p["metric_id"]:
                    for k, v in p["changes"].items():
                        m[k] = v
                    m["version"] = int(p["version"])
                    m["certified"] = False
    return out


def apply_text(text: str, fixes: Iterable[Mapping[str, Any]]) -> str:
    fixes = [f for f in fixes if f["kind"] in OVERLAY_KINDS]
    if not fixes:
        return text
    doc = yaml.safe_load(text) or {}
    header = "# Effective model: owner YAML plus active fixes " + ", ".join(
        f["fix_id"] for f in fixes
    )
    return header + "\n" + yaml.safe_dump(apply(doc, fixes), sort_keys=False, allow_unicode=True)
