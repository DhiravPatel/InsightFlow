"""Custom agent tools and templates (EX-01, IF-SYS-008).

A plugin tool is a typed function the bounded agent can call from a plugin template:

* ``args_schema`` is a closed JSON Schema object (``additionalProperties: false``); every call
  is validated before the handler runs, and the result is validated against
  ``result_schema`` when one is given;
* policy annotations (``required_roles``, ``required_metrics``) are checked against the
  *current* decision for the original principal on every call (IF-SYS-104-V03);
* ``side_effect`` is declared: only ``read_only`` tools are accepted under the zero-cost
  profile (the registry enforces it), and no tool gets a connector or the policy engine;
  data is reachable only through :attr:`ToolCall.metric_query`, which runs through the same
  policy-scoped executor as every other query and spends the query budget;
* each call spends the ``tool_calls`` budget, runs with a timeout, must return a JSON object
  of at most ``max_result_bytes``, and is recorded in the trace (argument *names* only).

Numbers a template states from a tool result must be registered with
:func:`insightflow.agent.core.num`, so the claim checker can trace them (non-negotiable 5).
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from insightflow.errors import InsightFlowError

if TYPE_CHECKING:
    from insightflow.agent.core import Outcome, Tools
    from insightflow.agent.templates import Request
    from insightflow.execute.coordinator import TabularResult
    from insightflow.ir.nodes import MetricQuery

SideEffect = Literal["read_only", "writes", "external_network"]
NAME = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
BUILTIN_TOOLS = frozenset({"metric_query", "get_freshness", "retrieve"})


class PluginError(InsightFlowError):
    code = "IF-PLUGIN-INVALID"


@dataclass(frozen=True, slots=True)
class ToolCall:
    """What a plugin tool handler receives: arguments and governed capabilities only."""

    args: Mapping[str, Any]
    tenant_id: str
    user_id: str
    roles: tuple[str, ...]
    metric_query: Callable[[MetricQuery], TabularResult]
    deadline: float  # time.monotonic() value by which the handler should return


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    args_schema: Mapping[str, Any]
    handler: Callable[[ToolCall], Mapping[str, Any]]
    side_effect: SideEffect = "read_only"
    required_roles: tuple[str, ...] = ()
    required_metrics: tuple[str, ...] = ()
    result_schema: Mapping[str, Any] | None = None
    timeout_s: float = 5.0
    max_result_bytes: int = 64 * 1024

    def validate(self) -> None:
        import jsonschema

        if not NAME.match(self.name) or self.name in BUILTIN_TOOLS:
            raise PluginError(f"invalid or reserved tool name {self.name!r}")
        if not self.description.strip():
            raise PluginError(f"tool {self.name!r} needs a description")
        s = self.args_schema
        if s.get("type") != "object" or s.get("additionalProperties") is not False:
            raise PluginError(
                f"tool {self.name!r}: args_schema must be an object with "
                "additionalProperties: false"
            )
        for schema in (s, self.result_schema):
            if schema is not None:
                try:
                    jsonschema.Draft202012Validator.check_schema(dict(schema))
                except jsonschema.SchemaError as exc:
                    raise PluginError(f"tool {self.name!r}: bad schema: {exc.message}") from None
        if not 0 < self.timeout_s <= 60 or not 0 < self.max_result_bytes <= 1024 * 1024:
            raise PluginError(f"tool {self.name!r}: timeout or result size out of bounds")


@dataclass(frozen=True, slots=True)
class TemplateSpec:
    """A plugin analysis template, tried after the built-in templates decline."""

    name: str
    description: str
    matches: Callable[[Request], bool]
    run: Callable[[Request, Tools, Outcome], None]

    def validate(self) -> None:
        if not NAME.match(self.name):
            raise PluginError(f"invalid template name {self.name!r}")


@dataclass(slots=True)
class AgentExtensions:
    tools: dict[str, ToolSpec] = field(default_factory=dict)
    templates: dict[str, TemplateSpec] = field(default_factory=dict)


@dataclass(slots=True)
class Principal:
    """The original principal and a way to get their *current* grants, per call."""

    tenant_id: str
    user_id: str
    roles: tuple[str, ...]
    granted_metrics: Callable[[], frozenset[str]]


_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="if-plugin-tool")


def call_tool(tools: Tools, name: str, args: Mapping[str, Any], purpose: str) -> dict[str, Any]:
    """Run one plugin tool call under validation, policy annotations, budget and timeout."""
    import jsonschema

    ext, who = tools.extensions, tools.principal
    spec = ext.tools.get(name) if ext is not None else None
    if spec is None or who is None:
        raise PluginError(f"unknown tool {name!r}", code="IF-PLUGIN-UNKNOWN")
    tools.budget.spend("tool_calls")
    t0 = time.monotonic()
    try:
        jsonschema.Draft202012Validator(dict(spec.args_schema)).validate(dict(args))
    except jsonschema.ValidationError as exc:
        raise PluginError(
            f"tool {name!r}: invalid arguments: {exc.message}", code="IF-PLUGIN-ARGS"
        ) from None
    if spec.required_roles and not set(spec.required_roles) & set(who.roles):
        raise PluginError(
            f"tool {name!r} is not permitted for this principal", code="IF-POLICY-DENIED"
        )
    missing = set(spec.required_metrics) - who.granted_metrics()
    if missing:
        raise PluginError(
            f"tool {name!r} needs metrics this principal cannot see", code="IF-POLICY-DENIED"
        )
    call = ToolCall(
        args=dict(args),
        tenant_id=who.tenant_id,
        user_id=who.user_id,
        roles=who.roles,
        metric_query=lambda q: tools.metric_query(q, f"{name}: {purpose}"),
        deadline=t0 + spec.timeout_s,
    )
    fut = _POOL.submit(spec.handler, call)
    try:
        raw = fut.result(timeout=spec.timeout_s)
    except concurrent.futures.TimeoutError:
        fut.cancel()
        raise PluginError(
            f"tool {name!r} timed out after {spec.timeout_s:g} s", code="IF-PLUGIN-TIMEOUT"
        ) from None
    except InsightFlowError:
        raise
    except Exception as exc:  # a plugin bug must not leak internals or crash the request
        raise PluginError(
            f"tool {name!r} failed ({type(exc).__name__})", code="IF-PLUGIN-FAILED"
        ) from None
    if not isinstance(raw, Mapping):
        raise PluginError(f"tool {name!r} must return a JSON object", code="IF-PLUGIN-RESULT")
    try:
        body = json.dumps(raw, sort_keys=True, default=str)
    except (TypeError, ValueError):
        raise PluginError(
            f"tool {name!r} returned a non-JSON result", code="IF-PLUGIN-RESULT"
        ) from None
    if len(body.encode()) > spec.max_result_bytes:
        raise PluginError(
            f"tool {name!r} returned more than {spec.max_result_bytes} bytes",
            code="IF-PLUGIN-RESULT",
        )
    result: dict[str, Any] = json.loads(body)
    if spec.result_schema is not None:
        try:
            jsonschema.Draft202012Validator(dict(spec.result_schema)).validate(result)
        except jsonschema.ValidationError as exc:
            raise PluginError(
                f"tool {name!r}: result does not match its schema: {exc.message}",
                code="IF-PLUGIN-RESULT",
            ) from None
    tools.trace.state(
        "ACT",
        tool=f"plugin:{name}",
        purpose=purpose,
        args=sorted(args),
        side_effect=spec.side_effect,
        ms=round((time.monotonic() - t0) * 1000, 2),
    )
    return result
