"""Sidecar mode (T2): same response contract as the embedded library (T1), identity only from
a signed context token, loopback only, never reachable from a browser (ADR-048)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from insightflow import UserContext
from insightflow.integrations.sidecar import (
    SidecarBindError,
    check_bind,
    create_app,
    secrets_from_env,
)
from insightflow.integrations.tokens import sign_context_token
from tests.integration.sidecar.server import call, running, sse

pytest.importorskip("starlette")
pytest.importorskip("uvicorn")

SECRET = b"s" * 48


def normalize(resp: dict[str, Any]) -> dict[str, Any]:
    out = dict(resp)
    out.pop("request_id")
    prov = dict(out["provenance"])
    for k in ("request_id", "timings_ms"):
        prov.pop(k, None)
    out["provenance"] = prov
    return out


@pytest.fixture(scope="module")
def sidecar(kit_env: Any) -> Iterator[tuple[Any, str]]:
    env = kit_env
    app = create_app(env.client, secrets=[SECRET], now=lambda: env.now)
    with running(app) as base:
        yield env, base


def tok(ctx: UserContext, **kw: Any) -> str:
    return sign_context_token(ctx, SECRET, **kw)


CASES = [
    ("manager", "net sales last month"),
    ("frontline", "net sales by outlet last month"),
    ("vp", "top 3 outlets by orders last month"),
    ("founder", "how many orders yesterday"),
    ("frontline", "How often should the cash drawer be counted?"),
    ("manager", "What is the food cost limit in the kitchen SOP?"),
    ("manager", "why did net sales change last month"),
    ("vp", "sales"),
    ("analyst", "sales"),
    ("analyst", "drop table orders"),
]


@pytest.mark.parametrize(("persona", "question"), CASES)
def test_t2_contract_equals_t1(sidecar: Any, persona: str, question: str) -> None:
    env, base = sidecar
    ctx = env.principal(persona)
    env.client.ask(question, ctx, now=env.now)  # warm the cache so both calls below agree
    status, headers, body = call(
        base, "POST", "/v1/ask", token=tok(ctx), body={"question": question}
    )
    assert status == 200, body
    assert headers["cache-control"] == "no-store" and headers["x-correlation-id"]
    local = env.client.ask(question, ctx, now=env.now).model_dump(mode="json")
    assert body["contract_version"] == "2.0"
    assert normalize(body) == normalize(local)


def test_cases_cover_every_route_family(sidecar: Any) -> None:
    env, _base = sidecar
    seen = {
        (r.route if r.route != "cache" else "semantic", r.status)
        for r in (env.client.ask(q, env.principal(p), now=env.now) for p, q in CASES)
    }
    for want in [("semantic", "answered"), ("rag", "answered"), ("agentic", "answered"),
                 ("clarify", "needs_clarification"), ("abstain", "abstained")]:  # fmt: skip
        assert want in seen, (want, seen)


def test_denied_principal_gets_the_same_denial(sidecar: Any) -> None:
    env, base = sidecar
    nobody = UserContext(tenant_id=env.certifier().tenant_id, user_id="intern", roles=("x",))
    _s, _h, body = call(base, "POST", "/v1/ask", token=tok(nobody), body={"question": "sales"})
    local = env.client.ask("sales", nobody, now=env.now).model_dump(mode="json")
    assert body["status"] == "denied" and normalize(body) == normalize(local)


def test_conversation_follow_up(sidecar: Any) -> None:
    env, base = sidecar
    t = tok(env.principal("vp"))
    first = call(base, "POST", "/v1/ask", token=t, body={"question": "net sales last month", "conversation_id": "c-1"})  # fmt: skip
    second = call(base, "POST", "/v1/ask", token=t, body={"question": "and by outlet?", "conversation_id": "c-1"})  # fmt: skip
    assert first[0] == second[0] == 200
    assert second[2]["status"] == "answered" and second[2]["data"]["columns"][0] == "outlet"


def test_stream_event_order_and_done_contract(sidecar: Any) -> None:
    env, base = sidecar
    ctx = env.principal("manager")
    status, headers, text = call(
        base,
        "POST",
        "/v1/ask/stream",
        token=tok(ctx),
        body={"question": "orders by outlet last week"},
    )
    assert status == 200 and headers["content-type"].startswith("text/event-stream")
    events = sse(text)
    names = [n for n, _ in events]
    assert names[0] == "accepted" and names[-1] == "done"
    assert names.index("understanding") < names.index("route") < names.index("done")
    done = events[-1][1]["response"]
    assert done["status"] == "answered" and done["contract_version"] == "2.0"


@pytest.mark.parametrize(
    ("headers", "code", "status"),
    [
        ({}, "IF-AUTH-TOKEN-MISSING", 401),
        ({"authorization": "Basic abc"}, "IF-AUTH-TOKEN-MISSING", 401),
        ({"authorization": "Bearer not.a.token"}, "IF-AUTH-TOKEN-MALFORMED", 401),
    ],
)
def test_token_required(sidecar: Any, headers: dict[str, str], code: str, status: int) -> None:
    _env, base = sidecar
    s, _h, body = call(base, "POST", "/v1/ask", body={"question": "sales"}, headers=headers)
    assert (s, body["error"]["code"]) == (status, code)


def test_wrong_secret_expired_and_foreign_audience(sidecar: Any) -> None:
    env, base = sidecar
    ctx = env.principal("vp")
    bad = sign_context_token(ctx, b"z" * 32)
    old = tok(ctx, now=time.time() - 3600)
    aud = tok(ctx, audience="other-service")
    codes = [call(base, "POST", "/v1/ask", token=t, body={"question": "sales"})[2]["error"]["code"] for t in (bad, old, aud)]  # fmt: skip
    assert codes == ["IF-AUTH-TOKEN-SIGNATURE", "IF-AUTH-TOKEN-EXPIRED", "IF-AUTH-TOKEN-AUDIENCE"]


def test_browser_requests_refused(sidecar: Any) -> None:
    env, base = sidecar
    s, _h, body = call(
        base,
        "POST",
        "/v1/ask",
        token=tok(env.principal("vp")),
        body={"question": "sales"},
        headers={"origin": "https://app.example.invalid"},
    )
    assert (s, body["error"]["code"]) == (403, "IF-AUTH-BROWSER")


@pytest.mark.parametrize(
    "body",
    [
        {"question": "sales", "tenant_id": "other"},
        {"question": "sales", "roles": ["governance"]},
        {"question": "sales", "user_context": {"user_id": "ceo"}},
    ],
)
def test_identity_cannot_come_from_the_body(sidecar: Any, body: dict[str, Any]) -> None:
    env, base = sidecar
    s, _h, out = call(base, "POST", "/v1/ask", token=tok(env.principal("frontline")), body=body)
    assert (s, out["error"]["code"]) == (400, "IF-REQUEST-INVALID")


@pytest.mark.parametrize(
    ("raw", "ctype", "status", "code"),
    [
        (b'{"question": ', "application/json", 400, "IF-REQUEST-INVALID"),
        (b'["sales"]', "application/json", 400, "IF-REQUEST-INVALID"),
        (b'{"question": ""}', "application/json", 400, "IF-REQUEST-INVALID"),
        (b'{"question": 5}', "application/json", 400, "IF-REQUEST-INVALID"),
        (b"question=sales", "application/x-www-form-urlencoded", 400, "IF-REQUEST-INVALID"),
        (b'{"question": "' + b"a" * 2001 + b'"}', "application/json", 400, "IF-REQUEST-INVALID"),
        (b'{"question": "' + b"a" * 70_000 + b'"}', "application/json", 413, "IF-REQUEST-TOO-LARGE"),
        (b'{"question": "x", "conversation_id": "bad id!"}', "application/json", 400, "IF-REQUEST-INVALID"),
    ],
)  # fmt: skip
def test_request_validation(sidecar: Any, raw: bytes, ctype: str, status: int, code: str) -> None:
    env, base = sidecar
    s, _h, out = call(
        base,
        "POST",
        "/v1/ask",
        token=tok(env.principal("vp")),
        raw=raw,
        headers={"content-type": ctype},
    )
    assert (s, out["error"]["code"]) == (status, code)


def test_suggestions_how_and_feedback(sidecar: Any) -> None:
    env, base = sidecar
    mgr, vp = env.principal("manager"), env.principal("vp")
    s, _h, out = call(base, "GET", "/v1/suggestions?prefix=net&limit=5", token=tok(mgr))
    assert s == 200 and out["suggestions"] == env.client.suggestions(mgr, prefix="net", limit=5, now=env.now)  # fmt: skip
    assert call(base, "GET", "/v1/suggestions?limit=abc", token=tok(mgr))[0] == 400
    _s, _h, ans = call(
        base, "POST", "/v1/ask", token=tok(mgr), body={"question": "covers last month"}
    )
    rid = ans["request_id"]
    s, _h, how = call(base, "GET", f"/v1/answers/{rid}/how", token=tok(mgr))
    assert s == 200 and how["steps"][0].startswith("A. Calculate Covers")
    s, _h, err = call(base, "GET", f"/v1/answers/{rid}/how", token=tok(vp))
    assert (s, err["error"]["code"]) == (404, "IF-REQUEST-UNKNOWN")  # owner only
    assert call(base, "GET", "/v1/answers/nothex/how", token=tok(mgr))[0] == 404
    s, _h, fb = call(base, "POST", f"/v1/answers/{rid}/feedback", token=tok(mgr), body={"rating": "down", "reason": "wrong_period"})  # fmt: skip
    assert (s, fb) == (200, {"recorded": True})
    s, _h, fb = call(base, "POST", f"/v1/answers/{rid}/feedback", token=tok(mgr), body={"rating": "meh"})  # fmt: skip
    assert s == 400
    s, _h, fb = call(base, "POST", f"/v1/answers/{rid}/feedback", token=tok(vp), body={"rating": "up"})  # fmt: skip
    assert s == 404


def test_explain_and_health(sidecar: Any) -> None:
    env, base = sidecar
    s, _h, out = call(base, "GET", "/v1/health")
    assert (s, out) == (200, {"status": "ok", "contract_version": "2.0"})
    s, _h, out = call(base, "POST", "/v1/explain", token=tok(env.principal("analyst")), body={"question": "net sales last month"})  # fmt: skip
    assert s == 200 and out["route"] in ("semantic", "cache", "verified_query")


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost", "127.0.0.2"])
def test_bind_loopback_allowed(host: str) -> None:
    check_bind(host, None)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "10.0.0.5", "192.168.1.2", "example.com", None])
def test_bind_non_loopback_refused(host: str | None) -> None:
    with pytest.raises(SidecarBindError):
        check_bind(host, None)


def test_bind_unix_socket_allowed() -> None:
    check_bind(None, "/tmp/insightflow.sock")


def test_secrets_from_env() -> None:
    assert secrets_from_env({"IF_SIDECAR_SECRET": "a" * 32}) == [b"a" * 32]
    assert len(secrets_from_env({"IF_SIDECAR_SECRET": "a" * 32, "IF_SIDECAR_SECRET_PREVIOUS": "b" * 32})) == 2  # fmt: skip
    with pytest.raises(Exception, match="IF_SIDECAR_SECRET"):
        secrets_from_env({})
