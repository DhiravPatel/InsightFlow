"""CLI for the feedback loop: feedback triage, fix propose/approve/list, corpus add/replay."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow.cli.main import main


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[tuple[Any, str]]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("rst"), tmp_path / "env")
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    doc["insightflow"]["cache"]["path"] = str(tmp_path / "cli-cache.duckdb")
    path = tmp_path / "insightflow.yaml"
    path.write_text(yaml.safe_dump(doc))
    yield env, str(path)
    env.close()


TENANT = "eval"  # the pack environment's tenant (insightflow.eval.environment.TENANT)


def who(user: str) -> list[str]:
    return ["--tenant", TENANT, "--user", user, "--role", "governance"]


def test_cli_feedback_to_active_fix(
    setup: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env, cfg = setup
    assert env.certifier().tenant_id == TENANT
    vp = env.principal("vp")
    r = env.client.ask("takings last month", vp, now=env.now)
    env.client.record_feedback(
        vp, r.request_id, "down", reason="wrong_metric", corrected="net sales"
    )
    assert main(["feedback", "triage", "--config", cfg, *who("owner_a")]) == 0
    out = capsys.readouterr().out
    assert (
        "wrong_metric" in out
        and "'takings last month'  -> net sales" in out
        and "1 clusters" in out
    )
    p = env.pack.meta["principals"]["vp"]
    fix_file = tmp_path / "fix.yaml"
    fix_file.write_text(yaml.safe_dump({
        "kind": "synonym",
        "payload": {"target_kind": "metric", "target_id": "net_sales", "term": "takings"},
        "case": {"question": "takings last month", "principal": {"tenant_id": TENANT, "user_id": p["user"], "roles": p["roles"], "timezone": "Asia/Kolkata"}, "expect": {"metric_ids": ["net_sales"]}},
        "request_ids": [r.request_id],
    }))  # fmt: skip
    assert main(["fix", "propose", "--config", cfg, "--file", str(fix_file), *who("owner_a")]) == 0
    fix_id = capsys.readouterr().out.split()[1]
    now = ["--now", env.now.isoformat()]
    assert (
        main(["fix", "approve", fix_id, "--config", cfg, *now, *who("owner_a")]) == 1
    )  # four-eyes
    assert "four-eyes" in capsys.readouterr().err
    assert main(["fix", "approve", fix_id, "--config", cfg, *now, *who("owner_b")]) == 0
    out = capsys.readouterr().out
    assert f"{fix_id}: active" in out and "regressions: none; fix case: pass" in out
    assert main(["fix", "list", "--config", cfg, "--status", "active", *who("owner_b")]) == 0
    assert fix_id in capsys.readouterr().out
    assert main(["corpus", "list", "--config", cfg, "--status", "active", *who("owner_b")]) == 0
    assert "'takings last month'" in capsys.readouterr().out
    assert main(["corpus", "replay", "--config", cfg, *now, *who("owner_b")]) == 0
    assert "1/1 cases pass (100.0%)" in capsys.readouterr().out


def test_cli_corpus_add_and_alerting_replay(
    setup: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env, cfg = setup
    p = env.pack.meta["principals"]["vp"]
    pr = {
        "tenant_id": TENANT,
        "user_id": p["user"],
        "roles": p["roles"],
        "timezone": "Asia/Kolkata",
    }
    f = tmp_path / "cases.yaml"
    f.write_text(yaml.safe_dump({"cases": [
        {"question": "covers last month", "principal": pr, "expect": {"certified": True}},
        {"question": "covers last month", "principal": pr, "expect": {"metric_ids": ["orders"]}},
    ]}))  # fmt: skip
    now = ["--now", env.now.isoformat()]
    assert main(["corpus", "add", "--config", cfg, "--file", str(f), *now, *who("gov")]) == 0
    out = capsys.readouterr().out
    assert ": active" in out and ": candidate (metrics" in out
    assert main(["corpus", "replay", "--config", cfg, *now, *who("gov")]) == 0
    capsys.readouterr()
    env.client.store().quarantine(TENANT, "metric", "covers", "test")  # certification lost
    assert main(["corpus", "replay", "--config", cfg, *now, *who("gov")]) == 2
    assert "ALERT regression" in capsys.readouterr().out
