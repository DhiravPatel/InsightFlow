"""CLI (eval run, pack lint/generate, calibration install) and calibration persistence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from insightflow.api.client import InsightFlow
from insightflow.cli.main import main
from insightflow.confidence.calibration import Calibration
from insightflow.errors import AuthError


def test_pack_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["pack", "lint", "rst"]) == 0
    assert "0 error(s)" in capsys.readouterr().out
    assert main(["pack", "generate", "rtl", "--out", str(tmp_path)]) == 0
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["pack"] == "rtl" and manifest["row_counts"]["transactions"] > 0
    assert (tmp_path / "rtl.sqlite").exists() and (tmp_path / "rtl.duckdb").exists()


def test_eval_cli_report_and_regression_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "report"
    # GC-RST-0171 (Hinglish follow-up whose first turn names no metric) still fails: the
    # guard needs one failing case. (GC-RST-0163, used before, passes since M25.)
    args = ["eval", "run", "--pack", "rst", "--case", "GC-RST-000", "--case", "GC-RST-0171",
            "--out", str(out), "--workdir", str(tmp_path / "work")]  # fmt: skip
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "ACC-T01" in text and "Paid calls | 0" in text
    outcomes = json.loads((out / "outcomes.json").read_text())
    assert outcomes["GC-RST-0001|en"] is True
    assert main([*args, "--baseline", str(out / "outcomes.json")]) == 0  # no regressions
    failing = next(k for k, v in outcomes.items() if not v)
    tampered = tmp_path / "baseline.json"
    tampered.write_text(json.dumps({**outcomes, failing: True}))
    assert main([*args, "--baseline", str(tampered)]) == 1  # EV-05 blocks
    waivers = tmp_path / "waivers.txt"
    waivers.write_text(f"# reason: known failure, see PROGRESS\n{failing}\n")
    assert main([*args, "--baseline", str(tampered), "--waivers", str(waivers)]) == 0


def test_calibration_install_persists_and_requires_governance(app: Any, tmp_path: Path) -> None:
    # 200 correct answers: enough evidence for "high" (ADR-065; 40 would be capped at medium).
    cal = Calibration.fit([("semantic", 0.765, 1)] * 200 + [("semantic", 0.5, 0)] * 40)
    with pytest.raises(AuthError):
        app.client.install_calibration(app.ceo, cal, source="test")
    version = app.client.install_calibration(app.gov, cal, source="test")
    assert version == cal.version
    assert app.ask("orders by city last month").confidence.calibrated is True
    events = app.client.audit_events(app.gov)
    assert any(e["action"] == "calibration.install" for e in events)
    reopened = InsightFlow.from_config(app.config_path).open()  # loaded from the store
    try:
        r = reopened.ask("orders by daypart last month", app.ceo, now=app.now)
        assert r.confidence.calibrated is True and r.confidence.band == "high"
    finally:
        reopened.close()
    path = tmp_path / "cal.json"
    path.write_text(cal.to_json())
    assert main(["calibration", "install", str(path), "--config", str(app.config_path),
                 "--tenant", "acme", "--user", "gov", "--role", "governance"]) == 0  # fmt: skip


def test_documents_cli(app: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    d = tmp_path / "docs"
    d.mkdir()
    (d / "sop.md").write_text(
        "---\nid: sop\ncollection: sop\ntitle: SOP\n---\n## §1 Rule\n\nOpen at 9.\n"
    )
    base = [
        "--config",
        str(app.config_path),
        "--tenant",
        "acme",
        "--user",
        "gov",
        "--role",
        "governance",
    ]
    assert main(["documents", "ingest", str(d), *base]) == 0
    assert "1 added" in capsys.readouterr().out
    assert main(["documents", "ingest", str(d), *base]) == 0
    assert "1 unchanged" in capsys.readouterr().out  # content-hash refresh
    assert main(["documents", "list", *base]) == 0
    assert "sop v1 [current] sop" in capsys.readouterr().out
    assert main(["documents", "list", "--config", str(app.config_path), "--tenant", "acme",
                 "--user", "ceo", "--role", "ceo"]) == 1  # governance only  # fmt: skip
