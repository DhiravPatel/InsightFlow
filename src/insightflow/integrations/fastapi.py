"""FastAPI / Starlette adapter (XIII.3): mount ``<InsightAsk>``'s routes in a host app.

    from insightflow.integrations.fastapi import router
    app.include_router(router(client, get_user_context=session_user), prefix="/insights")

``get_user_context(request)`` receives the Starlette ``Request`` and returns the host's
:class:`UserContext` (or ``None`` when not signed in). Behaviour is defined once in
:class:`insightflow.integrations.web.AskEndpoint`; requires the ``[server]`` extra.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext
from insightflow.integrations.web import AskEndpoint, WebRequest


def router(
    client: InsightFlow,
    get_user_context: Callable[[Any], UserContext | None],
    *,
    allowed_origins: Sequence[str] = (),
    max_body_bytes: int | None = None,
    source_id: str | None = None,
    now: Callable[[], datetime] | None = None,
) -> Any:
    from fastapi import APIRouter
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import Request
    from starlette.responses import Response, StreamingResponse

    kw: dict[str, Any] = {"allowed_origins": allowed_origins, "source_id": source_id, "now": now}
    if max_body_bytes is not None:
        kw["max_body_bytes"] = max_body_bytes
    endpoint = AskEndpoint(client, get_user_context, **kw)
    cap = endpoint.max_body_bytes

    async def handle(request: Request, path: str) -> Response:
        body = bytearray()
        if request.method == "POST":
            async for chunk in request.stream():
                body += chunk
                if len(body) > cap:  # stop reading; AskEndpoint answers 413
                    break
        req = WebRequest(
            method=request.method,
            path="/" + path,
            query=dict(request.query_params),
            headers={k.lower(): v for k, v in request.headers.items()},
            body=bytes(body),
            origin=f"{request.url.scheme}://{request.url.netloc}",
        )
        out = await run_in_threadpool(endpoint.handle, req, request)
        if out.streaming:
            return StreamingResponse(out.body, status_code=out.status, headers=out.headers)  # type: ignore[arg-type]
        assert isinstance(out.body, bytes)
        return Response(out.body, status_code=out.status, headers=out.headers)

    # Annotations are strings under ``from __future__ import annotations`` and these types are
    # imported locally, so give FastAPI the real classes for dependency injection.
    handle.__annotations__ = {"request": Request, "path": str, "return": Response}
    r = APIRouter()
    r.add_api_route(
        "/{path:path}",
        handle,
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    return r
