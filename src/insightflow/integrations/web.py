"""Framework-neutral browser endpoint for ``<InsightAsk>`` (XIII.3, IF-SYS-114-V03).

The FastAPI, Flask and Django adapters are thin translations of their native request and
response objects to :class:`WebRequest` / :class:`WebResponse`; all behaviour lives here,
so every adapter (and the Node ``createAskHandler``) exposes the same routes, statuses,
error bodies and protections. Routes, relative to the mount point::

    POST /ask                          {"question", "conversation_id"?}
    POST /ask/stream                   same body; text/event-stream (IX.11 order)
    GET  /suggestions?prefix=&limit=
    GET  /answers/{request_id}/how
    POST /answers/{request_id}/feedback {"rating", "reason"?, "comment"?}

Identity comes only from the host's ``get_user_context(native_request)``, which builds a
:class:`UserContext` from the host's own authenticated session (``None`` -> 401). Request
bodies are reduced to an allow-list of fields, so a browser can never send ``tenant_id`` or
``roles``. State-changing requests must be ``application/json`` and, when the browser sends
an ``Origin``, it must be the request's own origin or listed in ``allowed_origins`` (CSRF).
Bodies are capped; responses are ``no-store`` and ``nosniff``.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext
from insightflow.errors import AuthError, InsightFlowError, RequestError

log = logging.getLogger("insightflow.web")

MAX_BODY_BYTES = 16 * 1024
MAX_QUESTION_CHARS = 2000
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
REQUEST_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_HOW_OR_FEEDBACK = re.compile(r"^/answers/([0-9a-f]{32})/(how|feedback|export)$")

_STATUS = {
    "IF-AUTH": 401,
    "IF-REQUEST-UNKNOWN": 404,
    "IF-REQUEST-TOO-LARGE": 413,
    "IF-REQUEST-MEDIA": 415,
    "IF-REQUEST-METHOD": 405,
    "IF-REQUEST": 400,
    "IF-CONV": 400,
    "IF-EXEC-ADMISSION": 429,
    "IF-RUNTIME": 503,
}
_FORBIDDEN = {
    "IF-AUTH-DENIED",
    "IF-AUTH-EXPIRED",
    "IF-AUTH-BROWSER",
    "IF-AUTH-GOVERNANCE",
    "IF-AUTH-ORIGIN",
    "IF-AUTH-EXPORT",
    "IF-AUTH-PEER",
}
SECURITY_HEADERS = {
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
}


def status_for(code: str) -> int:
    """HTTP status for an InsightFlow error code: 401 for missing or bad credentials, 403 for
    a valid identity that is not allowed, 4xx for request problems, 5xx otherwise."""
    if code in _FORBIDDEN:
        return 403
    for prefix, status in sorted(_STATUS.items(), key=lambda kv: -len(kv[0])):
        if code.startswith(prefix):
            return status
    return 500


@dataclass(frozen=True, slots=True)
class WebRequest:
    method: str
    #: Path relative to the mount point, starting with "/".
    path: str
    query: Mapping[str, str]
    #: Lower-cased header names.
    headers: Mapping[str, str]
    body: bytes
    #: "scheme://host[:port]" of this request, for the same-origin check.
    origin: str


@dataclass(slots=True)
class WebResponse:
    status: int
    body: bytes | Iterator[bytes]
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def streaming(self) -> bool:
        return not isinstance(self.body, bytes)


def error_response(code: str, message: str, status: int | None = None) -> WebResponse:
    return _json(status or status_for(code), {"error": {"code": code, "message": message}})


def _json(status: int, doc: Any) -> WebResponse:
    return WebResponse(
        status,
        json.dumps(doc, default=str, separators=(",", ":")).encode(),
        {"content-type": "application/json; charset=utf-8", **SECURITY_HEADERS},
    )


_DASH_ID = r"[a-z0-9][a-z0-9_.-]{0,63}"
_DASH_ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GET", re.compile(r"^/dashboards$")),
    ("POST", re.compile(r"^/dashboards$")),
    ("POST", re.compile(r"^/dashboards/persona$")),
    ("GET", re.compile(rf"^/dashboards/(?P<d>{_DASH_ID})$")),
    ("POST", re.compile(rf"^/dashboards/(?P<d>{_DASH_ID})/delete$")),
    ("POST", re.compile(rf"^/dashboards/(?P<d>{_DASH_ID})/tiles/(?P<t>t_[0-9a-f]{{12}})/delete$")),
    ("POST", re.compile(r"^/answers/(?P<r>[0-9a-f]{32})/pin$")),
    ("GET", re.compile(r"^/peers/(?P<m>[a-z][a-z0-9_]{0,63})$")),
)


def dashboard_call(
    client: InsightFlow,
    ctx: UserContext,
    method: str,
    path: str,
    query: Mapping[str, str],
    body: bytes,
    *,
    strict: bool,
    now: datetime | None,
) -> Any:
    """Dashboards (DB-01/02), pins and peer benchmarks (OH-05) over HTTP. Returns the JSON
    document, or ``None`` when ``path`` is not one of these routes. Shared by the browser
    endpoint and the sidecar so both behave the same."""
    for verb, rx in _DASH_ROUTES:
        m = rx.match(path)
        if m is None or verb != method:
            continue
        g = m.groupdict()
        if path == "/dashboards" and method == "GET":
            return {"dashboards": [d.model_dump(mode="json") for d in client.dashboards(ctx)]}
        if path == "/dashboards":
            doc = parse_json_object(body, {"title", "shared_roles"}, strict=strict)
            roles = doc.get("shared_roles", [])
            if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
                raise RequestError("shared_roles must be a list of role names")
            title = doc.get("title")
            if not isinstance(title, str):
                raise RequestError("title is required")
            return {"dashboard_id": client.create_dashboard(ctx, title, shared_roles=roles)}
        if path == "/dashboards/persona":
            parse_json_object(body, set(), strict=strict)
            return {"dashboard_id": client.persona_dashboard(ctx)}
        if "r" in g:
            doc = parse_json_object(body, {"dashboard_id", "title"}, strict=strict)
            did, title = doc.get("dashboard_id"), doc.get("title")
            if did is not None and (not isinstance(did, str) or not re.fullmatch(_DASH_ID, did)):
                raise RequestError("dashboard_id is invalid")
            if title is not None and not isinstance(title, str):
                raise RequestError("title must be a string")
            return client.pin(ctx, g["r"], dashboard_id=did, title=title).model_dump(mode="json")
        if "m" in g:
            period = query.get("period", "last_month")
            return client.peer_benchmark(ctx, g["m"], period=period, now=now).model_dump(
                mode="json"
            )
        if "t" in g:
            client.remove_tile(ctx, g["d"], g["t"])
            return {"removed": True}
        if path.endswith("/delete"):
            client.delete_dashboard(ctx, g["d"])
            return {"deleted": True}
        return client.dashboard(ctx, g["d"], now=now).model_dump(mode="json")
    return None


def export_response(client: InsightFlow, ctx: UserContext, rid: str, fmt: str) -> WebResponse:
    """SEC2-10 download: a watermarked attachment, never cached by the browser."""
    if fmt not in ("csv", "json"):
        raise RequestError("format must be csv or json")
    out = client.export(ctx, rid, fmt="csv" if fmt == "csv" else "json")
    return WebResponse(
        200,
        out.body,
        {
            "content-type": out.media_type,
            "content-disposition": f'attachment; filename="{out.filename}"',
            "x-insightflow-export-id": out.export_id,
            **SECURITY_HEADERS,
        },
    )


def sse_events(stream: Iterator[dict[str, Any]]) -> Iterator[bytes]:
    """Encode an ``ask_stream`` iterator as text/event-stream; errors end the stream."""
    try:
        for item in stream:
            name = item.get("event", "message")
            data = (
                {"response": item["response"].model_dump(mode="json")}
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
            "web.stream_error",
            extra={"event": "web.stream_error", "error_code": type(exc).__name__},
        )
        payload = json.dumps({"code": "IF-INTERNAL", "message": "internal error"})
        yield f"event: error\ndata: {payload}\n\n".encode()


def parse_json_object(body: bytes, allowed: set[str], *, strict: bool) -> dict[str, Any]:
    """Decode a JSON object body. ``strict`` refuses unknown fields (sidecar); otherwise they
    are dropped (browser endpoint: identity fields from a page are simply ignored)."""
    try:
        doc = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RequestError("request body is not valid JSON") from None
    if not isinstance(doc, dict):
        raise RequestError("request body must be a JSON object")
    extra = set(doc) - allowed
    if extra and strict:
        raise RequestError(f"unknown field(s): {', '.join(sorted(extra))}")
    return {k: v for k, v in doc.items() if k in allowed}


def question_of(doc: Mapping[str, Any]) -> tuple[str, str | None]:
    q = doc.get("question")
    if not isinstance(q, str) or not q.strip():
        raise RequestError("question is required")
    if len(q) > MAX_QUESTION_CHARS:
        raise RequestError(f"question is longer than {MAX_QUESTION_CHARS} characters")
    conv = doc.get("conversation_id")
    if conv is not None and (not isinstance(conv, str) or not ID_RE.match(conv)):
        raise RequestError("conversation_id is invalid")
    return q, conv


def feedback_of(doc: Mapping[str, Any]) -> tuple[str, str | None, str]:
    rating, reason, comment = doc.get("rating"), doc.get("reason"), doc.get("comment", "")
    if not isinstance(rating, str) or not isinstance(comment, str):
        raise RequestError("rating and comment must be strings")
    if reason is not None and not isinstance(reason, str):
        raise RequestError("reason must be a string")
    return rating, reason, comment


class AskEndpoint:
    """The browser-facing routes, independent of any web framework."""

    def __init__(
        self,
        client: InsightFlow,
        get_user_context: Callable[[Any], UserContext | None],
        *,
        allowed_origins: Sequence[str] = (),
        max_body_bytes: int = MAX_BODY_BYTES,
        source_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.client = client
        self.get_user_context = get_user_context
        self.allowed_origins = frozenset(allowed_origins)
        self.max_body_bytes = max_body_bytes
        self.source_id = source_id
        self._now = now

    def _at(self) -> datetime | None:
        return self._now() if self._now is not None else None

    def handle(self, req: WebRequest, native: Any) -> WebResponse:
        cid = req.headers.get("x-correlation-id", "")
        cid = cid if ID_RE.match(cid) else uuid.uuid4().hex
        try:
            resp = self._route(req, native)
        except InsightFlowError as exc:
            if status_for(exc.code) >= 500:
                log.warning(
                    "web.error", extra={"event": "web.error", "error_code": exc.code, "cid": cid}
                )
            resp = error_response(exc.code, exc.detail)
        except Exception as exc:  # never leak internals
            log.warning(
                "web.internal_error",
                extra={"event": "web.internal_error", "error_code": type(exc).__name__, "cid": cid},
            )
            resp = error_response("IF-INTERNAL", "internal error", 500)
        resp.headers.setdefault("x-correlation-id", cid)
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        return resp

    def _route(self, req: WebRequest, native: Any) -> WebResponse:
        method = req.method.upper()
        if method not in ("GET", "POST"):
            raise RequestError("method not allowed", code="IF-REQUEST-METHOD")
        if method == "POST":
            origin = req.headers.get("origin")
            if origin is not None and origin != req.origin and origin not in self.allowed_origins:
                raise AuthError("cross-origin request refused", code="IF-AUTH-ORIGIN")
            ctype = req.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise RequestError("content-type must be application/json", code="IF-REQUEST-MEDIA")
        ctx = self.get_user_context(native)
        if ctx is None:
            raise AuthError("sign in to ask questions", code="IF-AUTH-TOKEN-MISSING")
        if not isinstance(ctx, UserContext):
            raise AuthError("get_user_context must return a UserContext", code="IF-AUTH-DENIED")
        if method == "POST" and len(req.body) > self.max_body_bytes:
            raise RequestError("request body is too large", code="IF-REQUEST-TOO-LARGE")
        path = req.path.rstrip("/") or "/"
        if method == "POST" and path in ("/ask", "/ask/stream"):
            q, conv = question_of(
                parse_json_object(req.body, {"question", "conversation_id"}, strict=False)
            )
            if path == "/ask":
                resp = self.client.ask(
                    q, ctx, source_id=self.source_id, conversation_id=conv, now=self._at()
                )
                return _json(200, resp.model_dump(mode="json"))
            stream = self.client.ask_stream(
                q, ctx, source_id=self.source_id, conversation_id=conv, now=self._at()
            )
            return WebResponse(
                200,
                sse_events(stream),
                {"content-type": "text/event-stream", "x-accel-buffering": "no"},
            )
        if method == "GET" and path == "/suggestions":
            raw_limit = req.query.get("limit", "8")
            if not raw_limit.isdigit():
                raise RequestError("limit must be an integer")
            out = self.client.suggestions(
                ctx, prefix=req.query.get("prefix", ""), limit=int(raw_limit), now=self._at()
            )
            return _json(200, {"suggestions": out})
        m = _HOW_OR_FEEDBACK.match(path)
        if m:
            rid, what = m.group(1), m.group(2)
            if what == "how" and method == "GET":
                how = self.client.how_calculated(ctx, rid)
                if how is None:
                    raise RequestError("unknown request_id", code="IF-REQUEST-UNKNOWN")
                return _json(200, how)
            if what == "feedback" and method == "POST":
                rating, reason, comment = feedback_of(
                    parse_json_object(req.body, {"rating", "reason", "comment"}, strict=False)
                )
                self.client.record_feedback(ctx, rid, rating, reason=reason, comment=comment)
                return _json(200, {"recorded": True})
            if what == "export" and method == "GET":
                return export_response(self.client, ctx, rid, req.query.get("format", "csv"))
        out = dashboard_call(
            self.client, ctx, method, path, req.query, req.body, strict=False, now=self._at()
        )
        if out is not None:
            return _json(200, out)
        raise RequestError("not found", code="IF-REQUEST-UNKNOWN")
