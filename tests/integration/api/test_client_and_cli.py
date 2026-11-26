"""Client lifecycle and the end-to-end Phase 1 flow through the API and the CLI."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from insightflow import InsightFlow, UserContext
from insightflow.api.client import State
from insightflow.cli.main import main
from insightflow.errors import AuthError, ConfigError, RuntimeStateError, SemanticModelError
from tests.conftest import write_config

OWNER = UserContext(tenant_id="acme", user_id="finance@example.invalid", timezone="Asia/Kolkata")
OPS = UserContext(tenant_id="acme", user_id="ops@example.invalid", timezone="Asia/Kolkata")
OTHER = UserContext(tenant_id="acme", user_id="someone@example.invalid", timezone="Asia/Kolkata")
IR = {"root": "n1", "nodes": {"n1": {"node": "MetricQuery", "metrics": ["net_sales", "aov"],
      "dimensions": ["outlet"], "time": {"range": {"kind": "relative", "unit": "month", "offset": -1}}}}}  # fmt: skip


@pytest.fixture
def setup(tmp_path: Path, rst: Any, rst_yaml: str) -> tuple[Path, Path]:
    model = tmp_path / "model.yaml"
    model.write_text(rst_yaml, encoding="utf-8")
    cfg = write_config(tmp_path, rst, semantic={"paths": [str(model)]})
    return cfg, model


def test_lifecycle(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    client = InsightFlow.from_config(cfg)
    assert client.state is State.CREATED
    with pytest.raises(RuntimeStateError):
        client.check_source("pos")
    with client:
        assert client.state is State.OPEN
        assert client.open() is client  # idempotent
    assert client.state is State.CLOSED
    client.close()  # idempotent
    with pytest.raises(RuntimeStateError) as e:
        client.open()
    assert e.value.code == "IF-RUNTIME-CLOSED"


def test_reload_keeps_old_config_on_error(setup: tuple[Path, Path]) -> None:
    cfg, _ = setup
    with InsightFlow.from_config(cfg) as client:
        good = cfg.read_text()
        cfg.write_text(good.replace("profile", "x") + "\n  models: {default_provider: openai}\n")
        with pytest.raises(ConfigError):
            client.reload()
        assert client.config.config.models.default_provider == "none"
        cfg.write_text(
            good.replace("insightflow:", "insightflow:\n  runtime: {max_result_rows: 77}")
        )
        client.reload()
        assert client.config.config.runtime.max_result_rows == 77


def test_end_to_end_flow(setup: tuple[Path, Path]) -> None:
    cfg, _model = setup
    now = datetime(2026, 10, 15, 12, tzinfo=ZoneInfo("Asia/Kolkata"))
    with InsightFlow.from_config(cfg) as client:
        with pytest.raises(AuthError):
            client.discover(None, "pos")  # type: ignore[arg-type]
        report = client.check_source("pos")
        assert report.session_read_only
        d = client.discover(OWNER, "pos")
        assert (d.version, d.created) == (1, True)
        assert client.discover(OWNER, "pos").created is False
        rm = client.load_semantic_model(OWNER, source_id="pos")
        assert "net_sales" in rm.metrics
        compiled = client.compile(OWNER, IR, source_id="pos", now=now)
        assert not compiled["n1"].certified
        with pytest.raises(AuthError):
            client.certify(OTHER, "net_sales")  # not the owner, no certifier role
        # Owners only test/certify their own metrics (orders belongs to ops).
        finance_runs = client.run_golden_tests(OWNER, "pos")
        assert {o.metric_id for o in finance_runs} == {"net_sales", "aov"}
        with pytest.raises(AuthError):
            client.run_golden_tests(OWNER, "pos", ["orders"])
        ops_runs = client.run_golden_tests(OPS, "pos", ["orders"])
        assert all(o.passed for o in finance_runs + ops_runs)
        client.certify(OWNER, "net_sales")
        with pytest.raises(SemanticModelError):
            client.certify(OWNER, "aov")  # component orders not yet certified
        client.certify(OPS, "orders")
        client.certify(OWNER, "aov")
        assert client.compile(OWNER, IR, source_id="pos", now=now)["n1"].certified
        duck = client.compile(OWNER, IR, source_id="pos_duck", now=now)["n1"]
        assert duck.dialect == "duckdb" and duck.certified
        # Tenant isolation: another tenant sees no catalog, no model, no approvals.
        globex = UserContext(tenant_id="globex", user_id="finance@example.invalid")
        assert client.catalog(globex, "pos") is None
        # The configured model is deployment-wide, but approvals are tenant-scoped.
        assert not client.compile(globex, IR, source_id="pos", now=now)["n1"].certified
        backup = client.backup(cfg.parent / "bk" / "catalog.db")
        assert backup.exists()


def test_cli_flow(setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    cfg, _model = setup
    base = ["--config", str(cfg), "--tenant", "acme", "--user", "finance@example.invalid",
            "--timezone", "Asia/Kolkata"]  # fmt: skip
    assert main(["migrate", "--config", str(cfg), "--dry-run"]) == 0
    from insightflow.catalog.store import builtin_migrations

    assert f"would apply {len(builtin_migrations())} migration(s)" in capsys.readouterr().out
    assert main(["connect", *base, "--source", "pos", "--read-only-check"]) == 0
    assert "session read-only = True" in capsys.readouterr().out
    assert main(["discover", *base, "--source", "pos"]) == 0
    out = capsys.readouterr().out
    assert "7 tables" in out and "customers.email" not in out and "email(email)" in out
    assert main(["lint", *base, "--source", "pos"]) == 0
    assert "0 errors" in capsys.readouterr().out
    ir = cfg.parent / "q.json"
    ir.write_text(json.dumps(IR))
    assert (
        main(
            [
                "compile",
                *base,
                "--source",
                "pos",
                "--ir",
                str(ir),
                "--now",
                "2026-10-15T12:00:00+05:30",
            ]
        )
        == 0
    )
    printed = json.loads(capsys.readouterr().out)
    assert printed["dialect"] == "sqlite" and ":p1" in printed["sql"]
    assert main(["metric-test", *base, "--source", "pos"]) == 0
    assert "6 golden tests, 0 failed" in capsys.readouterr().out  # only metrics this user owns
    assert main(["certify", *base, "--metric", "net_sales"]) == 0
    assert "certified net_sales v1" in capsys.readouterr().out
    other = [*base[:4], "--user", "intruder", *base[6:]]
    assert main(["certify", *other, "--metric", "orders"]) == 1
    assert "IF-AUTH-GOVERNANCE" in capsys.readouterr().err
    assert main(["backup", *base, "--dest", str(cfg.parent / "b.db")]) == 0
    assert main(["doctor", "--sizing"]) == 0
    assert "host profile" in capsys.readouterr().out


def test_cli_reports_lint_errors(
    tmp_path: Path, rst: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("semantic_model: {id: x, version: 1}\nmetrics:\n  - {id: m, label: M, type: sum, "
                   "expression: 'UPPER(t.x)', unit: count, entity: t}\n", encoding="utf-8")  # fmt: skip
    cfg = write_config(tmp_path, rst)
    assert main(["lint", "--config", str(cfg), "--semantic", str(bad)]) == 1
    err = capsys.readouterr().err
    assert "IF-SEM-INVALID" in err and "Upper is not allowed" in err


def test_cli_phase2_commands(
    tmp_path: Path, rst: Any, rst_yaml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.conftest import App

    app = App(tmp_path, rst, rst_yaml)
    app.client.close()
    cfg = str(app.config_path)
    gov = ["--config", cfg, "--tenant", "acme", "--user", "gov", "--role", "governance"]
    mgr = ["--config", cfg, "--tenant", "acme", "--user", "south.mgr", "--role", "area_manager",
           "--timezone", "Asia/Kolkata"]  # fmt: skip
    assert main(["index-values", *gov, "--source", "pos"]) == 0
    assert "outlet: 5 values" in capsys.readouterr().out
    assert main(["ask", *mgr, "orders by outlet last month"]) == 0
    out = capsys.readouterr().out
    assert "[answered | route semantic" in out and "Bandra" not in out
    assert main(["ask", *mgr, "net sales by customer_name last month", "--json"]) in (0, 1)
    capsys.readouterr()
    assert main(["explain", *mgr, "why did orders drop"]) == 0
    assert '"route": "agentic"' in capsys.readouterr().out
    assert (
        main(
            [
                "ask",
                "--config",
                cfg,
                "--tenant",
                "acme",
                "--user",
                "x",
                "--role",
                "intern",
                "orders today",
            ]
        )
        == 1
    )
    assert "not available to you" in capsys.readouterr().out
    assert main(["audit-verify", "--config", cfg]) == 0
    assert "intact" in capsys.readouterr().out
