"""Fault injection, local stores (M20 exit criterion, IF-SYS-082, ADR-053).

Real faults, no mocks:

* a process SIGKILLed during a write-heavy ask + feedback workload;
* a process SIGKILLed in the middle of a schema migration;
* torn and overwritten pages in the metadata store, then ``insightflow restore``;
* a corrupt answer-cache file and a damaged cache entry;
* a SQLite source file that disappears or is replaced by garbage.

Server outages and stuck queries are in test_server_faults.py.
"""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from insightflow import InsightFlow
from insightflow.catalog.store import MetadataStore, restore
from insightflow.cli.main import main
from insightflow.errors import StoreError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL semantics")
WORKLOAD = Path(__file__).with_name("workload.py")
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """One discovered, indexed and certified environment; each test damages a copy."""
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path_factory.mktemp("fault") / "env")
    e.close()
    return e


@pytest.fixture
def env(template: Any, tmp_path: Path) -> Iterator[Any]:
    import dataclasses
    import shutil

    work = tmp_path / "env"
    shutil.copytree(template.workdir, work)
    cfg = work / "insightflow.yaml"
    cfg.write_text(cfg.read_text().replace(str(template.workdir), str(work)))
    e = dataclasses.replace(
        template,
        workdir=work,
        client=InsightFlow.from_config(cfg).open(),
        sqlite_path=work / template.sqlite_path.name,
    )
    yield e
    e.close()


def reopen(env: Any) -> Any:
    return InsightFlow.from_config(env.workdir / "insightflow.yaml").open()


def answer(client: Any, env: Any, q: str = "net sales by outlet last month") -> Any:
    return client.ask(q, env.principal("vp"), now=env.now)


def child(*args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, str(WORKLOAD), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )


def read_until(proc: subprocess.Popen[str], n: int, timeout: float = 120) -> list[str]:
    assert proc.stdout is not None
    lines: list[str] = []
    deadline = time.monotonic() + timeout
    while len(lines) < n:
        line = proc.stdout.readline()
        if not line:
            raise AssertionError(f"child exited early: {proc.stderr.read() if proc.stderr else ''}")
        lines.append(line.strip())
        assert time.monotonic() < deadline, "child too slow"
    return lines


def kill(proc: subprocess.Popen[str]) -> list[str]:
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(30)
    assert proc.returncode == -signal.SIGKILL
    rest = proc.stdout.read() if proc.stdout else ""
    return [ln.strip() for ln in rest.splitlines() if ln.strip()]


# -- crash ------------------------------------------------------------------------------


@pytest.mark.parametrize("after", [5, 40])
def test_sigkill_during_writes_loses_no_acknowledged_write(env: Any, after: int) -> None:
    """Every ask and rating the child acknowledged survives SIGKILL; the store, the audit
    hash chain and the answer cache stay usable; answers afterwards are unchanged."""
    before = answer(env.client, env)
    env.client.close()
    p = env.pack.meta["principals"]["vp"]
    proc = child("ask", str(env.workdir / "insightflow.yaml"), env.now.isoformat(), env.certifier().tenant_id, p["user"], ",".join(p["roles"]), "Asia/Kolkata")  # fmt: skip
    acked = read_until(proc, after)
    acked += kill(proc)  # lines already written to the pipe before the kill count too
    ids = {ln.split()[0] for ln in acked}
    assert all(ln.split()[1] == "answered" for ln in acked)

    store = MetadataStore(env.workdir / "catalog.db").open()
    try:
        assert store.integrity_check() == "ok"
        audited = {r[0] for r in store.query("SELECT request_id FROM audit_events")}
        rated = {r[0] for r in store.query("SELECT request_id FROM answer_feedback")}
    finally:
        store.close()
    assert ids <= audited, ids - audited
    assert ids <= rated, ids - rated

    env.client = reopen(env)
    assert env.client.verify_audit_chain() == (True, None)
    after_crash = answer(env.client, env)
    assert after_crash.status == "answered"
    assert after_crash.data.rows == before.data.rows and after_crash.answer == before.answer
    assert (
        env.client.ask("covers last month", env.principal("vp"), now=env.now).status == "answered"
    )


def test_sigkill_during_migration_rolls_back(tmp_path: Path) -> None:
    """A migration killed half way leaves the store at the previous version (the statement
    and its ``schema_migrations`` row commit together), with a pre-migration backup."""
    path = tmp_path / "catalog.db"
    MetadataStore(path).open().close()
    proc = child("migrate", str(path), "30000000")
    assert read_until(proc, 1) == ["migrating"]
    deadline = time.monotonic() + 30
    while not list(tmp_path.glob("catalog.db.pre-migration-*.bak")):
        assert time.monotonic() < deadline and proc.poll() is None
        time.sleep(0.05)
    time.sleep(0.5)  # well inside the slow CREATE TABLE ... AS
    assert proc.poll() is None, "migration finished before it could be interrupted"
    assert "done" not in kill(proc)

    store = MetadataStore(path).open()
    try:
        assert store.integrity_check() == "ok"
        assert 9999 not in store.applied_versions()
        assert store.query("SELECT count(*) FROM sqlite_master WHERE name = 'fault_slow'") == [(0,)]
    finally:
        store.close()
    (bak,) = tmp_path.glob("catalog.db.pre-migration-*.bak")
    con = sqlite3.connect(bak)
    try:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        con.close()
    # The same migration, run to completion this time, applies cleanly.
    proc = child("migrate", str(path), "1000")
    assert read_until(proc, 2) == ["migrating", "done"]
    proc.wait(30)
    con = sqlite3.connect(path)
    try:
        assert con.execute("SELECT 1 FROM schema_migrations WHERE version = 9999").fetchone()
        assert con.execute("SELECT count(*) FROM fault_slow").fetchone() == (1000,)
    finally:
        con.close()


