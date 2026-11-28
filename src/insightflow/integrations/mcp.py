"""MCP server for local AI assistants (XIII.3, IF-SYS-114-V06, SEC2-13).

``insightflow mcp serve --config insightflow.yaml`` speaks the Model Context Protocol over
**stdio only** (newline-delimited JSON-RPC 2.0), so nothing listens on a network port.
Identity is the operator-configured ``mcp.identity``; nothing a client sends can change
it, and every tool call goes through the same policy engine as ``ask`` (deny by default).

Tools:

* ``ask``: {question, conversation_id?}. Returns the answer text (with KPIs, limitations
  and sources) as text content and the full response contract as ``structuredContent``.
* ``list_metrics``: the metrics this identity may ask about.
* ``get_definition``: {metric_id}. A metric that does not exist and one that is not granted
  give the same "not available" result (R1).

Implemented on the standard library: methods ``initialize``, ``ping``, ``tools/list``,
``tools/call`` and the ``notifications/*`` it may receive. Messages are capped at 1 MiB.
Logs go to stderr; stdout carries protocol messages only.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from datetime import datetime
from typing import IO, Any

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext
from insightflow.errors import InsightFlowError

log = logging.getLogger("insightflow.mcp")

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_MESSAGE_BYTES = 1024 * 1024
SERVER_INFO = {"name": "insightflow", "title": "InsightFlow", "version": "0.1.0"}

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL = (
    -32700,
    -32600,
    -32601,
    -32602,
    -32603,
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "ask",
        "title": "Ask a business question",
        "description": (
            "Answer a question over the organisation's governed metrics and documents, under the "
            "configured user's access. Every number in the answer is traced to query results; "
            "uncertified answers say so."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["question"],
            "properties": {
                "question": {"type": "string", "minLength": 1, "maxLength": 2000},
                "conversation_id": {
                    "type": "string",
                    "pattern": r"^[A-Za-z0-9_.:-]{1,128}$",
                    "description": "Reuse to ask follow-ups such as 'and last month?'.",
                },
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "list_metrics",
        "title": "List available metrics",
        "description": "Metrics the configured user may ask about, with labels and units.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "get_definition",
        "title": "Get a metric definition",
        "description": "How a metric is defined (label, type, unit, owner, version, certified).",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["metric_id"],
            "properties": {"metric_id": {"type": "string", "maxLength": 64}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
]


def _answer_text(r: dict[str, Any]) -> str:
    lines = [r.get("answer") or (r.get("narrative") or {}).get("short", "")]
    for k in r.get("kpis", []):
        lines.append(
            f"- {k['label']}: {k['value']}{' ' + k['currency'] if k.get('currency') else ''}"
        )
    clar = r.get("clarification")
    if clar:
        lines.append("Options: " + "; ".join(o.get("label", "") for o in clar["options"]))
    for c in r.get("citations", []):
        lines.append(
            f"[{c.get('n')}] {c.get('title')} {c.get('section', '')}: “{c.get('quote', '')}”"
        )
    for item in r.get("limitations", []):
        lines.append(f"Limitation: {item}")
    lines.append(
        f"(status {r['status']}, route {r['route']}, certified {str(r['certified']).lower()})"
    )
    return "\n".join(x for x in lines if x)


class McpServer:
    def __init__(
        self,
        client: InsightFlow,
        identity: UserContext,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if identity.auth_source != "mcp_local":
            raise ValueError("MCP identity must have auth_source='mcp_local'")
        self.client = client
        self.identity = identity
        self._now = now
        self.initialized = False

    def _at(self) -> datetime | None:
        return self._now() if self._now is not None else None

    # -- tools ------------------------------------------------------------------------------

    def _tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        spec = next((t for t in TOOLS if t["name"] == name), None)
        if spec is None:
            raise _RpcError(INVALID_PARAMS, f"unknown tool {name!r}")
        allowed = set(spec["inputSchema"]["properties"])
        extra = set(args) - allowed
        if extra:
            raise _RpcError(INVALID_PARAMS, f"unknown argument(s): {', '.join(sorted(extra))}")
        try:
            if name == "ask":
                q = args.get("question")
                if not isinstance(q, str) or not q.strip() or len(q) > 2000:
                    raise _RpcError(INVALID_PARAMS, "question must be a non-empty string")
                conv = args.get("conversation_id")
                if conv is not None and not isinstance(conv, str):
                    raise _RpcError(INVALID_PARAMS, "conversation_id must be a string")
                resp = self.client.ask(q, self.identity, conversation_id=conv, now=self._at())
                doc = resp.model_dump(mode="json")
                return {
                    "content": [{"type": "text", "text": _answer_text(doc)}],
                    "structuredContent": doc,
                    "isError": resp.status == "failed",
                }
            if name == "list_metrics":
                metrics = self.client.visible_metrics(self.identity, now=self._at())
                text = (
                    "\n".join(
                        f"- {m['id']}: {m['label']} ({m['unit']}"
                        + (", certified)" if m["certified"] else ")")
                        for m in metrics
                    )
                    or "No metrics are available to you."
                )
                return {
                    "content": [{"type": "text", "text": text}],
                    "structuredContent": {"metrics": metrics},
                    "isError": False,
                }
            mid = args.get("metric_id")
            if not isinstance(mid, str):
                raise _RpcError(INVALID_PARAMS, "metric_id must be a string")
            d = self.client.metric_definition(self.identity, mid, now=self._at())
            if d is None:
                return {
                    "content": [{"type": "text", "text": "That metric is not available to you."}],
                    "isError": True,
                }
            text = (
                f"{d['label']} ({d['id']} v{d['version']}, "
                + ("certified" if d["certified"] else "not certified")
                + f"): {d['description'] or 'a ' + d['type'] + ' metric'}; unit {d['unit']}; "
                + f"owner {d['owner'] or 'unassigned'}."
            )
            return {
                "content": [{"type": "text", "text": text}],
                "structuredContent": d,
                "isError": False,
            }
        except InsightFlowError as exc:  # policy, admission, validation: a tool-level error
            return {
                "content": [{"type": "text", "text": f"{exc.code}: {exc.detail}"}],
                "isError": True,
            }

    # -- protocol ---------------------------------------------------------------------------

    def handle(self, msg: Any) -> dict[str, Any] | None:
        """Handle one decoded JSON-RPC message; returns the response (None for notifications)."""
        if (
            not isinstance(msg, dict)
            or msg.get("jsonrpc") != "2.0"
            or not isinstance(msg.get("method"), str)
        ):
            return _error(
                msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "invalid request"
            )
        method, mid, params = msg["method"], msg.get("id"), msg.get("params") or {}
        is_notification = "id" not in msg
        if not isinstance(params, dict):
            return (
                None if is_notification else _error(mid, INVALID_PARAMS, "params must be an object")
            )
        if method.startswith("notifications/"):
            if method == "notifications/initialized":
                self.initialized = True
            return None
        if is_notification:
            return None
        try:
            if method == "initialize":
                requested = params.get("protocolVersion")
                version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
                return _result(
                    mid,
                    {
                        "protocolVersion": version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": SERVER_INFO,
                        "instructions": (
                            "Use `ask` for business questions; numbers come only from governed "
                            "queries under the configured user's access. Use `list_metrics` to see "
                            "what can be asked and `get_definition` for how a metric is defined."
                        ),
                    },
                )
            if method == "ping":
                return _result(mid, {})
            if method == "tools/list":
                return _result(mid, {"tools": TOOLS})
            if method == "tools/call":
                name, args = params.get("name"), params.get("arguments") or {}
                if not isinstance(name, str) or not isinstance(args, dict):
                    raise _RpcError(INVALID_PARAMS, "tools/call needs a name and object arguments")
                return _result(mid, self._tool(name, args))
            return _error(mid, METHOD_NOT_FOUND, f"method {method!r} not found")
        except _RpcError as exc:
            return _error(mid, exc.code, exc.message)
        except Exception as exc:  # never leak internals
            log.warning(
                "mcp.internal_error",
                extra={"event": "mcp.internal_error", "error_code": type(exc).__name__},
            )
            return _error(mid, INTERNAL, "internal error")

    def serve(self, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> None:
        src, dst = stdin or sys.stdin, stdout or sys.stdout
        for line in src:
            if not line.strip():
                continue
            if len(line.encode()) > MAX_MESSAGE_BYTES:
                out: dict[str, Any] | None = _error(None, INVALID_REQUEST, "message too large")
            else:
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    out = _error(None, PARSE_ERROR, "parse error")
                else:
                    if isinstance(msg, list):  # batches were removed in 2025-06-18
                        out = _error(None, INVALID_REQUEST, "batch requests are not supported")
                    else:
                        out = self.handle(msg)
            if out is not None:
                dst.write(
                    json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
                )
                dst.flush()


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _result(mid: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def identity_from_config(client: InsightFlow) -> UserContext:
    from insightflow.errors import AuthError

    ident = client.config.config.mcp.identity
    if ident is None:
        raise AuthError(
            "mcp.identity is not configured; the MCP server needs an explicit local identity",
            code="IF-AUTH-MISSING-CONTEXT",
        )
    return UserContext(
        tenant_id=ident.tenant_id,
        user_id=ident.user_id,
        roles=ident.roles,
        org_unit_ids=ident.org_unit_ids,
        persona=ident.persona,
        locale=ident.locale,
        timezone=ident.timezone,
        auth_source="mcp_local",
    )
