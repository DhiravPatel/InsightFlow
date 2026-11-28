"""Django adapter (XIII.3): URL patterns for ``<InsightAsk>`` plus a context middleware.

    # settings.py
    MIDDLEWARE += ["insightflow.integrations.django.UserContextMiddleware"]
    # callable(request) -> UserContext | None, built from the host's own authentication:
    INSIGHTFLOW_USER_CONTEXT = "myapp.insights.user_context"

    # urls.py
    from insightflow.integrations.django import urlpatterns as insight_urls
    urlpatterns += [path("insights/", include(insight_urls(client)))]

The middleware sets ``request.insightflow_context`` from the configured callable using the
host's existing authentication; the view reads it (or calls ``get_user_context`` when one is
passed). The view is exempt from Django's CSRF token check because ``<InsightAsk>`` posts
JSON with ``fetch``; it enforces its own CSRF defence instead (same-origin ``Origin`` and
``application/json`` only, see :mod:`insightflow.integrations.web`). Requires ``[django]``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext
from insightflow.integrations.web import AskEndpoint, WebRequest

CONTEXT_ATTR = "insightflow_context"


class UserContextMiddleware:
    """Attach ``request.insightflow_context`` built by ``settings.INSIGHTFLOW_USER_CONTEXT``."""

    def __init__(self, get_response: Callable[[Any], Any]) -> None:
        from django.conf import settings
        from django.utils.module_loading import import_string

        self.get_response = get_response
        target = getattr(settings, "INSIGHTFLOW_USER_CONTEXT", None)
        self.build: Callable[[Any], UserContext | None] | None = (
            import_string(target) if isinstance(target, str) else target
        )

    def __call__(self, request: Any) -> Any:
        setattr(request, CONTEXT_ATTR, self.build(request) if self.build else None)
        return self.get_response(request)


def _from_middleware(request: Any) -> UserContext | None:
    ctx = getattr(request, CONTEXT_ATTR, None)
    return ctx if isinstance(ctx, UserContext) else None


def urlpatterns(
    client: InsightFlow,
    get_user_context: Callable[[Any], UserContext | None] | None = None,
    *,
    allowed_origins: Sequence[str] = (),
    max_body_bytes: int | None = None,
    source_id: str | None = None,
    now: Callable[[], datetime] | None = None,
) -> list[Any]:
    from django.http import HttpResponse, StreamingHttpResponse
    from django.urls import re_path
    from django.views.decorators.csrf import csrf_exempt

    kw: dict[str, Any] = {"allowed_origins": allowed_origins, "source_id": source_id, "now": now}
    if max_body_bytes is not None:
        kw["max_body_bytes"] = max_body_bytes
    endpoint = AskEndpoint(client, get_user_context or _from_middleware, **kw)

    @csrf_exempt
    def view(request: Any, path: str) -> Any:
        body = request.read(endpoint.max_body_bytes + 1) if request.method == "POST" else b""
        req = WebRequest(
            method=request.method,
            path="/" + path,
            query={k: v for k, v in request.GET.items()},
            headers={k.lower(): v for k, v in request.headers.items()},
            body=body,
            origin=f"{request.scheme}://{request.get_host()}",
        )
        out = endpoint.handle(req, request)
        resp: Any
        if out.streaming:
            resp = StreamingHttpResponse(out.body, status=out.status)
        else:
            resp = HttpResponse(out.body, status=out.status)
        for k, v in out.headers.items():
            resp[k] = v
        return resp

    return [re_path(r"^(?P<path>.*)$", view, name="insightflow")]