# -- store corruption -------------------------------------------------------------------


def _corrupt_pages(path: Path, pages: range, page_size: int = 4096) -> None:
    with path.open("r+b") as f:
        for n in pages:
            f.seek(n * page_size)
            f.write(os.urandom(page_size))


@pytest.mark.parametrize("damage", ["pages", "truncated", "header"])
def test_store_corruption_is_refused_then_restored(
    env: Any, tmp_path: Path, damage: str, capsys: pytest.CaptureFixture[str]
) -> None:
    before = answer(env.client, env)
    bak = env.client.backup(tmp_path / "nightly.bak")
    env.client.close()
    db = env.workdir / "catalog.db"
    size = db.stat().st_size
    assert size > 20 * 4096, size
    if damage == "pages":
        _corrupt_pages(db, range(3, size // 4096, 4))  # every fourth page after the root pages
    elif damage == "truncated":
        with db.open("r+b") as f:
            f.truncate(size // 2)
    else:
        _corrupt_pages(db, range(0, 1))
    with pytest.raises(StoreError) as e:
        reopen(env)
    assert e.value.code == "IF-STORE-CORRUPT"
    assert "insightflow restore" in e.value.detail

    cfg = str(env.workdir / "insightflow.yaml")
    assert main(["restore", "--config", cfg, "--from", str(bak)]) == 0
    out = capsys.readouterr().out
    assert "previous store moved to" in out and "restored from" in out
    assert list(env.workdir.glob("catalog.db.corrupt-*"))  # kept for forensics, not deleted
    env.client = reopen(env)
    assert env.client.verify_audit_chain() == (True, None)
    again = answer(env.client, env)
    assert again.data.rows == before.data.rows and again.answer == before.answer


def test_restore_refuses_a_bad_backup(tmp_path: Path) -> None:
    target = tmp_path / "catalog.db"
    MetadataStore(target).open().close()
    junk = tmp_path / "junk.bak"
    junk.write_bytes(os.urandom(64 * 1024))
    other = tmp_path / "other.sqlite"
    sqlite3.connect(other).execute("CREATE TABLE t (x)").connection.close()
    for bad in (junk, other, tmp_path / "missing.bak"):
        with pytest.raises(StoreError) as e:
            restore(bad, target)
        assert e.value.code == "IF-STORE-RESTORE", bad
    assert MetadataStore(target).open().integrity_check() == "ok"  # untouched


# -- answer cache -----------------------------------------------------------------------


@pytest.mark.parametrize("damage", ["garbage", "truncated"])
def test_corrupt_answer_cache_is_set_aside_and_rebuilt(env: Any, damage: str) -> None:
    first = answer(env.client, env)
    assert answer(env.client, env).route == "cache"
    env.client.close()
    cache = env.workdir / "cache.duckdb"
    if damage == "garbage":
        cache.write_bytes(os.urandom(cache.stat().st_size))
    else:
        with cache.open("r+b") as f:
            f.truncate(5000)
    env.client = reopen(env)
    fresh = answer(env.client, env)
    assert fresh.status == "answered" and fresh.route != "cache"
    assert fresh.data.rows == first.data.rows and fresh.answer == first.answer
    assert list(env.workdir.glob("cache.duckdb.corrupt-*"))
    assert answer(env.client, env).route == "cache"  # the rebuilt cache works


def test_damaged_cache_entry_is_dropped_not_served(env: Any) -> None:
    first = answer(env.client, env)
    env.client.close()
    import duckdb

    con = duckdb.connect(str(env.workdir / "cache.duckdb"))
    (n,) = con.execute("SELECT count(*) FROM answers").fetchone() or (0,)
    assert n >= 1
    con.execute('UPDATE answers SET body = \'{"answer": "1 000 000 000"\'')  # truncated JSON
    con.close()
    env.client = reopen(env)
    r = answer(env.client, env)
    assert r.route != "cache" and r.answer == first.answer and r.data.rows == first.data.rows
    assert answer(env.client, env).route == "cache"

    env.client.close()  # a well-formed body that no longer fits the response contract
    con = duckdb.connect(str(env.workdir / "cache.duckdb"))
    con.execute('UPDATE answers SET body = \'{"status": "answered", "provenance": {}}\'')
    con.close()
    env.client = reopen(env)
    r = answer(env.client, env)
    assert r.route != "cache" and r.answer == first.answer


# -- source faults ----------------------------------------------------------------------


def test_sqlite_source_vanishes_and_comes_back(env: Any) -> None:
    good = answer(env.client, env)
    src = env.sqlite_path
    hidden = src.with_name(src.name + ".moved")
    src.rename(hidden)
    try:
        r = env.client.ask("orders by channel last month", env.principal("vp"), now=env.now)
        assert r.status == "failed" and r.data is None
        assert r.answer == "The data source could not answer this query."
    finally:
        hidden.rename(src)
    back = env.client.ask("net sales by outlet last month", env.principal("vp"), now=env.now)
    assert back.status == "answered" and back.data.rows == good.data.rows


def test_garbage_sqlite_source_fails_closed(env: Any) -> None:
    src = env.sqlite_path
    real = src.read_bytes()
    src.write_bytes(os.urandom(len(real)))
    try:
        r = env.client.ask("orders by channel last month", env.principal("vp"), now=env.now)
        assert r.status == "failed" and r.data is None and not r.kpis
    finally:
        src.write_bytes(real)
