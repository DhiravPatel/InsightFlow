"""IF-SYS-114-V05: the OpenAPI 3.1 document validates, and every live sidecar response matches
the schema the document declares for its operation and status (spec-driven contract test)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from insightflow.integrations.openapi import document
from insightflow.integrations.sidecar import create_app
from insightflow.integrations.tokens import sign_context_token
from tests.integration.sidecar.server import call, running, sse

pytest.importorskip("openapi_spec_validator")
SECRET = b"o" * 40


def test_document_is_valid_openapi_3_1() -> None:
    from openapi_spec_validator import validate
    from openapi_spec_validator.validation.validators import OpenAPIV31SpecValidator

    doc = document()
    validate(doc, cls=OpenAPIV31SpecValidator)
    ops = {op["operationId"] for path in doc["paths"].values() for op in path.values()}
    assert ops == {
        "health",
        "ask",
        "askStream",
        "explain",
        "suggestions",
        "howCalculated",
        "feedback",
        "exportAnswer",
        "listDashboards",
        "createDashboard",
        "personaDashboard",
        "viewDashboard",
        "deleteDashboard",
        "removeTile",
        "pinAnswer",
        "peerBenchmark",
    }


class Spec:
    """A minimal spec-driven client: operations are called by operationId, as a generated
    client would, and every response body is validated against the declared schema."""

    def __init__(self, base: str, token: str) -> None:
        self.doc = document(base)
        self.base, self.token = base, token
        self.registry = Registry().with_resource(
            "urn:spec", Resource.from_contents(self.doc, default_specification=DRAFT202012)
        )
        self.ops = {
            op["operationId"]: (method.upper(), path, op)
            for path, item in self.doc["paths"].items()
            for method, op in item.items()
        }

    def __call__(self, op_id: str, *, body: Any = None, params: dict[str, str] | None = None, query: str = "", headers: dict[str, str] | None = None) -> tuple[int, Any]:  # fmt: skip
        method, path, op = self.ops[op_id]
        for k, v in (params or {}).items():
            path = path.replace("{" + k + "}", v)
        token = None if op.get("security") == [] else self.token
        status, hdrs, out = call(
            self.base, method, path + query, token=token, body=body, headers=headers
        )
        resp = op["responses"].get(str(status))
        assert resp is not None, f"{op_id}: undeclared status {status}: {out}"
        ctype = hdrs["content-type"].split(";")[0]
        media = resp["content"].get(ctype)
        assert media is not None, f"{op_id}: undeclared content type {ctype}"
        if ctype == "application/json":
            schema = {"$ref": "urn:spec#" + media["schema"]["$ref"][1:]}
            errors = list(Draft202012Validator(schema, registry=self.registry).iter_errors(out))
            assert not errors, (
                f"{op_id} {status}: {errors[0].message} at {list(errors[0].absolute_path)}"
            )
        return status, out


@pytest.fixture(scope="module")
def spec(kit_env: Any) -> Iterator[tuple[Spec, Any]]:
    env = kit_env
    app = create_app(env.client, secrets=[SECRET], now=lambda: env.now)
    with running(app) as base:
        yield Spec(base, sign_context_token(env.principal("manager"), SECRET, ttl_s=900)), env


def test_every_operation_matches_its_declared_responses(spec: Any) -> None:
    s, _env = spec
    assert s("health") == (200, {"status": "ok", "contract_version": "2.0"})
    statuses = set()
    for q in ["net sales last month", "sales", "drop table orders", "How often should the cash drawer be counted?", "why did net sales change last month"]:  # fmt: skip
        status, out = s("ask", body={"question": q})
        assert status == 200
        statuses.add(out["status"])
    assert {"answered", "abstained"} <= statuses
    status, text = s("askStream", body={"question": "orders last month"})
    assert status == 200 and sse(text)[-1][0] == "done"
    assert s("explain", body={"question": "net sales last month"})[0] == 200
    assert s("suggestions", query="?prefix=net&limit=3")[0] == 200
    _st, ans = s("ask", body={"question": "covers last month"})
    rid = ans["request_id"]
    assert s("howCalculated", params={"request_id": rid})[0] == 200
    assert s("feedback", params={"request_id": rid}, body={"rating": "up"})[0] == 200
    # The kit policy grants no export: a declared 403 with the error schema (SEC2-10).
    status, err = s("exportAnswer", params={"request_id": rid})
    assert status == 403 and err["error"]["code"] == "IF-AUTH-EXPORT"
    # Dashboards (DB-01/02) and peers (OH-05), each response checked against its schema.
    status, made = s("createDashboard", body={"title": "Spec check"})
    assert status == 200
    did = made["dashboard_id"]
    status, pinned = s("pinAnswer", params={"request_id": rid}, body={"dashboard_id": did})
    assert status == 200 and pinned["dashboard_id"] == did
    status, view = s("viewDashboard", params={"dashboard_id": did})
    assert status == 200 and len(view["tiles"]) == 1 and view["tiles"][0]["status"] == "answered"
    assert s("listDashboards")[0] == 200
    status, persona = s("personaDashboard", body={})
    assert (
        status == 200
        and s("viewDashboard", params={"dashboard_id": persona["dashboard_id"]})[0] == 200
    )
    assert (
        s("removeTile", params={"dashboard_id": did, "tile_id": pinned["tile_id"]}, body={})[0]
        == 200
    )
    assert s("deleteDashboard", params={"dashboard_id": did}, body={})[0] == 200
    status, err = s("peerBenchmark", params={"metric_id": "net_sales"})  # not published in the kit
    assert status == 403 and err["error"]["code"] == "IF-AUTH-PEER"


def test_error_responses_match_the_error_schema(spec: Any) -> None:
    s, _env = spec
    assert s("ask", body={"question": ""})[0] == 400
    assert s("ask", body={"question": "x"}, headers={"origin": "https://x.invalid"})[0] == 403
    assert s("ask", body={"question": "x" * 70_000})[0] == 413
    assert s("howCalculated", params={"request_id": "0" * 32})[0] == 404
    assert s("feedback", params={"request_id": "0" * 32}, body={"rating": "up"})[0] == 404
    assert s("exportAnswer", params={"request_id": "0" * 32})[0] == 404
    assert s("viewDashboard", params={"dashboard_id": "nope"})[0] == 404
    assert s("createDashboard", body={"title": "x", "owner": "someone"})[0] == 400  # strict body
    bad = Spec(s.base, "a.b.c")
    assert bad("ask", body={"question": "x"})[0] == 401


def test_committed_copy_is_current() -> None:
    from pathlib import Path

    from insightflow.integrations.openapi import dumps

    path = Path(__file__).resolve().parents[3] / "packages" / "sdk-ts" / "contract" / "openapi.json"
    assert path.read_text(encoding="utf-8") == dumps()
    json.loads(dumps())
