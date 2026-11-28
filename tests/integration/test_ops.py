"""Operations (Part VIII.8): metrics endpoint (ZC-OPS-03), credential rotation on SIGHUP or
``reload_secrets()`` (ZC-OPS-05), and the redacted bug report bundle (ZC-OPS-08)."""

from __future__ import annotations

import json
import os
import signal
import socket
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow import InsightFlow
from insightflow.catalog.connectors.base import dsn_reference, resolve_dsn
from insightflow.cli.main import main
from insightflow.errors import ConnectorError
from insightflow.obs.metrics import Registry

ROOT = Path(__file__).resolve().parents[2]
SECRET = b"o" * 48


# -- metrics ----------------------------------------------------------------------------


def test_registry_renders_prometheus_text() -> None:
    r = Registry()
    r.inc("insightflow_ask_total", status="answered", route="semantic")
    r.inc("insightflow_ask_total", status="answered", route="semantic")
    r.inc("insightflow_source_errors_total", code='IF-"x"\n')
    for v in (0.003, 0.2, 7.0, 100.0):
        r.observe("insightflow_ask_duration_seconds", v, route="semantic")
    r.gauge("insightflow_build_info", lambda: [((("version", "9.9"),), 1.0)])
    r.gauge("insightflow_answer_cache_bytes", lambda: 1 / 0)  # a broken gauge is skipped
    text = r.render()
    assert "# TYPE insightflow_ask_total counter" in text
    assert 'insightflow_ask_total{route="semantic",status="answered"} 2' in text
    assert 'insightflow_source_errors_total{code="IF-\\"x\\"\\n"} 1' in text
    assert 'insightflow_ask_duration_seconds_bucket{route="semantic",le="0.005"} 1' in text
    assert 'insightflow_ask_duration_seconds_bucket{route="semantic",le="0.25"} 2' in text
    assert 'insightflow_ask_duration_seconds_bucket{route="semantic",le="60"} 3' in text
    assert 'insightflow_ask_duration_seconds_bucket{route="semantic",le="+Inf"} 4' in text
    assert 'insightflow_ask_duration_seconds_count{route="semantic"} 4' in text
    assert 'insightflow_build_info{version="9.9"} 1' in text
    assert not any(ln.startswith("insightflow_answer_cache_bytes") for ln in text.splitlines())
    assert text.endswith("\n")


def _copy_config(env: Any, w: Path, **changes: Any) -> Path:
    """A config for a second client on its own copy of the env's metadata store."""
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    cfg = doc["insightflow"]
    store = w / "catalog.db"
    if not store.exists():
        env.client.backup(store)
    cfg["metadata"]["path"] = str(store)
    cfg["cache"] = {"engine": "duckdb", "path": str(w / "cache.duckdb"), "max_mb": 0}
    for k, v in changes.items():
        cfg[k] = v
    path = w / "insightflow.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return path


def test_ask_metrics_and_the_sidecar_endpoint(kit_env: Any, tmp_path: Path) -> None:
    pytest.importorskip("starlette")
    from insightflow.integrations.sidecar import create_app
    from tests.integration.sidecar.server import running

    env = kit_env
    cfg = _copy_config(env, tmp_path, observability={"metrics_endpoint": True})
    client = InsightFlow.from_config(cfg).open()
    try:
        vp = env.principal("vp")
        assert client.ask("net sales last month", vp, now=env.now).status == "answered"
        client.ask("drop table bills", vp, now=env.now)
        m = client.metrics
        assert m.value("insightflow_ask_total", status="answered", route="semantic") == 1
        assert sum(v for (n, _), v in m._counters.items() if n == "insightflow_ask_total") == 2
        import urllib.request

        with running(create_app(client, secrets=[SECRET])) as base:
            with urllib.request.urlopen(base + "/v1/metrics", timeout=30) as r:
                body = r.read().decode()
                assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
            assert 'insightflow_ask_total{route="semantic",status="answered"} 1' in body
            assert 'insightflow_build_info{version="0.1.0"} 1' in body
            assert "mgr.south" not in body and "vp.ops" not in body and "net sales" not in body
            req = urllib.request.Request(base + "/v1/metrics", headers={"origin": "http://x"})
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=30)
            assert e.value.code == 403
        with running(create_app(env.client, secrets=[SECRET])) as base:  # endpoint off
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(base + "/v1/metrics", timeout=30)
            assert e.value.code == 404
    finally:
        client.close()


# -- secret files and rotation ----------------------------------------------------------


def test_secretfile_references(tmp_path: Path) -> None:
    f = tmp_path / "db.dsn"
    f.write_text("postgresql://u:hunter2@127.0.0.1:5432/db\n")
    assert resolve_dsn("secretfile:db.dsn", tmp_path) == "postgresql://u:hunter2@127.0.0.1:5432/db"
    assert dsn_reference("secretfile:db.dsn") == "secretfile:db.dsn"
    for content in ("", "env:OTHER", "secretfile:loop"):
        f.write_text(content)
        with pytest.raises(ConnectorError) as e:
            resolve_dsn("secretfile:db.dsn", tmp_path)
        assert e.value.code == "IF-CONN-DSN-MISSING"
    with pytest.raises(ConnectorError) as e:
        resolve_dsn("secretfile:missing.dsn", tmp_path)
    assert "missing.dsn" in str(e.value) and str(tmp_path) not in str(e.value)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX only")
