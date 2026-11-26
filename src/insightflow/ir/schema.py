"""Closed JSON Schema for IR (ACC-M05, IF-SYS-061).

:func:`ir_json_schema` exports the IR document schema with ``additionalProperties: false``
everywhere and, when given the ids a principal may see, ``enum`` constraints on every
metric/dimension/column id field (RT-05). :func:`validate_model_output` is the single entry
point for model-drafted IR: size limit -> JSON -> closed schema -> pydantic -> invariants.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import jsonschema

from insightflow.errors import IRValidationError
from insightflow.ir.document import MAX_IR_JSON_BYTES, IRDocument, parse_document


@dataclass(frozen=True, slots=True)
class AllowedIds:
    metrics: frozenset[str] = field(default_factory=frozenset)
    dimensions: frozenset[str] = field(default_factory=frozenset)
    columns: frozenset[str] = field(default_factory=frozenset)
    tables: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def of(
        cls,
        metrics: Iterable[str] = (),
        dimensions: Iterable[str] = (),
        columns: Iterable[str] = (),
        tables: Iterable[str] = (),
    ) -> AllowedIds:
        return cls(frozenset(metrics), frozenset(dimensions), frozenset(columns), frozenset(tables))


_BASE: dict[str, Any] | None = None


def _base_schema() -> dict[str, Any]:
    global _BASE
    if _BASE is None:
        _BASE = IRDocument.model_json_schema()
    return _BASE


def _close(node: Any) -> None:
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            node.setdefault("additionalProperties", False)
        for v in node.values():
            _close(v)
    elif isinstance(node, list):
        for v in node:
            _close(v)


def _enum(prop: dict[str, Any], values: frozenset[str]) -> None:
    """Constrain a string (or array of strings, or nullable string) property to ``values``."""
    vals = sorted(values)
    if prop.get("type") == "array" and "items" in prop:
        prop["items"] = {"type": "string", "enum": vals}
    elif "anyOf" in prop:
        prop["anyOf"] = [
            ({"type": "string", "enum": vals} if o.get("type") == "string" else o)
            for o in prop["anyOf"]
        ]
    else:
        prop.pop("pattern", None)
        prop["enum"] = vals


def ir_json_schema(allowed: AllowedIds | None = None) -> dict[str, Any]:
    schema = copy.deepcopy(_base_schema())
    _close(schema)
    if allowed is None:
        return schema
    defs = schema.get("$defs", {})
    ids_any = allowed.metrics | allowed.dimensions | allowed.columns
    patches: dict[str, dict[str, frozenset[str]]] = {
        "MetricQuery": {"metrics": allowed.metrics, "dimensions": allowed.dimensions},
        "Decompose": {"metric": allowed.metrics, "candidate_dims": allowed.dimensions},
        "Forecast": {"metric": allowed.metrics},
        "TableQuery": {"tables": allowed.tables},
        "FieldRef": {"id": ids_any},
        "AlignBy": {"dimension": allowed.dimensions},
    }
    for def_name, props in patches.items():
        d = defs.get(def_name)
        if d is None:
            continue
        for prop_name, values in props.items():
            if prop_name in d.get("properties", {}):
                _enum(d["properties"][prop_name], values)
    return schema


def validate_model_output(
    text: str | bytes, allowed: AllowedIds, *, max_depth: int = 6, max_nodes: int = 24
) -> IRDocument:
    """Validate model-drafted IR JSON against the closed, id-restricted schema."""
    raw = text.encode("utf-8") if isinstance(text, str) else text
    if len(raw) > MAX_IR_JSON_BYTES:
        raise IRValidationError("model output too large", code="IF-IR-LIMIT")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise IRValidationError(
            "model output is not valid JSON", code="IF-IR-MODEL-OUTPUT"
        ) from None
    validator = jsonschema.Draft202012Validator(ir_json_schema(allowed))
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    if errors:
        e = errors[0]
        where = "/".join(str(p) for p in e.absolute_path) or "<root>"
        raise IRValidationError(
            f"model output rejected at {where}: {e.message[:200]}", code="IF-IR-MODEL-OUTPUT"
        )
    return parse_document(data, max_depth=max_depth, max_nodes=max_nodes)
