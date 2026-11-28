"""SEC2-10 exports and SEC2-06 differencing heuristics, with ZC-OPS-04 alert delivery."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow.api.export import render, safe_cell
from insightflow.errors import AuthError, ConfigError, RequestError
from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import MetricQuery, RelativeRange, TimeSpec
from insightflow.obs.alerts import AlertSink
from insightflow.policy.differencing import DifferencingMonitor, Observation, scan_events

pytestmark = pytest.mark.security
EXPORT_GRANT = "    - {roles: [area_manager], can_export: true, max_export_rows: 2}\n"


@contextmanager
def webhook(status: int = 200) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    got: list[dict[str, Any]] = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"]))
            got.append(
                {
                    "body": json.loads(body),
                    "raw": body,
                    "sig": self.headers.get("x-insightflow-signature"),
                }
            )
            self.send_response(status)
            self.end_headers()

        def log_message(self, *a: Any) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/alerts", got
    finally:
        srv.shutdown()


@pytest.fixture(scope="module")
def hook() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    with webhook() as h:
        yield h


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory, hook: Any) -> Iterator[Any]:
    """RST pack with net_sales published as a company aggregate, an export grant for area
    managers (cap 2 rows) and alerts delivered to a loopback webhook."""
    import os

    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    class Published:  # the pack, with net_sales published before the model is first loaded
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        def model_with_golden_tests(self, ds: Any) -> str:
            return self._inner.model_with_golden_tests(ds).replace(
                "- id: net_sales\n", "- id: net_sales\n  visibility: company_aggregate_allowed\n", 1
            )

    pack = Published(load_pack("rst"))
    os.environ["IF_TEST_ALERT_SECRET"] = "alert-secret"
    e = build(pack, tmp_path_factory.mktemp("sec") / "env")
    pol = e.workdir / "policy.yaml"
    pol.write_text(pol.read_text().replace("  grants:\n", "  grants:\n" + EXPORT_GRANT, 1))
    cfg = e.workdir / "insightflow.yaml"
    doc = yaml.safe_load(cfg.read_text())
    doc["insightflow"]["observability"] = {"alerts": {"webhook_url": hook[0], "secret_env": "IF_TEST_ALERT_SECRET", "dedupe_seconds": 3600}}  # fmt: skip
    doc["insightflow"]["cache"]["max_mb"] = 0
    cfg.write_text(yaml.safe_dump(doc, sort_keys=False))
    e.client.reload()
    yield e
    e.close()


def ask(env: Any, persona: str, q: str) -> Any:
    return env.client.ask(q, env.principal(persona), now=env.now)


def last_month(scope: str = "principal", metric: str = "net_sales") -> IRDocument:
    t = TimeSpec(range=RelativeRange(unit="month", offset=-1))
    return IRDocument(root="n1", nodes={"n1": MetricQuery(metrics=(metric,), time=t, scope=scope)})


# -- SEC2-06 differencing -----------------------------------------------------------------


def test_company_total_minus_own_scope_raises_one_alert(env: Any, hook: Any) -> None:
    _url, got = hook
    got.clear()
    mgr = env.principal("manager")
    company = env.client.execute_document(last_month("company"), mgr, now=env.now)
    assert company.status == "answered"  # published, so allowed (OH-04)
    assert not [
        e
        for e in env.client.audit_events(env.certifier(), 50)
        if e["action"] == "security.differencing"
    ]
    own = ask(env, "manager", "net sales last month")  # the whole visible scope, same window
    assert own.status == "answered"
    found = [
        e
        for e in env.client.audit_events(env.certifier(), 50)
        if e["action"] == "security.differencing"
    ]
    assert len(found) == 1
    p = found[0]["payload"]
    assert (
        p["user_id"] == "mgr.south" and p["metric"] == "net_sales" and p["hidden"] == {"outlet": 3}
    )
    env.client.alerts.flush()
    assert len(got) == 1
    body = got[0]["body"]
    assert body["kind"] == "security.differencing" and body["severity"] == "critical"
    assert "net sales" not in json.dumps(body).lower().replace("net_sales", "")  # no question text
    expected = "sha256=" + hmac.new(b"alert-secret", got[0]["raw"], hashlib.sha256).hexdigest()
    assert got[0]["sig"] == expected
    # The same pair again is neither re-audited nor re-alerted.
    ask(env, "manager", "net sales last month")
    env.client.alerts.flush()
    assert (
        len(
            [
                e
                for e in env.client.audit_events(env.certifier(), 80)
                if e["action"] == "security.differencing"
            ]
        )
        == 1
    )
    assert len(got) == 1
    # The ask audit carries the observations, so a scan across processes finds it too.
    from insightflow.cli.main import main

    assert (
        main(["security", "differencing", "--config", str(env.workdir / "insightflow.yaml")]) == 2
    )


def test_no_alert_for_unscoped_filtered_or_large_hidden_groups(env: Any) -> None:
    before = len(
        [
            e
            for e in env.client.audit_events(env.certifier(), 200)
            if e["action"] == "security.differencing"
        ]
    )
    vp = env.principal("vp")  # unscoped: nothing is hidden from them
    env.client.execute_document(last_month("company"), vp, now=env.now)
    ask(env, "vp", "net sales last month")
    fl = env.principal("frontline")  # filtered query is not their whole scope
    env.client.execute_document(last_month("company", "net_sales"), fl, now=env.now)
    ask(env, "frontline", "net sales for Koramangala last month")
    after = len(
        [
            e
            for e in env.client.audit_events(env.certifier(), 200)
            if e["action"] == "security.differencing"
        ]
    )
    assert after == before
    # Large hidden groups are not small cells.
    m = DifferencingMonitor(min_group_size=3)
    obs = [Observation("net_sales", "w", "company"), Observation("net_sales", "w", "scope")]
    assert m.observe("t", "u", obs, {"outlet": 3}) == []
    assert len(m.observe("t", "u2", obs, {"outlet": 2})) == 1
    assert m.observe("t", "u3", obs, {"outlet": 0}) == []  # nothing hidden


def test_cached_answers_still_count(env: Any, tmp_path: Path) -> None:
    """A pair completed through a cache hit is still seen (observations are cached too)."""
    from insightflow import InsightFlow

    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    doc["insightflow"]["cache"] = {
        "engine": "duckdb",
        "path": str(tmp_path / "c.duckdb"),
        "max_mb": 16,
    }
    doc["insightflow"]["metadata"]["path"] = str(tmp_path / "catalog.db")
    env.client.backup(tmp_path / "catalog.db")
    (tmp_path / "i.yaml").write_text(yaml.safe_dump(doc))
    c = InsightFlow.from_config(tmp_path / "i.yaml").open()
    try:
        tl = env.principal("frontline")
        c.ask("net sales last month", tl, now=env.now)
        c.differencing = DifferencingMonitor(min_group_size=5)  # a fresh process's memory
        c._service.differencing = c.differencing  # type: ignore[union-attr]
        hit = c.ask("net sales last month", tl, now=env.now)
        assert hit.route == "cache"
        c.execute_document(last_month("company"), tl, now=env.now)
        found = [
            e
            for e in c.audit_events(env.certifier(), 50)
            if e["action"] == "security.differencing" and e["actor"] == tl.user_id
        ]
        assert len(found) == 1 and found[0]["payload"]["hidden"] == {"outlet": 4}
    finally:
        c.close()


# -- SEC2-10 exports ----------------------------------------------------------------------


def test_export_is_a_separate_permission(env: Any) -> None:
    r = ask(env, "vp", "net sales by outlet last month")  # sees every row, cannot export
    assert r.status == "answered" and r.data.rows
    assert "export" not in {a.type for a in r.actions}
    with pytest.raises(AuthError) as e:
        env.client.export(env.principal("vp"), r.request_id)
    assert e.value.code == "IF-AUTH-EXPORT"
    ev = env.client.audit_events(env.certifier(), 5)
    assert any(x["action"] == "export" and x["outcome"] == "denied" for x in ev)


def test_export_rows_watermark_cap_and_audit(env: Any) -> None:
    mgr = env.principal("manager")
    r = ask(env, "manager", "net sales by outlet last month")
    assert "export" in {a.type for a in r.actions}
    out = env.client.export(mgr, r.request_id, fmt="csv")
    text = out.body.decode()
    head = [ln for ln in text.splitlines() if ln.startswith("# ")]
    marks = dict(ln[2:].split(": ", 1) for ln in head)
    assert marks["exported_by"] == "mgr.south" and marks["tenant"] == mgr.tenant_id
    assert marks["insightflow_export"] == out.export_id and marks["request_id"] == r.request_id
    data = "\n".join(ln for ln in text.splitlines() if not ln.startswith("# ")) + "\n"
    rows = list(csv.reader(io.StringIO(data)))
    assert rows[0] == list(r.data.columns)
    assert [tuple(x) for x in rows[1:]] == [tuple(str(v) for v in row) for row in r.data.rows]
    assert out.rows == 2 and out.truncated is False  # manager sees exactly two outlets
    assert hashlib.sha256(data.encode()).hexdigest() == out.data_sha256
    ev = next(
        x
        for x in env.client.audit_events(env.certifier(), 10)
        if x["action"] == "export" and x["outcome"] == "exported"
    )
    assert (
        ev["payload"]["data_sha256"] == out.data_sha256
        and ev["payload"]["export_id"] == out.export_id
    )
    # Over the cap: truncated to 2 rows and says so.
    r2 = ask(env, "manager", "orders by channel last month")
    assert len(r2.data.rows) > 2
    out2 = env.client.export(mgr, r2.request_id, fmt="json")
    doc = json.loads(out2.body)
    assert len(doc["rows"]) == 2 and doc["watermark"]["truncated"] is True and out2.truncated
    assert doc["watermark"]["row_cap"] == 2


def test_export_ownership_and_unsupported_answers(env: Any) -> None:
    r = ask(env, "manager", "net sales last month")
    with pytest.raises(RequestError) as e:  # another principal's answer looks unknown
        env.client.export(env.principal("vp"), r.request_id)
    assert e.value.code == "IF-REQUEST-UNKNOWN"
    with pytest.raises(RequestError) as e:
        env.client.export(env.principal("manager"), "0" * 32)
    assert e.value.code == "IF-REQUEST-UNKNOWN"
    doc_answer = ask(env, "manager", "What is the food cost limit in the kitchen SOP?")
    with pytest.raises(RequestError) as e:
        env.client.export(env.principal("manager"), doc_answer.request_id)
    assert e.value.code == "IF-REQUEST-EXPORT-UNSUPPORTED"


def test_export_neutralizes_spreadsheet_formulas() -> None:
    for bad in ('=HYPERLINK("http://x")', "+1+1", "-2+3", "@SUM(A1)", "\tcmd", "\rx"):
        assert safe_cell(bad).startswith("'"), bad
    assert safe_cell(-5) == -5 and safe_cell("Koramangala") == "Koramangala"
    body, _ = render("csv", ["outlet", "v"], [["=cmd|' /C calc'!A0", -3]], {"exported_by": "u"})
    assert "'=cmd" in body.decode() and ",-3" in body.decode()


def test_export_over_http(env: Any) -> None:
    pytest.importorskip("starlette")
    from insightflow.integrations.sidecar import create_app
    from insightflow.integrations.tokens import sign_context_token
    from tests.integration.sidecar.server import running

    secret = b"e" * 48
    r = ask(env, "manager", "net sales by outlet last month")
    import urllib.error
    import urllib.request

    with running(create_app(env.client, secrets=[secret], now=lambda: env.now)) as base:

        def get(persona: str, rid: str, fmt: str = "csv") -> Any:
            tok = sign_context_token(env.principal(persona), secret)
            req = urllib.request.Request(
                f"{base}/v1/answers/{rid}/export?format={fmt}",
                headers={"authorization": f"Bearer {tok}"},
            )
            return urllib.request.urlopen(req, timeout=30)

        with get("manager", r.request_id) as resp:
            assert resp.status == 200 and resp.headers["content-type"].startswith("text/csv")
            assert resp.headers["content-disposition"].startswith("attachment;")
            assert resp.headers["x-insightflow-export-id"] and b"mgr.south" in resp.read()
        for persona, rid, fmt, status in (
            ("vp", r.request_id, "csv", 404),
            ("manager", r.request_id, "xml", 400),
        ):
            with pytest.raises(urllib.error.HTTPError) as e:
                get(persona, rid, fmt)
            assert e.value.code == status
        vp_answer = ask(env, "vp", "net sales by outlet last month")
        with pytest.raises(urllib.error.HTTPError) as e:
            get("vp", vp_answer.request_id)
        assert (
            e.value.code == 403 and json.loads(e.value.read())["error"]["code"] == "IF-AUTH-EXPORT"
        )


def test_scan_events_across_processes() -> None:
    ev = [
        {"tenant_id": "t", "actor": "a", "payload": {"differencing": {"observations": [["m", "w", "company"]], "hidden": {"outlet": 2}}}},
        {"tenant_id": "t", "actor": "b", "payload": {"differencing": {"observations": [["m", "w", "scope"]], "hidden": {"outlet": 2}}}},
        {"tenant_id": "t", "actor": "a", "payload": {"differencing": {"observations": [["m", "w2", "scope"]], "hidden": {"outlet": 2}}}},
        {"tenant_id": "t", "actor": "a", "payload": {"differencing": {"observations": [["m", "w", "scope"]], "hidden": {"outlet": 2}}}},
        {"tenant_id": "t", "actor": "a", "payload": {}},
    ]  # fmt: skip
    found = scan_events(ev, min_group_size=5)
    assert [(f.user_id, f.window) for f in found] == [("a", "w")]


# -- ZC-OPS-04 alert sink -----------------------------------------------------------------


def test_alert_sink_dedupe_severity_retries_and_overflow() -> None:
    with webhook() as (url, got):
        sink = AlertSink(
            webhook_url=url, min_severity="warning", dedupe_seconds=60, sleep=lambda s: None
        )
        assert sink.emit("k", "warning", "one", {"password": "hunter2", "n": 1}) is True
        assert sink.emit("k", "warning", "one") is False  # deduplicated
        sink.emit("k", "info", "below the webhook threshold")
        sink.emit("k", "critical", "two")
        sink.flush()
        assert [g["body"]["summary"] for g in got] == ["one", "two"]
        assert got[0]["body"]["details"]["password"] == "***" and got[0]["sig"] is None
        assert (sink.delivered, sink.suppressed) == (2, 1)
        sink.close()
    with webhook(status=500) as (url, got):
        sink = AlertSink(webhook_url=url, sleep=lambda s: None)
        sink.emit("k", "critical", "fails")
        sink.flush()
        sink.close()
        assert len(got) == 3 and sink.failed == 1  # three attempts, then counted as failed
    blocked = AlertSink(webhook_url="http://127.0.0.1:9/x", max_queue=1, sleep=lambda s: None)
    blocked._start = lambda: None  # type: ignore[method-assign]  # no worker: the queue fills
    for i in range(3):
        blocked.emit("k", "critical", f"a{i}")
    assert blocked.dropped == 2  # bounded, never blocks the caller


def test_remote_alert_webhook_is_refused_under_zero_cost(tmp_path: Path) -> None:
    from insightflow.config.loader import load_mapping

    doc = {
        "insightflow": {"observability": {"alerts": {"webhook_url": "https://hooks.example.com/x"}}}
    }
    with pytest.raises(ConfigError) as e:
        load_mapping(doc, tmp_path / "insightflow.yaml")
    assert "observability.alerts.webhook_url" in str(e.value)
