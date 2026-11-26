"""Canonical IR v2 (ADR-003): node types, invariants IR-V2-01..04, closed schema (ACC-M05)."""

from __future__ import annotations

import json
import os
import random
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from insightflow.errors import IRValidationError
from insightflow.ir import (
    AllowedIds,
    TableQuery,
    TypedLiteral,
    canonical_form,
    ir_hash,
    ir_json_schema,
    parse_document,
    validate_model_output,
)

MQ = {"node": "MetricQuery", "metrics": ["net_sales"], "dimensions": ["outlet"],
      "filters": [{"field": {"kind": "dimension", "id": "channel"}, "op": "in",
                   "values": [{"type": "string", "value": "SWG"}]}],
      "time": {"range": {"kind": "relative", "unit": "month", "to_date": True}, "grain": "day"},
      "order": [{"field": {"kind": "metric", "id": "net_sales"}, "dir": "desc"}], "limit": 10}  # fmt: skip

VALID_NODES: dict[str, dict[str, Any]] = {
    "MetricQuery": MQ,
    "TableQuery": {"node": "TableQuery", "tables": ["bills"],
                   "aggregations": [{"fn": "count"}, {"fn": "percentile", "p": 0.9,
                                     "field": {"kind": "column", "id": "bills.sub_total"}}]},
    "Decompose": {"node": "Decompose", "metric": "net_sales", "candidate_dims": ["outlet"],
                  "period_a": {"range": {"kind": "relative", "unit": "week", "offset": -1}},
                  "period_b": {"range": {"kind": "relative", "unit": "week", "offset": -2}}},
    "Forecast": {"node": "Forecast", "metric": "net_sales", "method": "seasonal_naive",
                 "history_window": {"range": {"kind": "relative", "unit": "day", "count": 90}},
                 "horizon": {"unit": "day", "count": 30}},
    "Retrieve": {"node": "Retrieve", "query_text": "discount cap", "collections": ["sop"]},
    "Clarify": {"node": "Clarify", "slot": "metric", "reason": "gross or net?",
                "options": [{"label": "Gross", "value": "gross_sales"}, {"label": "Net", "value": "net_sales"}]},
    "Abstain": {"node": "Abstain", "reason_code": "out_of_scope", "user_message": "I can't answer that."},
}  # fmt: skip


def doc(nodes: dict[str, Any], root: str = "n1") -> dict[str, Any]:
    return {"ir_version": "2.0", "root": root, "nodes": nodes}


@pytest.mark.parametrize("kind", sorted(VALID_NODES))
def test_each_standalone_node_type_validates(kind: str) -> None:
    d = parse_document(doc({"n1": VALID_NODES[kind]}))
    assert d.nodes["n1"].node == kind


def test_composite_nodes_validate() -> None:
    nodes = {
        "n1": {"node": "JoinEvidence", "data_ref": "n2", "doc_ref": "n4", "relation": "exceeds"},
        "n2": {"node": "Compare", "base": "n3", "other": "n5", "mode": "pct"},
        "n3": MQ,
        "n5": {**MQ, "time": {"range": {"kind": "relative", "unit": "month", "offset": -1, "to_date": True}}},
        "n4": {"node": "ExtractThreshold", "retrieve_ref": "n6",
               "field_schema": {"name": "discount_cap", "type": "percent", "unit": "%"}},
        "n6": VALID_NODES["Retrieve"],
    }  # fmt: skip
    d = parse_document(doc(nodes))
    assert len(d.nodes) == 6


@pytest.mark.parametrize(
    ("patch", "needle"),
    [
        ({"metrics": []}, "metrics"),
        ({"metrics": ["net_sales", "net_sales"]}, "duplicate"),
        ({"metrics": ["Net Sales"]}, "pattern"),
        ({"metrics": ["x; DROP TABLE bills"]}, "pattern"),
        ({"limit": 0}, "limit"),
        ({"limit": 10_001}, "limit"),
        ({"sql": "SELECT 1"}, "sql"),
        ({"filters": [{"field": {"kind": "dimension", "id": "outlet"}, "op": "eq", "values": []}]}, "takes 1..1"),
        ({"filters": [{"field": {"kind": "dimension", "id": "outlet"}, "op": "between",
                       "values": [{"type": "integer", "value": 1}]}]}, "takes 2..2"),
        ({"filters": [{"field": {"kind": "dimension", "id": "outlet"}, "op": "in",
                       "values": [{"type": "string", "value": "a"}, {"type": "integer", "value": 1}]}]}, "same type"),
        ({"filters": [{"field": {"kind": "dimension", "id": "outlet"}, "op": "starts_with",
                       "values": [{"type": "integer", "value": 1}]}]}, "starts_with"),
        ({"time": {"range": {"kind": "absolute", "start": "2026-02-01", "end": "2026-01-01"}}}, "before"),
        ({"time": {"range": {"kind": "absolute", "start": "2026-01-01T00:00:00+05:30",
                             "end": "2026-02-01T00:00:00+05:30"}}}, "without offset"),
        ({"time": {"range": {"kind": "relative", "unit": "month", "offset": 1}}}, "offset"),
    ],
)  # fmt: skip
def test_invalid_metric_query(patch: dict[str, Any], needle: str) -> None:
    with pytest.raises(IRValidationError, match=needle):
        parse_document(doc({"n1": {**MQ, **patch}}))


