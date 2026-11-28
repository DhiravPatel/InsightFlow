"""InsightFlow Studio (Topology T3, XIII.2 step 6, IF-SYS-118-V02): local review on loopback.

``insightflow studio --config insightflow.yaml --user <you> --role governance`` serves:

* **Metrics:** versions, certification, quarantine; run golden tests and certify;
* **Feedback:** negative feedback clustered by IR shape, metric and reason, with a form to
  propose a fix from a cluster;
* **Fixes:** proposals, with approve (regression-guarded corpus replay, four-eyes) and
  reject;
* **Drift:** recent corpus replays, and a button to run one;
* **Ask:** ``<insight-ask>`` answering as the operator.

Security (spec header "Security"; Studio binds to loopback by default):

* **Binding:** loopback or a Unix socket only, as for the sidecar.
* **Session:** a random session token is printed at start-up; ``/login?token=…`` sets an
  HttpOnly, SameSite=Strict cookie, and every other page requires it (constant-time
  comparison).
* **DNS rebinding:** the ``Host`` header must be a loopback name.
* **CSRF:** every POST needs a token derived from the session, plus a same-origin
  ``Origin`` when one is sent.
* **Headers:** a strict CSP (``default-src 'self'``, no inline script), ``frame-ancestors
  'none'``, ``no-store``.
* **Identity:** actions run as the operator identity given on the command line, through the
  same client methods as the CLI (governance checks, four-eyes).

Pages are server-rendered HTML with every value escaped; there is no client-side script
except the optional ``<insight-ask>`` bundle on the Ask page.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import urllib.parse
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext
from insightflow.errors import InsightFlowError

COOKIE = "if_studio"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
_CSS = (
    "body{margin:0;font-family:system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;color:#1b1f24;background:#f4f6f8}"
    "header{background:#0b3d6e;color:#fff;padding:12px 24px}header a{color:#fff;margin-inline-end:16px}"
    "header strong{margin-inline-end:24px}main{max-width:72rem;margin:0 auto;padding:24px;background:#fff}"
    "table{border-collapse:collapse;width:100%}th,td{text-align:start;padding:6px 8px;border-bottom:1px solid #d7dbe0;vertical-align:top}"
    "th{background:#eef1f4}.ok{color:#1d6b33}.warn{color:#8a4b00}.bad{color:#a4161a}"
    "button,select,input{font:inherit;min-height:32px}button{cursor:pointer;padding:4px 12px}"
    "form.inline{display:inline}.msg{padding:8px 12px;background:#eef6ff;border:1px solid #0b5cad}"
    "label{display:block;margin-top:6px}fieldset{border:1px solid #6b7280;margin:8px 0}.muted{color:#4b5563}"
    ":focus-visible{outline:3px solid #0b5cad;outline-offset:2px}"
)


def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def create_studio(
    client: InsightFlow,
    operator: UserContext,
    *,
    token: str,
    ui_bundle: Path | None = None,
    now: Callable[[], datetime] | None = None,
) -> Any:
    from starlette.applications import Starlette
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import Request
    from starlette.responses import FileResponse, HTMLResponse, RedirectResponse, Response
    from starlette.routing import Route

    from insightflow.improve import drift, fixes
    from insightflow.integrations.web import AskEndpoint, WebRequest

    if len(token) < 24:
        raise ValueError("studio token must be at least 24 characters")
    csrf = hmac.new(token.encode(), b"studio-csrf", hashlib.sha256).hexdigest()
    at = (lambda: now()) if now else (lambda: None)
    endpoint = AskEndpoint(client, lambda _r: operator, now=now)

    def host_ok(request: Request) -> bool:
        """DNS-rebinding defence: the Host header must name a loopback address."""
        raw = request.headers.get("host") or ""
        name = raw.split("]")[0] + "]" if raw.startswith("[") else raw.split(":")[0]
        return name in LOOPBACK_HOSTS

    def secure(resp: Response) -> Response:
        resp.headers["content-security-policy"] = CSP
        resp.headers["x-frame-options"] = "DENY"
        resp.headers["x-content-type-options"] = "nosniff"
        resp.headers["cache-control"] = "no-store"
        # same-origin, not no-referrer: with no-referrer, browsers send "Origin: null" on form
        # posts and the same-origin check would refuse them.
        resp.headers["referrer-policy"] = "same-origin"
        return resp

    def page(title: str, body: str, msg: str = "") -> Response:
        nav = "".join(
            f'<a href="{href}">{label}</a>'
            for href, label in (
                ("/", "Overview"),
                ("/metrics", "Metrics"),
                ("/feedback", "Feedback"),
                ("/fixes", "Fixes"),
                ("/drift", "Drift"),
                ("/ask", "Ask"),
            )
        )
        flash = f'<p class="msg" role="status">{_e(msg)}</p>' if msg else ""
        doc = (
            f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{_e(title)} · InsightFlow Studio</title><style>{_CSS}</style></head><body>"
            f'<header><nav aria-label="Studio"><strong>InsightFlow Studio</strong>{nav}</nav>'
            f'<span class="muted" style="color:#dbe7f3">signed in as {_e(operator.user_id)}</span></header>'
            f"<main><h1>{_e(title)}</h1>{flash}{body}</main></body></html>"
        )
        return secure(HTMLResponse(doc))

    def form(action: str, label: str, fields: str = "", cls: str = "inline") -> str:
        return (
            f'<form class="{cls}" method="post" action="{_e(action)}">'
            f'<input type="hidden" name="csrf" value="{csrf}">{fields}<button type="submit">{_e(label)}</button></form>'
        )

    def guard(handler: Callable[..., Any]) -> Callable[[Request], Any]:
        async def endpoint_fn(request: Request) -> Response:
            if not host_ok(request):
                return secure(Response("bad host", status_code=421))
            if not hmac.compare_digest(request.cookies.get(COOKIE, ""), token):
                return secure(HTMLResponse('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Sign in · InsightFlow Studio</title></head><body><main><h1>Sign in</h1><p>Open the login link printed by <code>insightflow studio</code>.</p></main></body></html>', status_code=401))  # fmt: skip
            form_data: dict[str, str] = {}
            if request.method == "POST":
                origin = request.headers.get("origin")
                if (
                    origin is not None
                    and origin != f"{request.url.scheme}://{request.headers.get('host')}"
                ):
                    return secure(Response("cross-origin request refused", status_code=403))
                raw = await request.body()
                if len(raw) > 64 * 1024:
                    return secure(Response("too large", status_code=413))
                form_data = {
                    k: v[-1]
                    for k, v in urllib.parse.parse_qs(raw.decode(), keep_blank_values=True).items()
                }
                if not hmac.compare_digest(form_data.get("csrf", ""), csrf):
                    return secure(Response("invalid CSRF token", status_code=403))
            try:
                return await handler(request, form_data)  # type: ignore[no-any-return]
            except InsightFlowError as exc:
                back = request.headers.get("referer", "/")
                path = urllib.parse.urlparse(back).path or "/"
                return secure(
                    RedirectResponse(
                        f"{path}?msg={urllib.parse.quote(exc.detail)}", status_code=303
                    )
                )

        return endpoint_fn

    def msg_of(request: Request) -> str:
        return request.query_params.get("msg", "")[:500]

    def done(path: str, text: str) -> Response:
        return secure(RedirectResponse(f"{path}?msg={urllib.parse.quote(text)}", status_code=303))

    async def login(request: Request) -> Response:
        if not host_ok(request):
            return secure(Response("bad host", status_code=421))
        if not hmac.compare_digest(request.query_params.get("token", ""), token):
            return secure(Response("invalid token", status_code=401))
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=False, path="/")
        return secure(resp)

    async def overview(request: Request, _f: dict[str, str]) -> Response:
        t = operator.tenant_id
        store = client.store()
        model = await run_in_threadpool(client.semantic_model, operator)
        approved = store.approved_metric_versions(t)
        q = store.quarantined(t)
        clusters = await run_in_threadpool(client.feedback_triage, operator)
        proposed = store.fixes(t, "proposed")
        last = store.replays(t, "drift", 1)
        rows = [
            ("Metrics", f"{len(model.model.metrics)} defined, {sum((m.id, m.version) in approved for m in model.model.metrics)} certified, {sum(k == 'metric' for k, _ in q)} quarantined", "/metrics"),
            ("Feedback", f"{sum(c['count'] for c in clusters)} open negative ratings in {len(clusters)} clusters", "/feedback"),
            ("Fixes", f"{len(proposed)} awaiting review", "/fixes"),
            ("Corpus", f"{len(store.cases(t, 'active'))} active cases", "/drift"),
            ("Drift", ("last replay: " + (f"{last[0]['passed']}/{last[0]['cases']} pass, {len(last[0]['alerts'])} alerts" if last else "none yet")), "/drift"),
        ]  # fmt: skip
        body = (
            '<table><caption class="muted">State of this tenant</caption><tr><th scope="col">Area</th><th scope="col">Status</th></tr>'
            + "".join(
                f'<tr><td><a href="{href}">{_e(a)}</a></td><td>{_e(s)}</td></tr>'
                for a, s, href in rows
            )
            + "</table>"
        )
        return page("Overview", body, msg_of(request))

    async def metrics(request: Request, _f: dict[str, str]) -> Response:
        t = operator.tenant_id
        model = await run_in_threadpool(client.semantic_model, operator)
        approved = client.store().approved_metric_versions(t)
        q = client.store().quarantined(t, "metric")
        rows = []
        for m in model.model.metrics:
            cert = (m.id, m.version) in approved
            status = (
                '<span class="ok">certified</span>' if cert else '<span class="warn">draft</span>'
            )
            if ("metric", m.id) in q:
                status = f'<span class="bad">quarantined</span>: {_e(q[("metric", m.id)])}'
            actions = (
                form(f"/metrics/{m.id}/test", "Run golden tests")
                + " "
                + form(f"/metrics/{m.id}/certify", "Certify")
            )
            rows.append(
                f'<tr><td>{_e(m.label)}<br><span class="muted">{_e(m.id)}</span></td><td>v{m.version}</td><td>{status}</td><td>{len(m.golden_tests)}</td><td>{actions}</td></tr>'
            )
        body = '<table><caption class="muted">Metrics of the semantic model</caption><tr><th scope="col">Metric</th><th scope="col">Version</th><th scope="col">Status</th><th scope="col">Golden tests</th><th scope="col">Actions</th></tr>' + "".join(rows) + "</table>"  # fmt: skip
        return page("Metrics", body, msg_of(request))

    async def metric_action(request: Request, _f: dict[str, str]) -> Response:
        mid, what = request.path_params["metric_id"], request.path_params["action"]
        if what not in ("test", "certify"):
            return secure(Response("not found", status_code=404))
        source = client.config.config.connectors[0].id
        if what == "test":
            outs = await run_in_threadpool(client.run_golden_tests, operator, source, [mid])
            failed = [o.test_id for o in outs if not o.passed]
            return done(
                "/metrics",
                f"{mid}: {len(outs)} golden tests, {len(failed)} failed"
                + (f" ({', '.join(failed)})" if failed else ""),
            )
        rec = await run_in_threadpool(client.certify, operator, mid, "certified in Studio")
        return done("/metrics", f"certified {rec.metric_id} v{rec.version}")

    async def feedback(request: Request, _f: dict[str, str]) -> Response:
        clusters = await run_in_threadpool(client.feedback_triage, operator)
        model = await run_in_threadpool(client.semantic_model, operator)
        metric_opts = "".join(
            f'<option value="{_e(m.id)}">{_e(m.label)}</option>' for m in model.model.metrics
        )
        parts = []
        for i, c in enumerate(clusters):
            ex = c["examples"][0]
            examples = "".join(
                f"<li>{_e(e['question'])}" + (f' <span class="muted">→ “{_e(e["corrected"])}”</span>' if e["corrected"] else "") + (f' <span class="muted">({_e(e["comment"])})</span>' if e["comment"] else "") + "</li>"
                for e in c["examples"]
            )  # fmt: skip
            rid = ",".join(e["request_id"] for e in c["examples"])
            fid = f"c{i}"
            fields = (
                f'<input type="hidden" name="cluster_key" value="{_e(c["key"])}"><input type="hidden" name="request_ids" value="{_e(rid)}">'
                f'<input type="hidden" name="principal" value="{_e(json.dumps(ex["principal"]))}">'
                f'<label for="{fid}-kind">Fix type</label><select id="{fid}-kind" name="kind"><option value="synonym">New synonym</option><option value="clarification_rule">Clarification rule</option></select>'
                f'<label for="{fid}-term">Term</label><input id="{fid}-term" name="term" required maxlength="80">'
                f'<label for="{fid}-target">Metric (for a synonym; first option for a clarification rule)</label><select id="{fid}-target" name="target">{metric_opts}</select>'
                f'<label for="{fid}-other">Second option (clarification rule only)</label><select id="{fid}-other" name="other"><option value="">none</option>{metric_opts}</select>'
                f'<label for="{fid}-q">Golden case question (asked as {_e(ex["principal"].get("user_id"))})</label><input id="{fid}-q" name="question" value="{_e(ex["question"])}" required maxlength="2000" size="50">'
                f'<label for="{fid}-expect">Expected outcome</label><select id="{fid}-expect" name="expect"><option value="metric">answers with the metric above</option><option value="clarify">asks which metric was meant</option></select>'
            )  # fmt: skip
            parts.append(
                f'<section aria-labelledby="{fid}-h"><h2 id="{fid}-h">{c["count"]} x {_e(c["reason"])} · {_e(", ".join(c["metric_ids"]) or "no metric")}</h2>'
                f'<p class="muted">IR shape {_e(c["ir_shape"])}, {c["users"]} user(s)</p><ul>{examples}</ul>'
                f"<fieldset><legend>Propose a fix for this cluster</legend>{form('/fixes', 'Propose fix', fields, cls='')}</fieldset></section>"
            )
        body = "".join(parts) or "<p>No open negative feedback.</p>"
        body += '<p class="muted">Value aliases, verified queries and metric definition changes are proposed with <code>insightflow fix propose --file</code>.</p>'
        return page("Feedback", body, msg_of(request))

    async def propose(request: Request, f: dict[str, str]) -> Response:
        kind = f.get("kind", "")
        payload: dict[str, Any]
        if kind == "synonym":
            payload = {
                "target_kind": "metric",
                "target_id": f.get("target", ""),
                "term": f.get("term", ""),
            }
        else:
            payload = {
                "term": f.get("term", ""),
                "options": [f.get("target", ""), f.get("other", "")],
            }
        expect = (
            {"metric_ids": [f.get("target", "")]}
            if f.get("expect") == "metric"
            else {"status": ["needs_clarification"]}
        )
        try:
            principal = json.loads(f.get("principal") or "{}")
        except json.JSONDecodeError:
            principal = {}
        case = {"question": f.get("question", ""), "principal": principal, "expect": expect}
        rids = tuple(r for r in f.get("request_ids", "").split(",") if r)
        fix = await run_in_threadpool(
            lambda: fixes.propose(
                client,
                operator,
                kind,
                payload,
                case,
                cluster_key=f.get("cluster_key"),
                request_ids=rids,
            )
        )
        return done("/fixes", f"proposed {fix['fix_id']}; another reviewer must approve it")

    async def fixes_page(request: Request, _f: dict[str, str]) -> Response:
        rows = []
        for fx in reversed(client.store().fixes(operator.tenant_id)):
            p = {k: v for k, v in fx["payload"].items() if not k.startswith("_")}
            rep = fx.get("replay") or {}
            result = ""
            if rep:
                result = (f"corpus {rep['before']['passed']}/{rep['before']['cases']} → {rep['after']['passed']}/{rep['after']['cases']}; "
                          f"regressions: {', '.join(rep['regressions']) or 'none'}; fix case: {'pass' if rep['fix_case']['passed'] else 'fail (' + rep['fix_case']['detail'] + ')'}")  # fmt: skip
            actions = ""
            if fx["status"] == "proposed":
                actions = (
                    form(f"/fixes/{fx['fix_id']}/approve", "Approve")
                    + " "
                    + form(f"/fixes/{fx['fix_id']}/reject", "Reject")
                )
            elif fx["status"] == "blocked":
                actions = form(f"/fixes/{fx['fix_id']}/reject", "Reject")
            cls = {"active": "ok", "blocked": "bad", "rejected": "muted"}.get(fx["status"], "warn")
            rows.append(
                f'<tr><td>{_e(fx["fix_id"])}</td><td>{_e(fx["kind"])}<br><span class="muted">{_e(json.dumps(p))}</span></td><td>{_e(fx["proposed_by"])}</td><td class="{cls}">{_e(fx["status"])}</td><td>{_e(result)}</td><td>{actions}</td></tr>'
            )
        body = '<table><caption class="muted">Fix proposals (newest first). Approval replays the corpus first; nothing activates if a case regresses.</caption><tr><th scope="col">Fix</th><th scope="col">Change</th><th scope="col">Proposed by</th><th scope="col">Status</th><th scope="col">Replay</th><th scope="col">Actions</th></tr>' + "".join(rows) + "</table>"  # fmt: skip
        return page("Fixes", body, msg_of(request))

    async def fix_action(request: Request, _f: dict[str, str]) -> Response:
        fid, what = request.path_params["fix_id"], request.path_params["action"]
        if what not in ("approve", "reject"):
            return secure(Response("not found", status_code=404))
        if what == "approve":
            out = await run_in_threadpool(lambda: fixes.approve(client, operator, fid, now=at()))
            return done(
                "/fixes",
                f"{fid}: {out['status']}"
                + ("" if out["status"] == "active" else " (see the replay result)"),
            )
        out = await run_in_threadpool(fixes.reject, client, operator, fid)
        return done("/fixes", f"{fid}: {out['status']}")

    async def drift_page(request: Request, _f: dict[str, str]) -> Response:
        runs = client.store().replays(operator.tenant_id, "drift", 10)
        rows = "".join(
            f'<tr><td>{_e(r["created_at"][:19])}</td><td>{r["passed"]}/{r["cases"]}</td><td>{_e(r["ece"] if r.get("ece") is not None else "n/a")}</td><td>{_e("; ".join(a["kind"] for a in r["alerts"]) or "none")}</td></tr>'
            for r in runs
        )  # fmt: skip
        body = form("/drift/run", "Run corpus replay now") + '<table><caption class="muted">Recent corpus replays</caption><tr><th scope="col">When (UTC)</th><th scope="col">Passed</th><th scope="col">ECE</th><th scope="col">Alerts</th></tr>' + rows + "</table>"  # fmt: skip
        return page("Drift", body, msg_of(request))

    async def drift_run(request: Request, _f: dict[str, str]) -> Response:
        rep = await run_in_threadpool(lambda: drift.run(client, operator, now=at()))
        return done(
            "/drift",
            f"{rep['passed']}/{rep['cases']} pass; alerts: {', '.join(a['kind'] for a in rep['alerts']) or 'none'}",
        )

    async def ask_page(request: Request, _f: dict[str, str]) -> Response:
        if ui_bundle is None or not ui_bundle.is_file():
            body = "<p>The <code>&lt;insight-ask&gt;</code> bundle was not found. Build it with <code>make ts-build</code> or pass <code>--ui-bundle</code>.</p>"
        else:
            body = '<insight-ask endpoint="/insights"></insight-ask><script type="module" src="/static/insight-ask.js"></script>'
        return page("Ask", body, msg_of(request))

    async def bundle(request: Request) -> Response:
        if not host_ok(request) or not hmac.compare_digest(request.cookies.get(COOKIE, ""), token):
            return secure(Response("unauthorized", status_code=401))
        if ui_bundle is None or not ui_bundle.is_file():
            return secure(Response("not found", status_code=404))
        return secure(FileResponse(ui_bundle, media_type="text/javascript"))

    async def insights(request: Request) -> Response:
        if not host_ok(request) or not hmac.compare_digest(request.cookies.get(COOKIE, ""), token):
            return secure(
                Response(
                    '{"error":{"code":"IF-AUTH-TOKEN-MISSING","message":"sign in"}}',
                    status_code=401,
                    media_type="application/json",
                )
            )
        body = await request.body() if request.method == "POST" else b""
        req = WebRequest(
            method=request.method,
            path="/" + request.path_params["path"],
            query=dict(request.query_params),
            headers={k.lower(): v for k, v in request.headers.items()},
            body=body,
            origin=f"{request.url.scheme}://{request.headers.get('host')}",
        )
        out = await run_in_threadpool(endpoint.handle, req, request)
        if out.streaming:
            from starlette.responses import StreamingResponse

            return StreamingResponse(out.body, status_code=out.status, headers=out.headers)  # type: ignore[arg-type]
        assert isinstance(out.body, bytes)
        return Response(out.body, status_code=out.status, headers=out.headers)

    routes = [
        Route("/login", login, methods=["GET"]),
        Route("/", guard(overview), methods=["GET"]),
        Route("/metrics", guard(metrics), methods=["GET"]),
        Route("/metrics/{metric_id}/{action:str}", guard(metric_action), methods=["POST"]),
        Route("/feedback", guard(feedback), methods=["GET"]),
        Route("/fixes", guard(fixes_page), methods=["GET"]),
        Route("/fixes", guard(propose), methods=["POST"]),
        Route("/fixes/{fix_id}/{action:str}", guard(fix_action), methods=["POST"]),
        Route("/drift", guard(drift_page), methods=["GET"]),
        Route("/drift/run", guard(drift_run), methods=["POST"]),
        Route("/ask", guard(ask_page), methods=["GET"]),
        Route("/static/insight-ask.js", bundle, methods=["GET"]),
        Route("/insights/{path:path}", insights, methods=["GET", "POST"]),
    ]
    return Starlette(routes=routes)
