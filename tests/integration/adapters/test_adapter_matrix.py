"""Adapter matrix (IF-SYS-114-V03, XIII.3): FastAPI, Flask, Django and the Node handler expose
the same browser routes with the same answers (equal to the embedded library, T1), statuses,
error codes and protections."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from insightflow import UserContext
from tests.integration.adapters.hosts import HOSTS
from tests.integration.sidecar.server import call, sse
from tests.integration.sidecar.test_sidecar import normalize

pytest.importorskip("flask")
pytest.importorskip("django")
pytest.importorskip("fastapi")

CASES = [
    ("manager", "net sales last month"),
    ("frontline", "net sales by outlet last month"),
    ("vp", "top 3 outlets by orders last month"),
    ("frontline", "How often should the cash drawer be counted?"),
    ("manager", "why did net sales change last month"),
    ("analyst", "sales"),
    ("analyst", "drop table orders"),
    ("intern", "sales"),
]


@pytest.fixture(scope="module", params=sorted(HOSTS))
def host(request: pytest.FixtureRequest, kit_env: Any) -> Iterator[tuple[str, Any, str]]:
    env = kit_env
    users: dict[str, UserContext] = {
        p: env.principal(p) for p in ("frontline", "manager", "vp", "analyst")
    }
    users["intern"] = UserContext(
        tenant_id=env.certifier().tenant_id, user_id="intern", roles=("x",)
    )
    try:
        cm = HOSTS[request.param](env.client, users, lambda: env.now)
        base = cm.__enter__()
    except FileNotFoundError as exc:
        pytest.skip(str(exc))
    try:
        yield request.param, env, base
    finally:
        cm.__exit__(None, None, None)


def ask(base: str, session: str | None, body: Any, path: str = "/insights/ask", **kw: Any) -> Any:
    headers = {"x-test-session": session} if session else {}
    headers.update(kw.pop("headers", {}))
    return call(base, "POST", path, body=body, headers=headers, **kw)


def principal(env: Any, persona: str) -> UserContext:
    if persona == "intern":
        return UserContext(tenant_id=env.certifier().tenant_id, user_id="intern", roles=("x",))
    return env.principal(persona)  # type: ignore[no-any-return]


@pytest.mark.parametrize(("persona", "question"), CASES)
def test_answers_equal_the_embedded_library(host: Any, persona: str, question: str) -> None:
    _name, env, base = host
    ctx = principal(env, persona)
    env.client.ask(question, ctx, now=env.now)  # warm the cache so both sides take one route
    status, headers, body = ask(base, persona, {"question": question})
    assert status == 200, body
    assert headers["cache-control"] == "no-store" and headers["x-content-type-options"] == "nosniff"
    local = env.client.ask(question, ctx, now=env.now).model_dump(mode="json")
    assert normalize(body) == normalize(local)


def test_identity_only_from_the_session(host: Any) -> None:
    _name, env, base = host
    fl = env.principal("frontline")
    evil = {"question": "net sales by outlet last month", "tenant_id": "other", "roles": ["governance"], "user_context": {"user_id": "ceo"}}  # fmt: skip
    status, _h, body = ask(base, "frontline", evil)
    assert status == 200
    local = env.client.ask("net sales by outlet last month", fl, now=env.now).model_dump(
        mode="json"
    )
    assert normalize(body) == normalize(local)  # still the frontline answer, one outlet


@pytest.mark.parametrize(
    ("kw", "status", "code"),
    [
        ({"session": None}, 401, "IF-AUTH-TOKEN-MISSING"),
        ({"headers": {"origin": "https://evil.example.invalid"}}, 403, "IF-AUTH-ORIGIN"),
        ({"raw": b"question=sales", "headers": {"content-type": "application/x-www-form-urlencoded"}}, 415, "IF-REQUEST-MEDIA"),
        ({"raw": b'{"question": "' + b"a" * 20_000 + b'"}', "headers": {"content-type": "application/json"}}, 413, "IF-REQUEST-TOO-LARGE"),
        ({"raw": b"[1]", "headers": {"content-type": "application/json"}}, 400, "IF-REQUEST-INVALID"),
        ({"raw": b'{"question": ""}', "headers": {"content-type": "application/json"}}, 400, "IF-REQUEST-INVALID"),
    ],
)  # fmt: skip
def test_protections(host: Any, kw: dict[str, Any], status: int, code: str) -> None:
    _name, _env, base = host
    kw = dict(kw)  # parametrize values are shared across hosts
    session = kw.pop("session", "vp")
    body = None if "raw" in kw else {"question": "sales"}
    s, _h, out = ask(base, session, body, **kw)
    assert (s, out["error"]["code"]) == (status, code)


def test_same_origin_post_is_allowed(host: Any) -> None:
    _name, _env, base = host
    s, _h, _b = ask(base, "vp", {"question": "orders last month"}, headers={"origin": base})
    assert s == 200


def test_stream(host: Any) -> None:
    _name, _env, base = host
    s, headers, text = ask(
        base, "manager", {"question": "orders by outlet last month"}, path="/insights/ask/stream"
    )
    assert s == 200 and headers["content-type"].startswith("text/event-stream")
    events = sse(text)
    assert events[0][0] == "accepted" and events[-1][0] == "done"
    assert events[-1][1]["response"]["contract_version"] == "2.0"


def test_suggestions_how_feedback_and_ownership(host: Any) -> None:
    name, env, base = host
    mgr = env.principal("manager")
    s, _h, out = call(
        base,
        "GET",
        "/insights/suggestions?prefix=net&limit=4",
        headers={"x-test-session": "manager"},
    )
    assert s == 200 and out["suggestions"] == env.client.suggestions(
        mgr, prefix="net", limit=4, now=env.now
    )
    _s, _h, ans = ask(base, "manager", {"question": "covers last month"})
    rid = ans["request_id"]
    s, _h, how = call(
        base, "GET", f"/insights/answers/{rid}/how", headers={"x-test-session": "manager"}
    )
    assert s == 200 and how["steps"][0].startswith("A. Calculate Covers")
    s, _h, err = call(base, "GET", f"/insights/answers/{rid}/how", headers={"x-test-session": "vp"})
    assert (s, err["error"]["code"]) == (404, "IF-REQUEST-UNKNOWN")
    s, _h, fb = ask(base, "manager", {"rating": "down", "reason": "slow", "comment": f"via {name}", "user_id": "x"}, path=f"/insights/answers/{rid}/feedback")  # fmt: skip
    assert (s, fb) == (200, {"recorded": True})
    rows = [f for f in env.client.feedback(env.certifier()) if f["request_id"] == rid]
    assert rows and rows[0]["comment"] == f"via {name}" and rows[0]["user_id"] == mgr.user_id


def test_unknown_routes(host: Any) -> None:
    _name, _env, base = host
    s, _h, out = call(base, "GET", "/insights/explain", headers={"x-test-session": "vp"})
    assert (s, out["error"]["code"]) == (404, "IF-REQUEST-UNKNOWN")
    s, _h, out = call(base, "DELETE", "/insights/ask", headers={"x-test-session": "vp"})
    assert s == 405 and out["error"]["code"] == "IF-REQUEST-METHOD"


def test_error_bodies_are_json(host: Any) -> None:
    _name, _env, base = host
    s, headers, out = ask(base, None, {"question": "x"})
    assert s == 401 and headers["content-type"].startswith("application/json")
    assert set(out) == {"error"} and set(out["error"]) == {"code", "message"}
    json.dumps(out)
