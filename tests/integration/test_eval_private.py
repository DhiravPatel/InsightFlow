"""EV-06: private adopter cases run on the adopter's host; the report stays local."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow.cli.main import main


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Any:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path_factory.mktemp("ev06") / "env")
    e.client.close()
    return e


def principal(env: Any, persona: str) -> dict[str, Any]:
    p = env.pack.meta["principals"][persona]
    return {
        "tenant_id": env.certifier().tenant_id,
        "user_id": p["user"],
        "roles": p["roles"],
        "timezone": "Asia/Kolkata",
    }


def write_cases(env: Any, cases: list[dict[str, Any]], name: str = "mine.yaml") -> Path:
    d = env.workdir / "insightflow" / "eval"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(yaml.safe_dump({"cases": cases}, sort_keys=False))
    return d


def test_private_cases_run_locally_and_flag_regressions(
    env: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    now = env.now.isoformat()
    cases = [
        {"id": "sales_vp", "question": "net sales last month", "principal": principal(env, "vp"),
         "expect": {"metric_ids": ["net_sales"], "certified": True}, "now": now},
        {"id": "outlets_mgr", "question": "net sales by outlet last month", "principal": principal(env, "manager"),
         "expect": {"dimensions": ["outlet"]}, "now": now},
        {"id": "wrong_on_purpose", "question": "covers last month", "principal": principal(env, "vp"),
         "expect": {"metric_ids": ["orders"]}, "now": now},
    ]  # fmt: skip
    write_cases(env, cases)
    cfg = str(env.workdir / "insightflow.yaml")
    live_before = (env.workdir / "catalog.db").stat().st_mtime_ns
    assert main(["eval", "private", "--config", cfg]) == 0
    out = capsys.readouterr().out
    assert out.startswith("2/3 private cases passed (66.7%)") and "0 regressions" in out
    rep_dir = env.workdir / ".insightflow" / "eval-private"
    assert stat.S_IMODE(os.stat(rep_dir).st_mode) == 0o700
    for f in ("outcomes.json", "report.md"):
        assert stat.S_IMODE(os.stat(rep_dir / f).st_mode) == 0o600
    report = json.loads((rep_dir / "outcomes.json").read_text())
    assert {o["case_id"]: o["passed"] for o in report["outcomes"]} == {
        "sales_vp": True,
        "outlets_mgr": True,
        "wrong_on_purpose": False,
    }
    assert "metrics ['covers'] != ['orders']" in next(
        o["detail"] for o in report["outcomes"] if not o["passed"]
    )
    assert (
        env.workdir / "catalog.db"
    ).stat().st_mtime_ns == live_before  # sandbox: live store untouched
    baseline = env.workdir / "baseline.json"
    baseline.write_text((rep_dir / "outcomes.json").read_text())
    cases[0]["expect"] = {"metric_ids": ["orders"]}  # the data owner's expectation now fails
    write_cases(env, cases)
    assert main(["eval", "private", "--config", cfg, "--baseline", str(baseline)]) == 2
    assert "1 regressions" in capsys.readouterr().out
    assert "REGRESSION" in (rep_dir / "report.md").read_text()


def test_invalid_case_files_are_refused_with_the_file_name(
    env: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    d = write_cases(env, [{"question": "x", "principal": {"tenant_id": "t"}}], name="broken.yaml")
    try:
        assert main(["eval", "private", "--config", str(env.workdir / "insightflow.yaml")]) == 1
        assert "broken.yaml" in capsys.readouterr().err
    finally:
        (d / "broken.yaml").unlink()
    empty = env.workdir / "empty_cases"
    empty.mkdir()
    assert (
        main(
            [
                "eval",
                "private",
                "--config",
                str(env.workdir / "insightflow.yaml"),
                "--dir",
                str(empty),
            ]
        )
        == 1
    )
    assert "no *.yaml case files" in capsys.readouterr().err
