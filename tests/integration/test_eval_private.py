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


def run_cli(env: Any, *extra: str) -> int:
    return main(["eval", "private", "--config", str(env.workdir / "insightflow.yaml"), *extra])


def test_baseline_must_exist_and_be_an_outcomes_file(
    env: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cases(env, [{"id": "ok", "question": "net sales last month",
                       "principal": principal(env, "vp"), "now": env.now.isoformat()}])  # fmt: skip
    assert run_cli(env, "--baseline", str(env.workdir / "typo.json")) == 1
    assert "baseline 'typo.json' not found" in capsys.readouterr().err
    bad = env.workdir / "bad.json"
    for text in ("{}", "not json", '{"outcomes": [{"x": 1}]}'):
        bad.write_text(text)
        assert run_cli(env, "--baseline", str(bad)) == 1
        assert "not an eval-private outcomes.json" in capsys.readouterr().err


def test_a_regression_persists_when_the_report_is_its_own_baseline(
    env: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    case = {"id": "steady", "question": "net sales last month", "principal": principal(env, "vp"),
            "expect": {"metric_ids": ["net_sales"]}, "now": env.now.isoformat()}  # fmt: skip
    write_cases(env, [case])
    assert run_cli(env) == 0
    own = env.workdir / ".insightflow" / "eval-private" / "outcomes.json"
    write_cases(env, [{**case, "expect": {"metric_ids": ["orders"]}}])
    for _ in range(3):  # the failing run rewrites the baseline; the regression must not vanish
        assert run_cli(env, "--baseline", str(own)) == 2
        assert "1 regressions" in capsys.readouterr().out
    write_cases(env, [case])
    assert run_cli(env, "--baseline", str(own)) == 0  # it passes again: cleared


def test_a_date_only_now_is_read_in_the_principal_zone(
    env: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    day = env.now.date().isoformat()
    write_cases(env, [{"id": "dated", "question": "net sales last month",
                       "principal": principal(env, "vp"), "now": day,
                       "expect": {"metric_ids": ["net_sales"]}}])  # fmt: skip
    assert run_cli(env) == 0
    assert "1/1 private cases passed" in capsys.readouterr().out
    write_cases(env, [{"id": "cli_now", "question": "net sales last month",
                       "principal": principal(env, "vp"), "expect": {"metric_ids": ["net_sales"]}}])  # fmt: skip
    assert run_cli(env, "--now", day) == 0
    assert "1/1 private cases passed" in capsys.readouterr().out
    assert run_cli(env, "--now", "yesterday") == 1


def test_bad_principals_are_refused_at_load_with_the_case(
    env: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    for field, bad in (("timezone", "IST"), ("user_id", "area south"), ("locale", "en_IN")):
        p = {**principal(env, "vp"), field: bad}
        write_cases(env, [{"id": "fine", "question": "net sales last month",
                           "principal": principal(env, "vp")},
                          {"question": "net sales", "principal": p}])  # fmt: skip
        assert run_cli(env) == 1, field
        err = capsys.readouterr().err
        assert "mine.yaml: cases.1: principal:" in err, (field, err)


def test_derived_ids_include_tenant_and_roles(tmp_path: Path) -> None:
    from insightflow.eval.private import PrivateCaseError, load_cases

    base = {"tenant_id": "t1", "user_id": "admin", "roles": ["ops"], "timezone": "UTC"}
    cases = [{"question": "net sales", "principal": base},
             {"question": "net sales", "principal": {**base, "tenant_id": "t2"}},
             {"question": "net sales", "principal": {**base, "roles": ["finance"]}}]  # fmt: skip
    (tmp_path / "a.yaml").write_text(yaml.safe_dump({"cases": cases}))
    assert len({c["case_id"] for c in load_cases(tmp_path)}) == 3
    (tmp_path / "b.yaml").write_text(yaml.safe_dump({"cases": [cases[0]]}))
    with pytest.raises(PrivateCaseError) as e:
        load_cases(tmp_path)
    assert "a.yaml: cases.0" in str(e.value) and "b.yaml: cases.0" in str(e.value)


def test_out_dir_that_exists_keeps_its_permissions(
    env: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_cases(env, [{"id": "ok", "question": "net sales last month",
                       "principal": principal(env, "vp"), "now": env.now.isoformat()}])  # fmt: skip
    shared = tmp_path / "team-reports"
    shared.mkdir()
    os.chmod(shared, 0o755)
    assert run_cli(env, "--out", str(shared)) == 0
    assert stat.S_IMODE(os.stat(shared).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(shared / "report.md").st_mode) == 0o600


def test_eval_private_never_opens_the_live_answer_cache(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from insightflow.cache import answer_cache

    def refuse(*_a: Any, **_k: Any) -> None:
        raise AssertionError("eval private opened an answer cache")

    monkeypatch.setattr(answer_cache.AnswerCache, "__init__", refuse)
    write_cases(env, [{"id": "ok", "question": "net sales last month",
                       "principal": principal(env, "vp"), "now": env.now.isoformat()}])  # fmt: skip
    assert run_cli(env) == 0
    assert not list((env.workdir / ".insightflow").glob("cache.duckdb.corrupt-*"))


def test_adopters_fit_a_calibration_from_their_own_cases(
    env: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """ACC-M16: a deployment calibrates on its own approved cases. Too few cases: no file."""
    vp = principal(env, "vp")
    now = env.now.isoformat()
    write_cases(
        env, [{"id": "few", "question": "net sales last month", "principal": vp, "now": now}]
    )
    out = tmp_path / "cal.json"
    assert run_cli(env, "--fit-calibration", str(out)) == 0
    assert "calibration not fitted" in capsys.readouterr().out and not out.exists()
    good = [
        "net sales last month",
        "orders last month",
        "net sales by outlet last month",
        "orders by channel last month",
        "aov last month",
        "covers last month",
    ]
    cases = []
    for i in range(30):  # 30 that hold and 12 whose expectation is wrong on purpose
        q = good[i % len(good)]
        cases.append({"id": f"ok{i}", "question": q, "principal": vp, "now": now})
    for i in range(12):
        cases.append({"id": f"bad{i}", "question": "net sales last month", "principal": vp,
                      "now": now, "expect": {"metric_ids": ["orders"]}})  # fmt: skip
    write_cases(env, cases)
    assert run_cli(env, "--fit-calibration", str(out)) == 0
    text = capsys.readouterr().out
    assert "calibration fitted for semantic" in text and out.exists()
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600
    doc = json.loads(out.read_text())
    assert doc["source"].startswith("private cases") and doc["support"]["semantic"] == 42
    assert main(["calibration", "install", str(out), "--config", str(env.workdir / "insightflow.yaml"),
                 "--tenant", env.certifier().tenant_id, "--user", "governance", "--role", "governance"]) == 0  # fmt: skip
