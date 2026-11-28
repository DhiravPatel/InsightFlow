"""Studio (T3, IF-SYS-118-V02): loopback-only review UI; session token, Host check, CSRF."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from insightflow import UserContext
from insightflow.cli.main import main
from insightflow.improve import fixes
from tests.integration.sidecar.server import running

pytest.importorskip("starlette")
TOKEN = "t" * 40
BUNDLE = Path(__file__).resolve().parents[2] / "packages" / "ui" / "dist" / "insight-ask.js"


class NoRedirect(urllib.request.HTTPErrorProcessor):
    def http_response(self, request: Any, response: Any) -> Any:
        return response

    https_response = http_response


def req(base: str, method: str, path: str, *, cookie: bool = True, data: dict[str, str] | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:  # fmt: skip
    h = dict(headers or {})
    if cookie:
        h["cookie"] = f"if_studio={TOKEN}"
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    if body is not None:
        h["content-type"] = "application/x-www-form-urlencoded"
    r = urllib.request.Request(base + path, data=body, method=method, headers=h)
    op = urllib.request.build_opener(NoRedirect)
    try:
        resp = op.open(r, timeout=120)
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode()
    return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode()


def csrf_of(page: str) -> str:
    m = re.search(r'name="csrf" value="([0-9a-f]{64})"', page)
    assert m, "no CSRF token on the page"
    return m.group(1)


@pytest.fixture(scope="module")
def studio(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Any, str]]:
    from insightflow.eval.environment import build
    from insightflow.integrations.studio import create_studio
    from insightflow.packs import load_pack

    env = build(load_pack("rst"), tmp_path_factory.mktemp("studio"))
    t = env.certifier().tenant_id
    for persona, q in (
        ("vp", "takings last month"),
        ("founder", "takings last month"),
        ("manager", "orders by outlet last month"),
    ):
        ctx = env.principal(persona)
        r = env.client.ask(q, ctx, now=env.now)
        env.client.record_feedback(
            ctx,
            r.request_id,
            "down",
            reason="wrong_metric" if "takings" in q else "wrong_period",
            corrected="net sales" if "takings" in q else "",
        )
    operator = UserContext(tenant_id=t, user_id="owner_b", roles=("governance",))
    app = create_studio(
        env.client,
        operator,
        token=TOKEN,
        ui_bundle=BUNDLE if BUNDLE.exists() else None,
        now=lambda: env.now,
    )
    with running(app) as base:
        yield env, base
    env.close()


def test_everything_needs_the_session(studio: Any) -> None:
    _env, base = studio
    for path in (
        "/",
        "/metrics",
        "/feedback",
        "/fixes",
        "/drift",
        "/ask",
        "/static/insight-ask.js",
    ):
        assert req(base, "GET", path, cookie=False)[0] == 401, path
    s, _h, _body = req(
        base, "POST", "/insights/ask", cookie=False, headers={"content-type": "application/json"}
    )
    assert s == 401
    assert req(base, "GET", "/login?token=wrong", cookie=False)[0] == 401
    s, h, _b = req(base, "GET", f"/login?token={TOKEN}", cookie=False)
    assert s == 303 and "HttpOnly" in h["set-cookie"] and "SameSite=strict" in h["set-cookie"]


def test_dns_rebinding_is_refused(studio: Any) -> None:
    _env, base = studio
    assert req(base, "GET", "/", headers={"host": "evil.example.invalid"})[0] == 421
    assert (
        req(
            base,
            "GET",
            f"/login?token={TOKEN}",
            cookie=False,
            headers={"host": "evil.example.invalid:80"},
        )[0]
        == 421
    )


def test_posts_need_csrf_and_same_origin(studio: Any) -> None:
    _env, base = studio
    assert req(base, "POST", "/drift/run", data={})[0] == 403
    assert req(base, "POST", "/drift/run", data={"csrf": "0" * 64})[0] == 403
    token = csrf_of(req(base, "GET", "/drift")[2])
    assert (
        req(
            base,
            "POST",
            "/drift/run",
            data={"csrf": token},
            headers={"origin": "https://evil.example.invalid"},
        )[0]
        == 403
    )
    assert (
        req(base, "POST", "/drift/run", data={"csrf": token}, headers={"origin": "null"})[0] == 403
    )
    s, h, _b = req(base, "POST", "/drift/run", data={"csrf": token}, headers={"origin": base})
    assert s == 303 and h["location"].startswith("/drift?msg=")
    assert (
        req(base, "POST", "/fixes/fix_x/delete", data={"csrf": token})[0] == 404
    )  # unknown actions


def test_headers_and_no_inline_script(studio: Any) -> None:
    _env, base = studio
    for path in ("/", "/metrics", "/feedback", "/fixes", "/drift", "/ask"):
        s, h, body = req(base, "GET", path)
        assert s == 200, path
        assert (
            "default-src 'self'" in h["content-security-policy"]
            and "frame-ancestors 'none'" in h["content-security-policy"]
        )
        assert h["cache-control"] == "no-store" and h["x-frame-options"] == "DENY"
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", body), f"inline script on {path}"


def test_triage_propose_and_four_eyes_approval(studio: Any) -> None:
    env, base = studio
    page = req(base, "GET", "/feedback")[2]
    assert "2 x wrong_metric" in page and "1 x wrong_period" in page  # clusters with counts
    assert "takings last month" in page and "net sales" in page
    token = csrf_of(page)
    form = dict(
        re.findall(
            r'<input type="hidden" name="(cluster_key|request_ids|principal)" value="([^"]*)"', page
        )[:3]
    )
    form = {k: v.replace("&quot;", '"') for k, v in form.items()}
    data = {"csrf": token, **form, "kind": "synonym", "term": "takings", "target": "net_sales", "other": "", "question": "takings last month", "expect": "metric"}  # fmt: skip
    s, h, _b = req(base, "POST", "/fixes", data=data, headers={"origin": base})
    assert s == 303 and "proposed" in urllib.parse.unquote(h["location"])
    mine = env.client.store().fixes(env.certifier().tenant_id, "proposed")[-1]
    assert (
        mine["proposed_by"] == "owner_b"
        and json.loads(json.dumps(mine["payload"]))["term"] == "takings"
    )
    s, h, _b = req(
        base,
        "POST",
        f"/fixes/{mine['fix_id']}/approve",
        data={"csrf": token},
        headers={"origin": base, "referer": base + "/fixes"},
    )
    assert s == 303 and "four-eyes" in urllib.parse.unquote(h["location"])
    theirs = fixes.propose(env.client, UserContext(tenant_id=env.certifier().tenant_id, user_id="owner_a", roles=("governance",)), "synonym", {"target_kind": "metric", "target_id": "net_sales", "term": "turnover"}, {"question": "turnover last month", "principal": mine and {**json.loads(form["principal"])}, "expect": {"metric_ids": ["net_sales"]}})  # fmt: skip
    s, h, _b = req(
        base,
        "POST",
        f"/fixes/{theirs['fix_id']}/approve",
        data={"csrf": token},
        headers={"origin": base},
    )
    assert s == 303 and f"{theirs['fix_id']}: active" in urllib.parse.unquote(h["location"])
    page = req(base, "GET", "/fixes")[2]
    assert "regressions: none" in page and "fix case: pass" in page


def test_metrics_page_runs_golden_tests(studio: Any) -> None:
    _env, base = studio
    page = req(base, "GET", "/metrics")[2]
    assert "Net sales" in page and "certified" in page
    s, h, _b = req(
        base, "POST", "/metrics/covers/test", data={"csrf": csrf_of(page)}, headers={"origin": base}
    )
    assert s == 303 and re.search(
        r"covers: \d+ golden tests, 0 failed", urllib.parse.unquote(h["location"])
    )


@pytest.mark.skipif(not BUNDLE.exists(), reason="UI bundle not built (make ts-build)")
def test_ask_page_answers_as_the_operator(studio: Any) -> None:
    _env, base = studio
    assert "<insight-ask" in req(base, "GET", "/ask")[2]
    assert req(base, "GET", "/static/insight-ask.js")[0] == 200
    r = urllib.request.Request(base + "/insights/ask", data=json.dumps({"question": "net sales last month"}).encode(), method="POST", headers={"content-type": "application/json", "cookie": f"if_studio={TOKEN}", "origin": base})  # fmt: skip
    with urllib.request.urlopen(r, timeout=60) as resp:
        assert json.loads(resp.read())["status"] == "answered"


def test_cli_refuses_non_loopback(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "insightflow.yaml").write_text("insightflow: {}\n")
    assert (
        main(["studio", "--config", str(tmp_path / "insightflow.yaml"), "--host", "0.0.0.0"]) == 1
    )
    assert "loopback" in capsys.readouterr().err
