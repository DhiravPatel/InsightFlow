"""OpenAPI 3.1 document for sidecar mode (IF-SYS-114-V05).

Generated from the same pydantic models as the response contract, so the published spec
cannot drift from what the sidecar returns. Java, .NET and Go hosts can generate a client
from it (XIII.3); ``insightflow openapi`` writes it, and ``scripts/export_contract.py``
keeps a copy in ``packages/sdk-ts/contract/openapi.json``.
"""

from __future__ import annotations

import json
from typing import Any

from insightflow.api.response import CONTRACT_VERSION, AskResponse

_ERROR_CODES = (
    "IF-AUTH-TOKEN-MISSING, IF-AUTH-TOKEN-MALFORMED, IF-AUTH-TOKEN-SIGNATURE, "
    "IF-AUTH-TOKEN-EXPIRED, IF-AUTH-TOKEN-AUDIENCE, IF-AUTH-TOKEN-CLAIMS, IF-AUTH-TOKEN-TTL"
)


def _rewrite(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            k: (
                v.replace("#/$defs/", "#/components/schemas/")
                if k == "$ref" and isinstance(v, str)
                else _rewrite(v)
            )
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [_rewrite(v) for v in node]
    return node


def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


def _json_body(name: str) -> dict[str, Any]:
    return {"required": True, "content": {"application/json": {"schema": _ref(name)}}}


def _ok(name: str, description: str) -> dict[str, Any]:
    return {"description": description, "content": {"application/json": {"schema": _ref(name)}}}


def _errors(*statuses: int) -> dict[str, Any]:
    text = {
        400: "Invalid request (IF-REQUEST-INVALID, IF-CONVERSATION-ID).",
        401: f"Missing or invalid context token ({_ERROR_CODES}).",
        403: "Valid identity that is not allowed (IF-AUTH-DENIED, IF-AUTH-EXPIRED, "
        "IF-AUTH-EXPORT: no export grant, IF-AUTH-BROWSER: requests carrying an Origin "
        "header are refused).",
        404: "Unknown, expired or another principal's request id (IF-REQUEST-UNKNOWN).",
        413: "Request body too large (IF-REQUEST-TOO-LARGE).",
        429: "Admission control (IF-EXEC-ADMISSION-RATE, -BUSY, -BUDGET, -COST).",
        500: "Internal error (IF-INTERNAL); details are only in the sidecar's redacted logs.",
        503: "The engine is not open (IF-RUNTIME-STATE).",
    }
    return {str(s): _ok("Error", text[s]) for s in statuses}


def document(server_url: str = "http://127.0.0.1:8765") -> dict[str, Any]:
    ask_schema = AskResponse.model_json_schema(mode="serialization", ref_template="#/$defs/{model}")
    defs = ask_schema.pop("$defs", {})
    schemas: dict[str, Any] = {k: _rewrite(v) for k, v in defs.items()}
    schemas["AskResponse"] = _rewrite(ask_schema)
    from insightflow.api.dashboards import DashboardSummary, DashboardView, PinResult
    from insightflow.api.peers import PeerBenchmark

    for model in (DashboardView, DashboardSummary, PinResult, PeerBenchmark):
        sch = model.model_json_schema(mode="serialization", ref_template="#/$defs/{model}")
        for k, v in sch.pop("$defs", {}).items():
            schemas.setdefault(k, _rewrite(v))
        schemas[model.__name__] = _rewrite(sch)
    id_pattern = r"^[A-Za-z0-9_.:-]{1,128}$"
    schemas.update(
        {
            "Error": {
                "type": "object",
                "additionalProperties": False,
                "required": ["error"],
                "properties": {
                    "error": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["code", "message"],
                        "properties": {
                            "code": {"type": "string", "pattern": r"^IF-[A-Z0-9-]+$"},
                            "message": {"type": "string"},
                        },
                    }
                },
            },
            "DashboardList": {
                "type": "object",
                "additionalProperties": False,
                "required": ["dashboards"],
                "properties": {"dashboards": {"type": "array", "items": _ref("DashboardSummary")}},
            },
            "CreateDashboardRequest": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title"],
                "properties": {
                    "title": {"type": "string", "minLength": 1, "maxLength": 120},
                    "shared_roles": {
                        "type": "array",
                        "items": {"type": "string", "pattern": id_pattern},
                    },
                },
            },
            "DashboardCreated": {
                "type": "object",
                "additionalProperties": False,
                "required": ["dashboard_id"],
                "properties": {"dashboard_id": {"type": "string"}},
            },
            "PinRequest": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "dashboard_id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_.-]{0,63}$"},
                    "title": {"type": "string", "maxLength": 120},
                },
            },
            "EmptyRequest": {"type": "object", "additionalProperties": False, "properties": {}},
            "Deleted": {
                "type": "object",
                "additionalProperties": False,
                "required": ["deleted"],
                "properties": {"deleted": {"const": True}},
            },
            "Removed": {
                "type": "object",
                "additionalProperties": False,
                "required": ["removed"],
                "properties": {"removed": {"const": True}},
            },
            "AskRequest": {
                "type": "object",
                "additionalProperties": False,
                "required": ["question"],
                "properties": {
                    "question": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "conversation_id": {"type": "string", "pattern": id_pattern},
                    "source_id": {"type": "string", "pattern": id_pattern},
                },
            },
            "Suggestion": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "kind", "metric_ids"],
                "properties": {
                    "text": {"type": "string"},
                    "kind": {"enum": ["verified_query", "kpi"]},
                    "metric_ids": {"type": "array", "items": {"type": "string"}},
                },
            },
            "SuggestionsResponse": {
                "type": "object",
                "additionalProperties": False,
                "required": ["suggestions"],
                "properties": {"suggestions": {"type": "array", "items": _ref("Suggestion")}},
            },
            "HowCalculated": {
                "type": "object",
                "additionalProperties": False,
                "required": ["request_id", "steps", "metrics"],
                "properties": {
                    "request_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
                    "steps": {"type": "array", "items": {"type": "string"}},
                    "metrics": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["id", "label", "version", "definition"],
                            "properties": {
                                "id": {"type": "string"},
                                "label": {"type": "string"},
                                "version": {"type": "integer"},
                                "definition": {"type": "string"},
                            },
                        },
                    },
                },
            },
            "FeedbackRequest": {
                "type": "object",
                "additionalProperties": False,
                "required": ["rating"],
                "properties": {
                    "rating": {"enum": ["up", "down"]},
                    "reason": {
                        "enum": [
                            "wrong_number",
                            "wrong_metric",
                            "wrong_scope",
                            "wrong_period",
                            "unclear",
                            "slow",
                            "other",
                        ]
                    },
                    "comment": {"type": "string", "maxLength": 1000},
                },
            },
            "FeedbackRecorded": {
                "type": "object",
                "additionalProperties": False,
                "required": ["recorded"],
                "properties": {"recorded": {"const": True}},
            },
            "Explanation": {
                "type": "object",
                "description": "Routing explanation (IF-SYS-099-V08): route, rule, deciding "
                "signal, alternatives, signals, level, normalized question, assumptions.",
                "required": ["route", "rule", "status", "signals"],
                "properties": {
                    "route": {"type": "string"},
                    "rule": {"type": "string"},
                    "status": {"type": "string"},
                    "deciding_signal": {"type": "string"},
                    "signals": {"type": "object"},
                },
            },
            "Health": {
                "type": "object",
                "additionalProperties": False,
                "required": ["status", "contract_version"],
                "properties": {
                    "status": {"type": "string"},
                    "contract_version": {"const": CONTRACT_VERSION},
                },
            },
        }
    )
    rid = {
        "name": "request_id",
        "in": "path",
        "required": True,
        "schema": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
    }
    dash_id = {
        "name": "dashboard_id",
        "in": "path",
        "required": True,
        "schema": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_.-]{0,63}$"},
    }
    correlation = {
        "name": "X-Correlation-Id",
        "in": "header",
        "required": False,
        "description": "Echoed back; generated when absent or malformed.",
        "schema": {"type": "string", "pattern": id_pattern},
    }
    auth: list[dict[str, list[str]]] = [{"contextToken": []}]
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "InsightFlow sidecar",
            "version": CONTRACT_VERSION,
            "summary": "Governed answers over your business data (response contract 2.0).",
            "description": (
                "Sidecar mode (Topology T2). Listens on loopback or a Unix socket only and must "
                "never be exposed to browsers: requests that carry an Origin header are refused. "
                "Identity comes only from the bearer context token (HS256 JWS signed with the "
                "shared IF_SIDECAR_SECRET; claims sub, tenant_id, roles, org_unit_ids, persona, "
                "attributes, locale, timezone, can_view_sql, grants_valid_until, iat, exp <= "
                "iat + 900, aud = insightflow-sidecar)."
            ),
            "license": {"name": "Apache-2.0", "identifier": "Apache-2.0"},
        },
        "servers": [{"url": server_url, "description": "loopback sidecar"}],
        "security": auth,
        "paths": {
            "/v1/health": {
                "get": {
                    "operationId": "health",
                    "summary": "Liveness and contract version",
                    "security": [],
                    "responses": {"200": _ok("Health", "Open"), **_errors(503)},
                }
            },
            "/v1/ask": {
                "post": {
                    "operationId": "ask",
                    "summary": "Answer a question for the token's principal",
                    "parameters": [correlation],
                    "requestBody": _json_body("AskRequest"),
                    "responses": {
                        "200": _ok(
                            "AskResponse",
                            "Response contract 2.0. Denials, clarifications and abstentions are "
                            "200 with the matching status.",
                        ),
                        **_errors(400, 401, 403, 413, 429, 500, 503),
                    },
                }
            },
            "/v1/ask/stream": {
                "post": {
                    "operationId": "askStream",
                    "summary": "Answer as a Server-Sent Events stream (IX.11 order)",
                    "parameters": [correlation],
                    "requestBody": _json_body("AskRequest"),
                    "responses": {
                        "200": {
                            "description": (
                                "Events: accepted, understanding, route, (clarification | plan), "
                                "query_started*, kpis, chart, narrative_delta*, claims_verified, "
                                'then done (data: {"response": AskResponse}) or error (data: '
                                "Error.error)."
                            ),
                            "content": {"text/event-stream": {"schema": {"type": "string"}}},
                        },
                        **_errors(400, 401, 403, 413, 503),
                    },
                }
            },
            "/v1/explain": {
                "post": {
                    "operationId": "explain",
                    "summary": "Routing explanation; executes nothing",
                    "parameters": [correlation],
                    "requestBody": _json_body("AskRequest"),
                    "responses": {
                        "200": _ok("Explanation", "Route, rule and signals"),
                        **_errors(400, 401, 403, 413, 500, 503),
                    },
                }
            },
            "/v1/suggestions": {
                "get": {
                    "operationId": "suggestions",
                    "summary": "Policy-filtered verified questions and persona KPIs",
                    "parameters": [
                        correlation,
                        {
                            "name": "prefix",
                            "in": "query",
                            "schema": {"type": "string", "maxLength": 200},
                        },
                        {
                            "name": "limit",
                            "in": "query",
                            "schema": {"type": "integer", "minimum": 1, "maximum": 20},
                        },
                    ],
                    "responses": {
                        "200": _ok("SuggestionsResponse", "Suggestions"),
                        **_errors(400, 401, 403, 500, 503),
                    },
                }
            },
            "/v1/answers/{request_id}/how": {
                "get": {
                    "operationId": "howCalculated",
                    "summary": "An answer's calculation in plain words (owner only, no SQL)",
                    "parameters": [rid, correlation],
                    "responses": {
                        "200": _ok("HowCalculated", "Steps and metric definitions"),
                        **_errors(401, 403, 404, 503),
                    },
                }
            },
            "/v1/answers/{request_id}/feedback": {
                "post": {
                    "operationId": "feedback",
                    "summary": "Rate an answer (owner only)",
                    "parameters": [rid, correlation],
                    "requestBody": _json_body("FeedbackRequest"),
                    "responses": {
                        "200": _ok("FeedbackRecorded", "Recorded"),
                        **_errors(400, 401, 403, 404, 413, 503),
                    },
                }
            },
            "/v1/dashboards": {
                "get": {
                    "operationId": "listDashboards",
                    "summary": "Dashboards the caller owns or that are shared with their roles",
                    "parameters": [correlation],
                    "responses": {
                        "200": _ok("DashboardList", "Dashboards"),
                        **_errors(401, 403, 503),
                    },
                },
                "post": {
                    "operationId": "createDashboard",
                    "summary": "Create an empty dashboard (DB-01)",
                    "parameters": [correlation],
                    "requestBody": _json_body("CreateDashboardRequest"),
                    "responses": {
                        "200": _ok("DashboardCreated", "Created"),
                        **_errors(400, 401, 403, 413, 503),
                    },
                },
            },
            "/v1/dashboards/persona": {
                "post": {
                    "operationId": "personaDashboard",
                    "summary": "Build 'my area' from the caller's persona KPI set (DB-02)",
                    "parameters": [correlation],
                    "requestBody": _json_body("EmptyRequest"),
                    "responses": {
                        "200": _ok("DashboardCreated", "Built"),
                        **_errors(400, 401, 403, 503),
                    },
                }
            },
            "/v1/dashboards/{dashboard_id}": {
                "get": {
                    "operationId": "viewDashboard",
                    "summary": "Every tile re-executed under the caller's own policy",
                    "parameters": [dash_id, correlation],
                    "responses": {
                        "200": _ok("DashboardView", "Tiles"),
                        **_errors(401, 403, 404, 429, 503),
                    },
                }
            },
            "/v1/dashboards/{dashboard_id}/delete": {
                "post": {
                    "operationId": "deleteDashboard",
                    "summary": "Delete a dashboard (owner only)",
                    "parameters": [dash_id, correlation],
                    "requestBody": _json_body("EmptyRequest"),
                    "responses": {
                        "200": _ok("Deleted", "Deleted"),
                        **_errors(401, 403, 404, 503),
                    },
                }
            },
            "/v1/dashboards/{dashboard_id}/tiles/{tile_id}/delete": {
                "post": {
                    "operationId": "removeTile",
                    "summary": "Remove a tile (owner only)",
                    "parameters": [
                        dash_id,
                        {
                            "name": "tile_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "pattern": "^t_[0-9a-f]{12}$"},
                        },
                        correlation,
                    ],
                    "requestBody": _json_body("EmptyRequest"),
                    "responses": {
                        "200": _ok("Removed", "Removed"),
                        **_errors(401, 403, 404, 503),
                    },
                }
            },
            "/v1/answers/{request_id}/pin": {
                "post": {
                    "operationId": "pinAnswer",
                    "summary": "Pin an answer's plan (IR, never results) as a dashboard tile",
                    "parameters": [rid, correlation],
                    "requestBody": _json_body("PinRequest"),
                    "responses": {
                        "200": _ok("PinResult", "Pinned"),
                        **_errors(400, 401, 403, 404, 503),
                    },
                }
            },
            "/v1/peers/{metric_id}": {
                "get": {
                    "operationId": "peerBenchmark",
                    "summary": (
                        "Anonymized peer benchmark: own members in rank buckets, peer median and "
                        "quartiles, at least 5 peers (OH-05)"
                    ),
                    "parameters": [
                        {
                            "name": "metric_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,63}$"},
                        },
                        {
                            "name": "period",
                            "in": "query",
                            "schema": {
                                "type": "string",
                                "default": "last_month",
                                "enum": [
                                    "today",
                                    "yesterday",
                                    "this_week",
                                    "last_week",
                                    "this_month",
                                    "last_month",
                                    "last_quarter",
                                ],
                            },
                        },
                        correlation,
                    ],
                    "responses": {
                        "200": _ok("PeerBenchmark", "Benchmark"),
                        **_errors(400, 401, 403, 503),
                    },
                }
            },
            "/v1/answers/{request_id}/export": {
                "get": {
                    "operationId": "exportAnswer",
                    "summary": (
                        "Watermarked rows of an answer (owner only; needs a can_export grant, "
                        "re-run under current policy, row-capped, audited; SEC2-10)"
                    ),
                    "parameters": [
                        rid,
                        correlation,
                        {
                            "name": "format",
                            "in": "query",
                            "schema": {"type": "string", "enum": ["csv", "json"], "default": "csv"},
                        },
                    ],
                    "responses": {
                        "200": {
                            "description": "The export file (attachment)",
                            "headers": {"X-InsightFlow-Export-Id": {"schema": {"type": "string"}}},
                            "content": {
                                "text/csv": {"schema": {"type": "string"}},
                                "application/json": {"schema": {"type": "object"}},
                            },
                        },
                        **_errors(400, 401, 403, 404, 429, 503),
                    },
                }
            },
        },
        "components": {
            "schemas": schemas,
            "securitySchemes": {
                "contextToken": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT (HS256 only, lifetime <= 900 s)",
                }
            },
        },
    }


def dumps(server_url: str = "http://127.0.0.1:8765") -> str:
    return json.dumps(document(server_url), indent=2, ensure_ascii=False) + "\n"