@pytest.mark.parametrize(
    ("lit", "ok"),
    [({"type": "integer", "value": 5}, True), ({"type": "integer", "value": True}, False),
     ({"type": "integer", "value": "5"}, False), ({"type": "decimal", "value": "12.50"}, True),
     ({"type": "decimal", "value": "NaN"}, False), ({"type": "decimal", "value": 1.5}, False),
     ({"type": "date", "value": "2026-02-30"}, False), ({"type": "date", "value": "2026-02-28"}, True),
     ({"type": "timestamp", "value": "2026-02-28T10:00:00"}, True), ({"type": "boolean", "value": 0}, False),
     ({"type": "string", "value": "x" * 513}, False)],
)  # fmt: skip
def test_typed_literals(lit: dict[str, Any], ok: bool) -> None:
    if ok:
        TypedLiteral(**lit)
    else:
        with pytest.raises(ValidationError):
            TypedLiteral(**lit)


def test_decimal_literal_is_exact() -> None:
    assert TypedLiteral(type="decimal", value="0.1").value == Decimal("0.1")


def test_table_query_is_never_certified() -> None:
    with pytest.raises(ValidationError):
        TableQuery(tables=("bills",), certified=True)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("nodes", "needle"),
    [
        ({"n1": {"node": "Compare", "base": "n2", "other": "n3"}, "n2": MQ}, "missing node"),
        ({"n1": {"node": "Compare", "base": "n2", "other": "n2"}, "n2": VALID_NODES["Retrieve"]}, "must reference"),
        ({"n1": {**MQ, "compare": "n2"}, "n2": {**MQ, "compare": "n1"}}, "cycle"),
        ({"n1": MQ, "n2": MQ}, "not reachable"),
        ({"n1": VALID_NODES["Abstain"], "n2": MQ}, "not reachable"),
        ({"x1": MQ}, "invalid node id"),
    ],
)  # fmt: skip
def test_document_invariants(nodes: dict[str, Any], needle: str) -> None:
    with pytest.raises(IRValidationError, match=needle):
        parse_document(doc(nodes, root="n1"))


def test_size_and_depth_limits() -> None:
    chain = {f"n{i}": {**MQ, "compare": f"n{i + 1}"} for i in range(1, 7)} | {"n7": MQ}
    with pytest.raises(IRValidationError, match="depth 7 exceeds"):
        parse_document(doc(chain))
    parse_document(doc(chain), max_depth=7, max_nodes=24)
    wide = {"n1": VALID_NODES["Retrieve"]} | {f"n{i}": MQ for i in range(2, 30)}
    with pytest.raises(IRValidationError, match="limit 24"):
        parse_document(doc(wide))
    with pytest.raises(IRValidationError, match="larger than"):
        parse_document("x" * 300_000)
    with pytest.raises(IRValidationError, match="not valid JSON"):
        parse_document("{nope")


def _renumber(d: dict[str, Any], rng: random.Random) -> dict[str, Any]:
    ids = list(d["nodes"])
    new = [f"n{i}" for i in rng.sample(range(1, 999), len(ids))]
    mapping = dict(zip(ids, new, strict=True))
    text = json.dumps(d)
    for old in sorted(ids, key=len, reverse=True):
        text = text.replace(f'"{old}"', f'"__{mapping[old]}"')
    return json.loads(text.replace('"__n', '"n'))


@settings(max_examples=int(os.environ.get("IF_HASH_EXAMPLES", "60")), deadline=None)
@given(st.integers(min_value=0, max_value=10**9))
def test_hash_invariant_under_renumbering_and_key_order(seed: int) -> None:
    base = doc({"n1": {"node": "Compare", "base": "n2", "other": "n3", "mode": "pct"},
                "n2": MQ, "n3": {**MQ, "limit": 5}})  # fmt: skip
    rng = random.Random(seed)
    shuffled = _renumber(base, rng)
    shuffled["nodes"] = dict(rng.sample(list(shuffled["nodes"].items()), len(shuffled["nodes"])))
    assert ir_hash(parse_document(base)) == ir_hash(parse_document(shuffled))


def test_hash_sensitive_to_meaning() -> None:
    a = parse_document(doc({"n1": MQ}))
    b = parse_document(doc({"n1": {**MQ, "limit": 11}}))
    c = parse_document(doc({"n1": {**MQ, "dimensions": []}}))
    assert len({ir_hash(a), ir_hash(b), ir_hash(c)}) == 3
    assert canonical_form(a)["root"] == "n1"


def test_closed_schema_rejects_unknown_ids_and_fields() -> None:
    allowed = AllowedIds.of(metrics=["net_sales"], dimensions=["outlet", "channel"])
    ok = validate_model_output(json.dumps(doc({"n1": MQ})), allowed)
    assert ok.root == "n1"
    for bad in (
        doc({"n1": {**MQ, "metrics": ["gross_sales"]}}),          # id not granted
        doc({"n1": {**MQ, "dimensions": ["salary"]}}),             # dimension not granted
        doc({"n1": {**MQ, "sql": "SELECT * FROM bills"}}),         # extra field (no SQL in IR)
        {**doc({"n1": MQ}), "explanation": "trust me"},             # extra envelope field
        doc({"n1": {**MQ, "filters": [{"field": {"kind": "column", "id": "bills.secret"},
                                        "op": "not_null"}]}}),     # column not granted
    ):  # fmt: skip
        with pytest.raises(IRValidationError) as e:
            validate_model_output(json.dumps(bad), allowed)
        assert e.value.code == "IF-IR-MODEL-OUTPUT"
    with pytest.raises(IRValidationError):
        validate_model_output("not json", allowed)


def test_exported_schema_is_closed() -> None:
    schema = ir_json_schema()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                assert node.get("additionalProperties") is False, node.get("title")
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
