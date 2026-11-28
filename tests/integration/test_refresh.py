"""ZC-OPS-07: incremental document refresh in idle windows under a CPU cap."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from insightflow.api.refresh import IdleThrottle
from insightflow.cli.main import main
from insightflow.errors import AuthError
from insightflow.execute.coordinator import Admission


class FakeTime:
    def __init__(self) -> None:
        self.wall = 0.0
        self.cpu = 0.0

    def work(self, cpu_s: float) -> None:  # a file that burns CPU for cpu_s
        self.cpu += cpu_s
        self.wall += cpu_s

    def sleep(self, s: float) -> None:
        self.wall += s


def test_cpu_cap_is_enforced_by_sleeping() -> None:
    t = FakeTime()
    adm = Admission(4, 1000, 1.0)
    th = IdleThrottle(adm, max_cpu_percent=25, idle_after_s=0, clock=lambda: t.wall, cpu_clock=lambda: t.cpu, sleep=t.sleep)  # fmt: skip
    for _ in range(4):
        th()
        t.work(0.1)
    th.finish()
    assert th.files == 4
    assert th.slept_s == pytest.approx(1.2)  # each 0.1 s of CPU needs 0.3 s of rest at 25%
    assert th.cpu_s / th.wall_s == pytest.approx(0.25)
    th2 = IdleThrottle(adm, max_cpu_percent=100, idle_after_s=0, clock=lambda: t.wall, cpu_clock=lambda: t.cpu, sleep=t.sleep)  # fmt: skip
    th2()
    t.work(0.1)
    th2.finish()
    assert th2.slept_s == 0  # 100% never sleeps


def test_waits_for_an_idle_window_but_not_forever() -> None:
    adm = Admission(4, 1000, 1.0)
    quiet = IdleThrottle(adm, idle_after_s=0.05, max_idle_wait_s=5)
    time.sleep(0.06)
    quiet()
    assert quiet.waited_s < 0.06  # nothing was running: no wait
    release = threading.Event()

    def busy() -> None:
        with adm.slot("someone"):
            release.wait(5)

    th = threading.Thread(target=busy)
    th.start()
    try:
        while adm.in_flight == 0:
            time.sleep(0.01)
        capped = IdleThrottle(adm, idle_after_s=0.2, max_idle_wait_s=0.5)
        t0 = time.monotonic()
        capped()  # a query is running the whole time: waits up to the bound, then proceeds
        assert 0.45 <= time.monotonic() - t0 < 2 and capped.waited_s == pytest.approx(0.5, abs=0.05)
    finally:
        release.set()
        th.join()
    after = IdleThrottle(adm, idle_after_s=0.2, max_idle_wait_s=5)
    t0 = time.monotonic()
    after()  # the query ended: waits only until 0.2 s have passed since
    assert time.monotonic() - t0 < 1.0


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path_factory.mktemp("refresh") / "env")
    yield e
    e.close()


def test_refresh_is_incremental_capped_and_audited(env: Any) -> None:
    gov = env.certifier()
    docs = env.workdir / "docs"
    out = env.client.refresh_documents(gov, docs, max_cpu_percent=20, idle_after_s=0)
    rep = out.report
    assert rep.count("unchanged") == out.files > 0 and not rep.errors  # content hash: no work
    assert out.cpu_percent <= 20 + 1, out
    one = sorted(p for p in docs.rglob("*.md"))[0]
    one.write_text(one.read_text() + "\n\nAddendum: counted at close.\n")
    out2 = env.client.refresh_documents(gov, docs, max_cpu_percent=10, idle_after_s=0)
    assert out2.report.count("updated") == 1 and out2.cpu_percent <= 10 + 1
    ev = next(e for e in env.client.audit_events(gov, 5) if e["action"] == "documents.refresh")
    assert ev["payload"]["updated"] == 1 and ev["payload"]["max_cpu_percent"] == 10
    assert ev["payload"]["cpu_percent"] <= 11
    with pytest.raises(AuthError):
        env.client.refresh_documents(env.principal("vp"), docs)


def test_cli_refresh(env: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    gov = env.certifier()
    args = ["documents", "refresh", str(env.workdir / "docs"), "--config", str(env.workdir / "insightflow.yaml"),
            "--tenant", gov.tenant_id, "--user", gov.user_id, "--max-cpu-percent", "30", "--idle-after", "0"]  # fmt: skip
    for r in gov.roles:
        args += ["--role", r]
    env.client.close()
    try:
        assert main(args) == 0
    finally:
        from insightflow import InsightFlow

        env.client = InsightFlow.from_config(env.workdir / "insightflow.yaml").open()
    out = capsys.readouterr().out
    assert "unchanged" in out and "CPU" in out and "of one core" in out
