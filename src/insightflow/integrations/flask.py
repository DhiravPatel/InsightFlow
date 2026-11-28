"""Flask adapter (XIII.3): a Blueprint with ``<InsightAsk>``'s routes.

    from insightflow.integrations.flask import blueprint
    app.register_blueprint(blueprint(client, get_user_context=session_user), url_prefix="/insights")

``get_user_context(request)`` receives ``flask.request`` and returns the host's
:class:`UserContext` (or ``None``). Requires the ``[flask]`` extra.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext
from insightflow.integrations.web import AskEndpoint, WebRequest


def blueprint(
    client: InsightFlow,
    get_user_context: Callable[[Any], UserContext | None],
    *,
    name: str = "insightflow",
    allowed_origins: Sequence[str] = (),
    max_body_bytes: int | None = None,
    source_id: str | None = None,
    now: Callable[[], datetime] | None = None,
) -> Any:
    from flask import Blueprint, Response, request

    kw: dict[str, Any] = {"allowed_origins": allowed_origins, "source_id": source_id, "now": now}
    if max_body_bytes is not None:
        kw["max_body_bytes"] = max_body_bytes
    endpoint = AskEndpoint(client, get_user_context, **kw)
    bp = Blueprint(name, __name__)

    @bp.route("/<path:path>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def handle(path: str) -> Any:
        body = b""
        if request.method == "POST":
            body = request.stream.read(endpoint.max_body_bytes + 1)
        req = WebRequest(
            method=request.method,
            path="/" + path,
            query={k: v for k, v in request.args.items()},
            headers={k.lower(): v for k, v in request.headers.items()},
            body=body,
            origin=f"{request.scheme}://{request.host}",
        )
        out = endpoint.handle(req, request)
        return Response(out.body, status=out.status, headers=out.headers)

    return bp