def test_sighup_rereads_credentials_without_restart(kit_env: Any, tmp_path: Path) -> None:
    pytest.importorskip("uvicorn")
    from insightflow.integrations.tokens import sign_context_token
    from tests.integration.sidecar.server import call

    env = kit_env
    secret_file = tmp_path / "pos.dsn"
    secret_file.write_text(str(env.sqlite_path))
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    conns = [c for c in doc["insightflow"]["connectors"] if c["id"] == "pos"]
    conns[0]["dsn"] = f"secretfile:{secret_file}"
    cfg = _copy_config(env, tmp_path, connectors=conns)
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "insightflow.cli.main", "sidecar", "--config", str(cfg), "--port", str(port)],
        cwd=ROOT, env={**os.environ, "IF_SIDECAR_SECRET": SECRET.decode()},
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                if call(base, "GET", "/v1/health")[0] == 200:
                    break
            except OSError:
                pass
            assert time.monotonic() < deadline and proc.poll() is None, proc.stderr
            time.sleep(0.2)
        tok = sign_context_token(env.principal("vp"), SECRET, ttl_s=600)

        def ask() -> dict[str, Any]:
            status, _h, body = call(
                base, "POST", "/v1/ask", token=tok, body={"question": "net sales last month"}
            )
            assert status == 200, body
            return dict(body)

        def until(pred: Any) -> dict[str, Any]:
            end = time.monotonic() + 20
            while True:
                r = ask()
                if pred(r) or time.monotonic() > end:
                    return r
                time.sleep(0.2)

        first = ask()
        assert first["status"] != "failed"
        down = "The data source could not answer this query."
        secret_file.write_text(str(tmp_path / "rotated-away.sqlite"))  # rotated, no signal yet
        assert ask()["answer"] == first["answer"]  # still on the old credential
        proc.send_signal(signal.SIGHUP)
        assert until(lambda r: r["answer"] == down)["answer"] == down  # re-read: new one used
        secret_file.write_text(str(env.sqlite_path))
        proc.send_signal(signal.SIGHUP)
        back = until(lambda r: r["status"] == first["status"] and r["answer"] == first["answer"])
        assert back["answer"] == first["answer"]
        cfg.write_text("insightflow: [not, a, mapping")  # a broken reload keeps the old config
        proc.send_signal(signal.SIGHUP)
        time.sleep(1.0)
        assert proc.poll() is None and ask()["answer"] == first["answer"]
    finally:
        proc.terminate()
        proc.wait(30)


# -- bug report -------------------------------------------------------------------------


def test_bugreport_is_useful_and_redacted(
    kit_env: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = kit_env
    monkeypatch.setenv("IF_TEST_DSN", "postgresql://svc:env-secret-value@10.0.0.9/prod")
    extra = [
        {
            "id": "warehouse",
            "kind": "postgres",
            "dsn": "postgresql://svc:hunter2@db.internal:5432/prod",
        },
        {"id": "replica", "kind": "mysql", "dsn": "env:IF_TEST_DSN"},
    ]
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    cfg = _copy_config(env, tmp_path, connectors=[*doc["insightflow"]["connectors"], *extra])
    out = tmp_path / "report.zip"
    assert main(["bugreport", "--config", str(cfg), "--out", str(out)]) == 0
    assert "review it before sharing" in capsys.readouterr().out
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    with zipfile.ZipFile(out) as z:
        assert sorted(z.namelist()) == ["README.txt", "config.redacted.yaml", "report.json"]
        blob = b"".join(z.read(n) for n in z.namelist()).decode()
        report = json.loads(z.read("report.json"))
        config = yaml.safe_load(z.read("config.redacted.yaml"))
    for secret in ("hunter2", "env-secret-value", "10.0.0.9", str(Path.home())):
        assert secret not in blob, secret
    import re

    for private in ("mgr.south", "vp.ops", "net sales", "Koramangala", env.certifier().tenant_id):
        assert not re.search(rf"\b{re.escape(private)}\b", blob), private
    refs = {c["id"]: c["dsn_ref"] for c in config["connectors"]}
    assert refs["replica"] == "env:IF_TEST_DSN" and refs["warehouse"].startswith(
        "postgresql://svc:***@"
    )
    assert report["store"]["integrity_check"] == "ok" and report["audit_chain_ok"] is True
    assert report["store"]["migrations"] == sorted(report["store"]["migrations"])
    assert report["store"]["row_counts"]["audit_events"] > 0
    assert report["versions"]["insightflow"] == "0.1.0" and report["zero_cost"]["ok"] is True
    assert main(["bugreport", "--config", str(cfg), "--out", str(out)]) == 1  # never overwrites


@pytest.fixture
def broken_store(kit_env: Any, tmp_path: Path) -> Path:
    cfg = _copy_config(kit_env, tmp_path)
    with (tmp_path / "catalog.db").open("r+b") as f:
        f.seek(0)
        f.write(os.urandom(4096))
    return cfg


def test_bugreport_works_when_the_store_is_corrupt(broken_store: Path, tmp_path: Path) -> None:
    out = tmp_path / "r.zip"
    assert main(["bugreport", "--config", str(broken_store), "--out", str(out)]) == 0
    with zipfile.ZipFile(out) as z:
        report = json.loads(z.read("report.json"))
    assert report["store"]["exists"] is True and report["audit_chain_ok"] is None
    assert "integrity_check" not in report["store"] or report["store"]["integrity_check"] != "ok"


def test_reload_secrets_is_reload(kit_env: Any, tmp_path: Path) -> None:
    client = InsightFlow.from_config(_copy_config(kit_env, tmp_path)).open()
    try:
        before = client.connector("pos")
        client.reload_secrets()
        assert client.connector("pos") is not before  # reconnects with re-read credentials
    finally:
        client.close()
