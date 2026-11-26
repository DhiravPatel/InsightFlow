"""IR document envelope, invariants and canonical hashing (IR-V2-01, IR-V2-02)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from insightflow.config.schema import IR_MAX_DEPTH, IR_MAX_NODES
from insightflow.errors import IRValidationError
from insightflow.ir.nodes import NODE_ID_PATTERN, REF_TARGETS, Node, NodeRef

IR_VERSION = "2.0"
MAX_IR_JSON_BYTES = 256 * 1024


class IRDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ir_version: str = Field(default=IR_VERSION, pattern=r"^2\.[0-9]{1,3}$")
    root: NodeRef
    nodes: dict[str, Node] = Field(min_length=1)

    def node(self, node_id: str) -> Any:
        return self.nodes[node_id]


def _ref_fields(node: Any) -> list[tuple[str, str]]:
    kind = node.node
    return [
        (fname, getattr(node, fname))
        for (k, fname) in REF_TARGETS
        if k == kind and getattr(node, fname) is not None
    ]


def check_invariants(
    doc: IRDocument, *, max_depth: int = IR_MAX_DEPTH, max_nodes: int = IR_MAX_NODES
) -> None:
    """DAG, reachability, typed references and size limits (IR-V2-02)."""
    import re

    if len(doc.nodes) > max_nodes:
        raise IRValidationError(
            f"IR has {len(doc.nodes)} nodes (limit {max_nodes})", code="IF-IR-LIMIT"
        )
    for nid in doc.nodes:
        if not re.fullmatch(NODE_ID_PATTERN, nid):
            raise IRValidationError(f"invalid node id {nid!r}")
    if doc.root not in doc.nodes:
        raise IRValidationError(f"root {doc.root!r} is not a node")
    for nid, node in doc.nodes.items():
        for fname, target in _ref_fields(node):
            if target not in doc.nodes:
                raise IRValidationError(f"{nid}.{fname} references missing node {target!r}")
            allowed = REF_TARGETS[(node.node, fname)]
            if doc.nodes[target].node not in allowed:
                raise IRValidationError(
                    f"{nid}.{fname} must reference {sorted(allowed)}, not {doc.nodes[target].node}"
                )

    state: dict[str, int] = {}  # 1 = on stack, 2 = done
    depth: dict[str, int] = {}

    def visit(nid: str) -> int:
        if state.get(nid) == 1:
            raise IRValidationError(f"IR contains a cycle through {nid!r}", code="IF-IR-CYCLE")
        if state.get(nid) == 2:
            return depth[nid]
        state[nid] = 1
        children = [t for _, t in _ref_fields(doc.nodes[nid])]
        d = 1 + max((visit(c) for c in children), default=0)
        state[nid] = 2
        depth[nid] = d
        return d

    total_depth = visit(doc.root)
    if total_depth > max_depth:
        raise IRValidationError(
            f"IR depth {total_depth} exceeds limit {max_depth}", code="IF-IR-LIMIT"
        )
    unreachable = sorted(set(doc.nodes) - set(state))
    if unreachable:
        raise IRValidationError(f"nodes not reachable from root: {unreachable}")
    root_kind = doc.nodes[doc.root].node
    if root_kind in ("Clarify", "Abstain") and len(doc.nodes) != 1:
        raise IRValidationError(f"{root_kind} must be the only node in a document")


def parse_document(
    data: Mapping[str, Any] | str | bytes,
    *,
    max_depth: int = IR_MAX_DEPTH,
    max_nodes: int = IR_MAX_NODES,
) -> IRDocument:
    """Validate untrusted IR (from VQL, the router or a model) into an :class:`IRDocument`."""
    if isinstance(data, str | bytes):
        raw = data.encode("utf-8") if isinstance(data, str) else data
        if len(raw) > MAX_IR_JSON_BYTES:
            raise IRValidationError(
                f"IR JSON larger than {MAX_IR_JSON_BYTES} bytes", code="IF-IR-LIMIT"
            )
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise IRValidationError("IR is not valid JSON") from None
    try:
        doc = IRDocument.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        raise IRValidationError(f"{where}: {first['msg']} ({exc.error_count()} error(s))") from None
    check_invariants(doc, max_depth=max_depth, max_nodes=max_nodes)
    return doc


def canonical_form(doc: IRDocument) -> dict[str, Any]:
    """Nodes renumbered n1.. in depth-first order from the root, refs rewritten."""
    order: list[str] = []

    def walk(nid: str) -> None:
        if nid in order:
            return
        order.append(nid)
        for _, target in _ref_fields(doc.nodes[nid]):
            walk(target)

    walk(doc.root)
    mapping = {old: f"n{i + 1}" for i, old in enumerate(order)}
    nodes: dict[str, Any] = {}
    for old in order:
        node = doc.nodes[old]
        body = node.model_dump(mode="json")
        for fname, target in _ref_fields(node):
            body[fname] = mapping[target]
        nodes[mapping[old]] = body
    return {"ir_version": doc.ir_version, "root": mapping[doc.root], "nodes": nodes}


def ir_hash(doc: IRDocument) -> str:
    """IR-V2-01: SHA-256 over canonical JSON; equal plans hash equal."""
    body = json.dumps(canonical_form(doc), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def single(node: Any) -> IRDocument:
    """Convenience: a one-node document."""
    doc = IRDocument(root="n1", nodes={"n1": node})
    check_invariants(doc)
    return doc
