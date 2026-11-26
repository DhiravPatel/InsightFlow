"""Schema discovery (IF-SYS-020): introspect, classify columns, infer candidate joins.

Discovery *suggests*; it never certifies meaning (§1). Every inferred relationship starts
``unreviewed``; PII and free-text flags are conservative name-based heuristics that make a
column ineligible for the value index (VI-01) until an owner says otherwise.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Literal

from insightflow.catalog.connectors.base import (
    CatalogSnapshot,
    ColumnInfo,
    Connector,
    IntrospectScope,
    Relationship,
    TableInfo,
)
from insightflow.context.runtime import OperationScope
from insightflow.obs.logging import get_logger, operation

log = get_logger("insightflow.catalog.discovery")

Cardinality = Literal["many_to_one", "one_to_one", "one_to_many", "many_to_many", "unknown"]

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ip", re.compile(r"(^|_)ip(_?addr(ess)?)?($|_)")),
    ("email", re.compile(r"(^|_)e?mail(_?addr(ess)?)?($|_)")),
    ("phone", re.compile(r"(^|_)(phone|mobile|msisdn|contact_no|whatsapp)($|_)")),
    ("person_name", re.compile(r"(^|_)(first|last|full|middle|customer|guest|person)_?name$")),
    ("address", re.compile(r"(^|_)(address|addr|street|pincode|zip|postal_code)($|_)")),
    ("gov_id", re.compile(r"(^|_)(pan|aadhaar|aadhar|ssn|passport|national_id|tax_id)($|_)")),
    ("dob", re.compile(r"(^|_)(dob|date_of_birth|birth_?date)($|_)")),
    ("payment_card", re.compile(r"(^|_)(card_?number|pan_number|cvv|iban)($|_)")),
)
_FREE_TEXT = re.compile(
    r"(^|_)(comment|comments|note|notes|remark|remarks|description|"
    r"feedback|review|message|body|reason)($|_)"
)


def classify_column(col: ColumnInfo) -> ColumnInfo:
    name = col.name.lower()
    pii = next((cls for cls, pat in _PII_PATTERNS if pat.search(name)), None)
    free = bool(_FREE_TEXT.search(name)) and col.logical_type in ("string", "unknown")
    return replace(col, pii_class=pii, free_text=free)


def _is_unique(table: TableInfo, cols: tuple[str, ...]) -> bool:
    return bool(cols) and (cols == table.primary_key or cols in table.unique_sets)


def infer_relationships(tables: tuple[TableInfo, ...]) -> tuple[Relationship, ...]:
    by_name = {t.qualified_name: t for t in tables} | {t.name: t for t in tables}
    rels: dict[tuple[str, tuple[str, ...], str, tuple[str, ...]], Relationship] = {}
    for t in tables:
        for fk in t.foreign_keys:
            ref = by_name.get(fk.ref_table)
            ref_cols = fk.ref_columns if any(fk.ref_columns) else (ref.primary_key if ref else ())
            if ref is None or not ref_cols:
                continue
            card: Cardinality = "one_to_one" if _is_unique(t, fk.columns) else "many_to_one"
            if not _is_unique(ref, tuple(ref_cols)):
                card = "many_to_many"
            key = (t.qualified_name, fk.columns, ref.qualified_name, tuple(ref_cols))
            rels[key] = Relationship(
                t.qualified_name,
                fk.columns,
                ref.qualified_name,
                tuple(ref_cols),
                card,
                "foreign_key",
            )
    # Name match: <x>_id -> table x / xs / xes with single-column primary key "id" or "<x>_id".
    for t in tables:
        for c in t.columns:
            m = re.fullmatch(r"([a-z][a-z0-9_]*?)_id", c.name.lower())
            if not m or c.primary_key:
                continue
            stem = m.group(1)
            for cand in (stem, f"{stem}s", f"{stem}es", stem.rstrip("y") + "ies"):
                ref = by_name.get(cand)
                if ref is None or ref is t or len(ref.primary_key) != 1:
                    continue
                pk = ref.primary_key[0]
                if pk.lower() not in ("id", c.name.lower()):
                    continue
                key = (t.qualified_name, (c.name,), ref.qualified_name, (pk,))
                if key not in rels:
                    card2: Cardinality = "one_to_one" if _is_unique(t, (c.name,)) else "many_to_one"
                    rels[key] = Relationship(
                        t.qualified_name, (c.name,), ref.qualified_name, (pk,), card2, "name_match"
                    )
                break
    return tuple(sorted(rels.values(), key=lambda r: (r.left_table, r.left_columns, r.right_table)))


def discover(connector: Connector, scope: IntrospectScope, op: OperationScope) -> CatalogSnapshot:
    with operation(log, "catalog.discover", source_id=connector.id) as outcome:
        raw = connector.introspect(scope, op)
        tables = tuple(
            replace(t, columns=tuple(classify_column(c) for c in t.columns)) for t in raw.tables
        )
        snap = replace(raw, tables=tables, relationships=infer_relationships(tables))
        outcome.update(
            tables=len(tables), relationships=len(snap.relationships), truncated=snap.truncated
        )
        return snap
