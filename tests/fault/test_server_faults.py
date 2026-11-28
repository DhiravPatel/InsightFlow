"""Fault injection against real PostgreSQL and MySQL servers (M20, IF-SYS-082, ADR-053).

Each kind gets its own throwaway server (tests/servers.py), because these tests stop it:

* outage mid-session: the server is killed, ``ask`` fails cleanly and quickly, and once the
  server is back the same client answers again with identical numbers (reconnect);
* source down when the client first needs it, then recovery;
* a stuck query: another session holds a table lock, so ``runtime.max_query_seconds``
  ends the query at the server and ``ask`` reports a timeout.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml

from insightflow import InsightFlow, UserContext
from tests import servers

pytest.importorskip("pg8000")
pytest.importorskip("pymysql")

KINDS = (["postgres"] if servers.postgres_versions() else []) + (
    ["mysql"] if servers._which("mysqld") else []
)
if not KINDS:
    pytest.skip("no PostgreSQL or MySQL server binaries installed", allow_module_level=True)

Q = "net sales by outlet last month"
DOWN = "The data source could not answer this query."


@pytest.fixture(scope="module", params=KINDS)
def site(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    from insightflow.packs import load_pack

    with ExitStack() as stack:
        if request.param == "postgres":
            srv = stack.enter_context(servers.postgres(servers.postgres_versions()[-1]))
        else:
            srv = stack.enter_context(servers.mysql())
        dsns = servers.provision(srv, "fault_rst")
        pack = load_pack("rst")
        ds = pack.generate(seed=42, size="tiny")
        ds.write_server(dsns["admin"])
        w = tmp_path_factory.mktemp(f"fault_{request.param}")
        (w / "model.yaml").write_text(pack.model_with_golden_tests(ds))
        (w / "policy.yaml").write_text((pack.path / "policy.yaml").read_text())
        yield srv, dsns, pack, ds, w


def config(site: Any, name: str, **runtime: Any) -> Path:
    srv, dsns, pack, _ds, w = site
    cfg = {"insightflow": {
        "metadata": {"path": str(w / f"{name}.db")}, "cache": {"max_mb": 0},
        "runtime": runtime, "connectors": [{"id": "pos", "kind": srv.kind, "dsn": dsns["ro"]}],
        "semantic": {"paths": [str(w / "model.yaml")]}, "policy": {"path": str(w / "policy.yaml")},
        "personas": {"role_map": pack.meta["role_map"]},
    }}  # fmt: skip
    path = w / f"{name}.yaml"
    path.write_text(yaml.safe_dump(cfg))
    return path


def vp(site: Any) -> tuple[UserContext, Any]:
    _srv, _dsns, pack, ds, _w = site
    p = pack.meta["principals"]["vp"]
    ctx = UserContext(
        tenant_id="t", user_id=p["user"], roles=tuple(p["roles"]), timezone="Asia/Kolkata"
    )
    return ctx, ds.now.replace(tzinfo=ZoneInfo("Asia/Kolkata"))


def timed(client: Any, site: Any, q: str = Q) -> tuple[Any, float]:
    ctx, now = vp(site)
    t0 = time.monotonic()
    r = client.ask(q, ctx, now=now)
    return r, time.monotonic() - t0


def test_outage_mid_session_then_recovery(site: Any) -> None:
    srv = site[0]
    client = InsightFlow.from_config(config(site, "outage")).open()
    try:
        good, _ = timed(client, site)
        assert good.status == "answered" and good.data.rows
        srv.stop()
        try:
            for _ in range(2):  # the broken session, then a refused reconnect
                r, took = timed(client, site)
                assert (r.status, r.answer, r.data) == ("failed", DOWN, None)
                assert took < 15, took
        finally:
            srv.start()
        back, _ = timed(client, site)
        assert back.status == "answered", back.answer
        assert back.data.rows == good.data.rows and back.answer == good.answer
        # The reconnected session is still read-only.
        conn = client.connector("pos")
        assert conn.check_privileges().session_read_only is True
    finally:
        client.close()


def test_source_down_at_first_use_then_recovery(site: Any) -> None:
    srv = site[0]
    client = InsightFlow.from_config(config(site, "cold")).open()
    try:
        srv.stop()
        try:
            r, took = timed(client, site)
            assert (r.status, r.answer) == ("failed", DOWN) and took < 15
        finally:
            srv.start()
        r, _ = timed(client, site)
        assert r.status == "answered" and r.data.rows
    finally:
        client.close()


def _hold_lock(srv: Any, admin: str) -> Any:
    if srv.kind == "postgres":
        import pg8000.native

        from insightflow.catalog.connectors.postgres import PgDsn

        d = PgDsn.parse(admin)
        con = pg8000.native.Connection(
            user=d.user, password=d.password, host=d.host, port=d.port, database=d.database
        )
        con.run("BEGIN")
        con.run("LOCK TABLE bills IN ACCESS EXCLUSIVE MODE")
        return con
    import pymysql

    con = pymysql.connect(
        user="root",
        password="",
        host="127.0.0.1",
        port=srv.port,
        database="fault_rst",
        autocommit=True,
    )
    con.cursor().execute("LOCK TABLES bills WRITE")
    return con


def _release(srv: Any, con: Any) -> None:
    if srv.kind == "postgres":
        con.run("ROLLBACK")
    else:
        con.cursor().execute("UNLOCK TABLES")
    con.close()


def test_stuck_query_is_ended_by_the_deadline(site: Any) -> None:
    srv, dsns = site[0], site[1]
    client = InsightFlow.from_config(config(site, "stuck", max_query_seconds=1.5)).open()
    try:
        assert timed(client, site)[0].status == "answered"  # warm: connector and catalog
        lock = _hold_lock(srv, dsns["admin"])
        try:
            r, took = timed(client, site)
            assert r.status == "failed" and r.answer == "The query did not finish in time.", (
                r.answer
            )
            assert 1.0 < took < 8, took
        finally:
            _release(srv, lock)
        r, _ = timed(client, site)
        assert r.status == "answered"  # the session survived the cancelled statement
    finally:
        client.close()


def _set_password(srv: Any, admin: str, password: str) -> None:
    if srv.kind == "postgres":
        import pg8000.native

        from insightflow.catalog.connectors.postgres import PgDsn

        d = PgDsn.parse(admin)
        con = pg8000.native.Connection(
            user=d.user, password=d.password, host=d.host, port=d.port, database=d.database
        )
        con.run(f"ALTER ROLE if_ro PASSWORD '{password}'")
    else:
        import pymysql

        con = pymysql.connect(
            user="root", password="", host="127.0.0.1", port=srv.port, autocommit=True
        )
        con.cursor().execute(f"ALTER USER 'if_ro'@'%' IDENTIFIED BY '{password}'")
    con.close()


def test_credential_rotation_without_restart(site: Any) -> None:
    """ZC-OPS-05: the password is rotated at the server and in the secret file; after
    ``reload_secrets()`` the same client answers with the new credential."""
    srv, dsns, _pack, _ds, w = site
    secret = w / "pos.dsn"
    secret.write_text(dsns["ro"])
    cfg = config(site, "rotate")
    doc = yaml.safe_load(cfg.read_text())
    doc["insightflow"]["connectors"][0]["dsn"] = f"secretfile:{secret}"
    cfg.write_text(yaml.safe_dump(doc))
    client = InsightFlow.from_config(cfg).open()
    try:
        good, _ = timed(client, site)
        assert good.status == "answered"
        _set_password(srv, dsns["admin"], "ro_pass_2")
        secret.write_text(dsns["ro"].replace("ro_pass", "ro_pass_2"))
        client.reload_secrets()
        r, _ = timed(client, site)
        assert r.status == "answered" and r.data.rows == good.data.rows
        secret.write_text(dsns["ro"])  # the old password no longer works anywhere
        client.reload_secrets()
        assert timed(client, site)[0].answer == DOWN
    finally:
        _set_password(srv, dsns["admin"], "ro_pass")
        client.close()
