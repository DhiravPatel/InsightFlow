"""Co-located sidecar (Topology T2, VIII.4; XIII.3; ADR-048).

A small ASGI app (Starlette, the ``[server]`` extra) that exposes the same response contract
as the embedded library (T2 = T1, contract tests run against both). It is meant for non-
Python backends: the host authenticates its user, signs the identity into a short-lived
context token (:mod:`insightflow.integrations.tokens`) and calls the sidecar over loopback or
a Unix socket. The sidecar is never exposed to browsers:

* it binds only to loopback addresses or a Unix socket (:func:`check_bind`);
* any request that carries an ``Origin`` header (sent by browsers) is refused;
* identity comes only from the bearer token; request bodies cannot carry identity fields.

Routes (all JSON, ``/v1`` prefix)::

    GET  /v1/health                         liveness + contract version (no token needed)
    POST /v1/ask                            {"question", "conversation_id"?, "source_id"?}
    POST /v1/ask/stream                     same body; text/event-stream (IX.11 order)
    POST /v1/explain                        {"question"}
    GET  /v1/suggestions?prefix=&limit=     UI-01 suggestions
    GET  /v1/answers/{request_id}/how       UI-01 "how calculated"
    POST /v1/answers/{request_id}/feedback  {"rating": "up"|"down", "reason"?, "comment"?}
    GET  /v1/answers/{request_id}/export    ?format=csv|json; needs a ``can_export`` grant
    GET  /v1/dashboards                     dashboards the principal may open (DB-01)
    POST /v1/dashboards                     {"title", "shared_roles"?}
    POST /v1/dashboards/persona             build "my area" from the persona KPI set (DB-02)
    GET  /v1/dashboards/{id}                every tile re-run under the caller's policy
    POST /v1/dashboards/{id}/delete         owner only
    POST /v1/dashboards/{id}/tiles/{t}/delete
    POST /v1/answers/{request_id}/pin       {"dashboard_id"?, "title"?}
    GET  /v1/peers/{metric_id}?period=      anonymized peer benchmark (OH-05)
    GET  /v1/metrics                        Prometheus text (only with
                                            ``observability.metrics_endpoint: true``)

``kill -HUP <pid>`` re-reads the config and connector credentials (ZC-OPS-05); on any error
the old config stays active and the error is logged.

Errors are ``{"error": {"code", "message"}}`` with the InsightFlow error code; messages are
the user-safe ``detail`` only.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import datetime
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.api.response import CONTRACT_VERSION
from insightflow.context.user_context import UserContext
from insightflow.errors import AuthError, InsightFlowError, RequestError, RuntimeStateError
from insightflow.integrations.tokens import AUDIENCE, verify_context_token
from insightflow.integrations.web import status_for as _status_for

log = logging.getLogger("insightflow.sidecar")

MAX_BODY_BYTES = 64 * 1024
MAX_QUESTION_CHARS = 2000
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_REQUEST_ID = re.compile(r"^[0-9a-f]{32}$")
_ASK_KEYS = {"question", "conversation_id", "source_id"}
_FEEDBACK_KEYS = {"rating", "reason", "comment"}


class SidecarBindError(InsightFlowError):
    code = "IF-SIDECAR-BIND"


def check_bind(host: str | None, uds: str | None) -> None:
    """Refuse any listen address other than loopback or a Unix socket (T2, XIII.3)."""
    if uds:
        return
    if host is None:
        raise SidecarBindError("a loopback host or a Unix socket path is required")
    if host == "localhost":
        return
    try:
        ok = ipaddress.ip_address(host).is_loopback
    except ValueError:
        ok = False
    if not ok:
        raise SidecarBindError(
            f"refusing to bind the sidecar to {host!r}: only loopback addresses or a Unix "
            "socket are allowed (the sidecar must never be reachable from browsers)"
        )


def create_app(
    client: InsightFlow,
    *,
    secrets: Sequence[bytes],
    audience: str = AUDIENCE,
    source_id: str | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
    clock: Callable[[], float] | None = None,
    now: Callable[[], datetime] | None = None,
) -> Any:
    """Build the Starlette app around an *opened* client. Requires the ``[server]`` extra.

    ``clock`` (token time) and ``now`` (question time) exist for tests and replays; both
    default to the system clock."""
    from starlette.applications import Starlette
    from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response, StreamingResponse
    from starlette.routing import Route

    if not secrets:
        raise AuthError("no sidecar secret configured", code="IF-AUTH-NO-SECRET")
    keys = tuple(secrets)

    def at() -> datetime | None:
        return now() if now is not None else None

    def error(code: str, message: str, status: int | None = None) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": code, "message": message}}, status_code=status or _status_for(code)
        )

    def correlation(request: Request) -> str:
        cid = request.headers.get("x-correlation-id", "")
        return cid if _ID.match(cid) else uuid.uuid4().hex

    def identity(request: Request) -> UserContext:
        if "origin" in request.headers:
            raise AuthError(
                "browser requests are not accepted; call the sidecar from your backend",
                code="IF-AUTH-BROWSER",
            )
        auth = request.headers.get("authorization", "")
        scheme, _, token = auth.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise AuthError("a bearer context token is required", code="IF-AUTH-TOKEN-MISSING")
        return verify_context_token(
            token.strip(), keys, audience=audience, now=clock() if clock else None
        )

    async def body(request: Request, allowed: set[str]) -> dict[str, Any]:
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            raise RequestError("content-type must be application/json")
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > max_body_bytes):
            raise RequestError("request body is too large", code="IF-REQUEST-TOO-LARGE")
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > max_body_bytes:
                raise RequestError("request body is too large", code="IF-REQUEST-TOO-LARGE")
        try:
            doc = json.loads(raw or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise RequestError("request body is not valid JSON") from None
        if not isinstance(doc, dict):
            raise RequestError("request body must be a JSON object")
        extra = set(doc) - allowed
        if extra:  # identity can never come from the body (SEC2-01)
            raise RequestError(f"unknown field(s): {', '.join(sorted(extra))}")
        return doc

    def question_of(doc: dict[str, Any]) -> tuple[str, str | None, str | None]:
        q = doc.get("question")
        if not isinstance(q, str) or not q.strip():
            raise RequestError("question is required")
        if len(q) > MAX_QUESTION_CHARS:
            raise RequestError(f"question is longer than {MAX_QUESTION_CHARS} characters")
        conv, src = doc.get("conversation_id"), doc.get("source_id")
        for name, v in (("conversation_id", conv), ("source_id", src)):
            if v is not None and (not isinstance(v, str) or not _ID.match(v)):
                raise RequestError(f"{name} is invalid")
        return q, conv, src or source_id

    def guarded(
        handler: Callable[[Request, UserContext], Any],
    ) -> Callable[[Request], Any]:
        async def endpoint(request: Request) -> Response:
            cid = correlation(request)
            try:
                ctx = identity(request)
                resp: Response = await handler(request, ctx)
            except InsightFlowError as exc:
                if _status_for(exc.code) >= 500:
                    log.warning(
                        "sidecar.error",
                        extra={"event": "sidecar.error", "error_code": exc.code, "cid": cid},
                    )
                resp = error(exc.code, exc.detail)
            except Exception as exc:  # never leak internals
                log.warning(
                    "sidecar.internal_error",
                    extra={
                        "event": "sidecar.internal_error",
                        "error_code": type(exc).__name__,
                        "cid": cid,
                    },
                )
                resp = error("IF-INTERNAL", "internal error", 500)
            resp.headers["x-correlation-id"] = cid
            resp.headers["cache-control"] = "no-store"
            return resp

        return endpoint

    def dump(resp: Any) -> Any:
        return resp.model_dump(mode="json")

    async def health(_request: Request) -> Response:
        state = client.state.name.lower()
        return JSONResponse(
            {"status": "ok" if state == "open" else state, "contract_version": CONTRACT_VERSION},
            status_code=200 if state == "open" else 503,
            headers={"cache-control": "no-store"},
        )

    async def ask(request: Request, ctx: UserContext) -> Response:
        q, conv, src = question_of(await body(request, _ASK_KEYS))
        resp = await run_in_threadpool(
            client.ask, q, ctx, source_id=src, conversation_id=conv, now=at()
        )
        return JSONResponse(dump(resp))

    async def ask_stream(request: Request, ctx: UserContext) -> Response:
        q, conv, src = question_of(await body(request, _ASK_KEYS))
        if client.state.name.lower() != "open":
            raise RuntimeStateError("client is not open")

        async def events() -> AsyncIterator[bytes]:
            stream = client.ask_stream(q, ctx, source_id=src, conversation_id=conv, now=at())
            try:
                async for item in iterate_in_threadpool(stream):
                    name = item.get("event", "message")
                    data = (
                        {"response": dump(item["response"])}
                        if name == "done"
                        else {k: v for k, v in item.items() if k != "event"}
                    )
                    payload = json.dumps(data, default=str, separators=(",", ":"))
                    yield f"event: {name}\ndata: {payload}\n\n".encode()
            except InsightFlowError as exc:
                payload = json.dumps({"code": exc.code, "message": exc.detail})
                yield f"event: error\ndata: {payload}\n\n".encode()
            except Exception as exc:
                log.warning(
                    "sidecar.stream_error",
                    extra={"event": "sidecar.stream_error", "error_code": type(exc).__name__},
                )
                payload = json.dumps({"code": "IF-INTERNAL", "message": "internal error"})
                yield f"event: error\ndata: {payload}\n\n".encode()

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"x-accel-buffering": "no"},
        )

    async def explain(request: Request, ctx: UserContext) -> Response:
        q, _conv, _src = question_of(await body(request, _ASK_KEYS))
        out = await run_in_threadpool(client.explain, q, ctx, now=at())
        return JSONResponse(json.loads(json.dumps(out, default=str)))

    async def suggestions(request: Request, ctx: UserContext) -> Response:
        prefix = request.query_params.get("prefix", "")
        raw_limit = request.query_params.get("limit", "8")
        if not raw_limit.isdigit():
            raise RequestError("limit must be an integer")
        out = await run_in_threadpool(
            client.suggestions, ctx, prefix=prefix, limit=int(raw_limit), now=at()
        )
        return JSONResponse({"suggestions": out})

    def request_id_of(request: Request) -> str:
        rid = str(request.path_params["request_id"])
        if not _REQUEST_ID.match(rid):
            raise RequestError("unknown request_id", code="IF-REQUEST-UNKNOWN")
        return rid

    async def how(request: Request, ctx: UserContext) -> Response:
        rid = request_id_of(request)
        out = await run_in_threadpool(client.how_calculated, ctx, rid)
        if out is None:
            raise RequestError("unknown request_id", code="IF-REQUEST-UNKNOWN")
        return JSONResponse(out)

    async def feedback(request: Request, ctx: UserContext) -> Response:
        rid = request_id_of(request)
        doc = await body(request, _FEEDBACK_KEYS)
        rating, reason, comment = doc.get("rating"), doc.get("reason"), doc.get("comment", "")
        if not isinstance(rating, str) or not isinstance(comment, str):
            raise RequestError("rating and comment must be strings")
        if reason is not None and not isinstance(reason, str):
            raise RequestError("reason must be a string")
        await run_in_threadpool(
            client.record_feedback, ctx, rid, rating, reason=reason, comment=comment
        )
        return JSONResponse({"recorded": True})

    async def export(request: Request, ctx: UserContext) -> Response:
        from insightflow.integrations.web import export_response

        out = await run_in_threadpool(
            export_response,
            client,
            ctx,
            request_id_of(request),
            request.query_params.get("format", "csv"),
        )
        assert isinstance(out.body, bytes)
        return Response(out.body, status_code=out.status, headers=out.headers)

    async def dashboards_route(request: Request, ctx: UserContext) -> Response:
        from insightflow.integrations.web import dashboard_call

        raw = await request.body() if request.method == "POST" else b""
        if request.method == "POST":
            if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
                raise RequestError("content-type must be application/json")
            if len(raw) > max_body_bytes:
                raise RequestError("request body is too large", code="IF-REQUEST-TOO-LARGE")
        path = "/" + request.url.path.removeprefix("/v1/").rstrip("/")
        out = await run_in_threadpool(
            dashboard_call, client, ctx, request.method, path, dict(request.query_params), raw,
            strict=True, now=at(),
        )  # fmt: skip
        if out is None:
            raise RequestError("not found", code="IF-REQUEST-UNKNOWN")
        return JSONResponse(out)

    async def metrics(request: Request) -> Response:
        if "origin" in request.headers:  # scrapers are backends, never browsers
            return error("IF-AUTH-BROWSER", "browser requests are not accepted", 403)
        return Response(
            client.metrics.render(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
            headers={"cache-control": "no-store"},
        )

    routes = [
        Route("/v1/health", health, methods=["GET"]),
        Route("/v1/ask", guarded(ask), methods=["POST"]),
        Route("/v1/ask/stream", guarded(ask_stream), methods=["POST"]),
        Route("/v1/explain", guarded(explain), methods=["POST"]),
        Route("/v1/suggestions", guarded(suggestions), methods=["GET"]),
        Route("/v1/answers/{request_id}/how", guarded(how), methods=["GET"]),
        Route("/v1/answers/{request_id}/feedback", guarded(feedback), methods=["POST"]),
        Route("/v1/answers/{request_id}/export", guarded(export), methods=["GET"]),
        Route("/v1/answers/{request_id}/pin", guarded(dashboards_route), methods=["POST"]),
        Route("/v1/dashboards", guarded(dashboards_route), methods=["GET", "POST"]),
        Route("/v1/dashboards/{rest:path}", guarded(dashboards_route), methods=["GET", "POST"]),
        Route("/v1/peers/{metric_id}", guarded(dashboards_route), methods=["GET"]),
    ]
    if client.config.config.observability.metrics_endpoint:
        routes.append(Route("/v1/metrics", metrics, methods=["GET"]))
    return Starlette(routes=routes)


def install_sighup(client: InsightFlow) -> bool:
    """ZC-OPS-05: reload config and credentials on SIGHUP (POSIX, main thread only).

    The reload runs on a worker thread so the signal handler returns at once; in-flight
    requests finish on the old connectors. Returns ``False`` where SIGHUP does not exist."""
    import signal
    import threading

    if not hasattr(signal, "SIGHUP") or threading.current_thread() is not threading.main_thread():
        return False

    def reload() -> None:
        try:
            client.reload_secrets()
            log.info("sidecar.reloaded", extra={"event": "sidecar.reloaded"})
        except Exception as exc:  # keep serving on the old config
            code = getattr(exc, "code", type(exc).__name__)
            log.warning(
                "sidecar.reload_failed",
                extra={"event": "sidecar.reload_failed", "error_code": code},
            )
            if client.alerts is not None:
                client.alerts.emit(
                    "config.reload_failed",
                    "warning",
                    "SIGHUP reload failed; the previous config stays active",
                    {"code": code},
                )

    signal.signal(signal.SIGHUP, lambda _sig, _frame: threading.Thread(target=reload).start())
    return True


def secrets_from_env(environ: dict[str, str] | None = None) -> list[bytes]:
    """``IF_SIDECAR_SECRET`` (required) and ``IF_SIDECAR_SECRET_PREVIOUS`` (rotation)."""
    import os

    env = environ if environ is not None else dict(os.environ)
    names = ("IF_SIDECAR_SECRET", "IF_SIDECAR_SECRET_PREVIOUS")
    out = [env[k].encode() for k in names if env.get(k)]
    if not out:
        raise AuthError("IF_SIDECAR_SECRET is not set", code="IF-AUTH-NO-SECRET")
    return out


def serve(
    client: InsightFlow,
    *,
    host: str | None = "127.0.0.1",
    port: int = 8765,
    uds: str | None = None,
    secrets: Sequence[bytes],
    source_id: str | None = None,
) -> None:  # pragma: no cover - exercised by the CLI and the contract test process
    import uvicorn

    check_bind(host, uds)
    app = create_app(client, secrets=secrets, source_id=source_id)
    install_sighup(client)
    config = uvicorn.Config(
        app,
        host=host or "127.0.0.1",
        port=port,
        uds=uds,
        log_level="warning",
        access_log=False,
        server_header=False,
        proxy_headers=False,
    )
    uvicorn.Server(config).run()
