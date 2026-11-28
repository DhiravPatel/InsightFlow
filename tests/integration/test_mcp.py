"""MCP surface (IF-SYS-114-V06, SEC2-13): stdio only, identity from local config, same policy."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow import UserContext
from insightflow.integrations.mcp import TOOLS, McpServer, identity_from_config


def _ident(ctx: UserContext) -> UserContext:
    return ctx.model_copy(update={"auth_source": "mcp_local"})


@pytest.fixture(scope="module")
def servers(kit_env: Any) -> dict[str, McpServer]:
    env = kit_env
    now = lambda: env.now  # noqa: E731
    return {
        p: McpServer(env.client, _ident(env.principal(p)), now=now)
        for p in ("frontline", "manager", "vp", "analyst")
    } | {
        "nobody": McpServer(
            env.client,
            UserContext(
                tenant_id=env.certifier().tenant_id,
                user_id="x",
                roles=("x",),
                auth_source="mcp_local",
            ),
            now=now,
        )
    }


def rpc(
    server: McpServer, method: str, params: dict[str, Any] | None = None, mid: int = 1
) -> dict[str, Any]:
    out = server.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
    assert out is not None
    return out


def call_tool(server: McpServer, name: str, **args: Any) -> dict[str, Any]:
    return rpc(server, "tools/call", {"name": name, "arguments": args})["result"]


def test_initialize_and_tools(servers: dict[str, McpServer]) -> None:
    s = servers["manager"]
    init = rpc(
        s,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    )
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert (
        rpc(s, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"]
        == "2025-11-25"
    )
    assert s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert rpc(s, "ping") == {"jsonrpc": "2.0", "id": 1, "result": {}}
    tools = rpc(s, "tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["ask", "list_metrics", "get_definition"]
    assert all(t["annotations"]["readOnlyHint"] for t in tools)


def test_ask_equals_the_library_under_the_configured_identity(
    kit_env: Any, servers: dict[str, McpServer]
) -> None:
    env = kit_env
    for persona in ("frontline", "manager", "vp"):
        q = "net sales by outlet last month"
        env.client.ask(q, env.principal(persona), now=env.now)
        res = call_tool(servers[persona], "ask", question=q)
        local = env.client.ask(q, env.principal(persona), now=env.now).model_dump(mode="json")
        got = res["structuredContent"]
        assert got["data"]["rows"] == local["data"]["rows"]  # same row scope as embedded
        assert res["isError"] is False and res["content"][0]["type"] == "text"
    rows = {p: len(call_tool(servers[p], "ask", question="net sales by outlet last month")["structuredContent"]["data"]["rows"]) for p in ("frontline", "manager", "vp")}  # fmt: skip
    assert rows["frontline"] == 1 and rows["manager"] == 2 and rows["vp"] == 5


def test_arguments_cannot_change_identity(servers: dict[str, McpServer]) -> None:
    out = rpc(servers["frontline"], "tools/call", {"name": "ask", "arguments": {"question": "sales", "tenant_id": "x", "roles": ["governance"]}})  # fmt: skip
    assert out["error"]["code"] == -32602 and "unknown argument" in out["error"]["message"]


def test_denied_identity(servers: dict[str, McpServer]) -> None:
    res = call_tool(servers["nobody"], "ask", question="net sales last month")
    assert res["structuredContent"]["status"] == "denied"
    assert call_tool(servers["nobody"], "list_metrics")["structuredContent"]["metrics"] == []


def test_definitions_do_not_leak_existence_or_sql(servers: dict[str, McpServer]) -> None:
    s = servers["analyst"]
    metrics = call_tool(s, "list_metrics")["structuredContent"]["metrics"]
    assert "net_sales" in {m["id"] for m in metrics}
    d = call_tool(s, "get_definition", metric_id="net_sales")
    assert d["isError"] is False and d["structuredContent"]["label"] == "Net sales"
    assert "expression" not in d["structuredContent"]  # analyst context has no can_view_sql
    missing = call_tool(s, "get_definition", metric_id="no_such_metric")
    hidden = call_tool(servers["nobody"], "get_definition", metric_id="net_sales")
    assert missing == hidden == {"content": [{"type": "text", "text": "That metric is not available to you."}], "isError": True}  # fmt: skip


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ("{not json", -32700),
        ('[{"jsonrpc": "2.0", "id": 1, "method": "ping"}]', -32600),
        ('{"jsonrpc": "1.0", "id": 1, "method": "ping"}', -32600),
        ('{"jsonrpc": "2.0", "id": 1, "method": "resources/list"}', -32601),
        ('{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "drop"}}', -32602),
        ('{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ask", "arguments": {"question": ""}}}', -32602),
    ],
)  # fmt: skip
def test_protocol_errors(servers: dict[str, McpServer], line: str, code: int) -> None:
    out = io.StringIO()
    servers["vp"].serve(io.StringIO(line + "\n"), out)
    assert json.loads(out.getvalue())["error"]["code"] == code


def test_oversized_message_and_notifications_are_silent_or_rejected(
    servers: dict[str, McpServer],
) -> None:
    out = io.StringIO()
    big = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"x": "a" * (1024 * 1024)}}
    )
    servers["vp"].serve(
        io.StringIO(big + "\n" + '{"jsonrpc":"2.0","method":"notifications/cancelled"}\n'), out
    )
    lines = out.getvalue().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["error"]["message"] == "message too large"


def test_identity_must_be_local(kit_env: Any) -> None:
    with pytest.raises(ValueError, match="mcp_local"):
        McpServer(kit_env.client, kit_env.principal("vp"))


def test_cli_serve_over_real_stdio(kit_env: Any, tmp_path: Path) -> None:
    env = kit_env
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    cfg = doc["insightflow"]
    cfg["cache"]["path"] = str(tmp_path / "cache.duckdb")  # the session env holds its own cache
    p = env.pack.meta["principals"]["manager"]
    cfg["mcp"] = {"identity": {"tenant_id": env.certifier().tenant_id, "user_id": p["user"], "roles": p["roles"], "timezone": "Asia/Kolkata"}}  # fmt: skip
    path = tmp_path / "insightflow.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_metrics", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "ask", "arguments": {"question": "How often should the cash drawer be counted?"}}},
    ]  # fmt: skip
    proc = subprocess.run(
        [sys.executable, "-m", "insightflow.cli.main", "mcp", "serve", "--config", str(path)],
        input="".join(json.dumps(m) + "\n" for m in msgs),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    replies = [json.loads(line) for line in proc.stdout.splitlines()]  # stdout is protocol only
    assert [r["id"] for r in replies] == [1, 2, 3, 4]
    assert replies[0]["result"]["serverInfo"]["name"] == "insightflow"
    assert len(replies[2]["result"]["structuredContent"]["metrics"]) > 10
    ask = replies[3]["result"]
    assert ask["structuredContent"]["route"] == "rag" and "twice a day" in ask["content"][0]["text"]
    assert "acting as" in proc.stderr


def test_cli_refuses_without_configured_identity(kit_env: Any) -> None:
    from insightflow.errors import AuthError

    with pytest.raises(AuthError):
        identity_from_config(kit_env.client)
    assert len(TOOLS) == 3
