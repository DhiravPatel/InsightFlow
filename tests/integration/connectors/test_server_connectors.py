"""PostgreSQL and MySQL connectors (IF-SYS-011, IF-SYS-012, ADR-052) against real servers.

Every installed PostgreSQL major and MySQL is started on loopback (tests/servers.py). The
suite checks:

* read-only enforcement even with a write-capable credential;
* privilege reports, deadlines, cancellation and introspection;
* that the restaurant pack's golden metric tests and ``ask()`` answers match the SQLite
  reference.

The full 12-pack matrix is in test_server_matrix.py.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow import InsightFlow, UserContext
from insightflow.catalog.connectors import create_connector, dsn_reference
from insightflow.config.schema import ConnectorConfig
from insightflow.context.runtime import CancelToken, Deadline, Limits, OperationScope
from insightflow.errors import ConnectorError, ExecutionError
from tests import servers

pytest.importorskip("pg8000")
pytest.importorskip("pymysql")

NAMES = [
    f"postgres-{p.parent.name.split('@')[-1]}" if "@" in p.parent.name else "postgres-path"
    for p in servers.postgres_versions()
]
if servers._which("mysqld"):
    NAMES.append("mysql")
if not NAMES:
    pytest.skip("no PostgreSQL or MySQL server binaries installed", allow_module_level=True)


def op(seconds: float = 30.0, cancel: CancelToken | None = None) -> OperationScope:
    return OperationScope(Limits(), cancel or CancelToken(), Deadline.after(seconds))


@pytest.fixture(scope="module", params=NAMES)
def db(
    request: pytest.FixtureRequest, server_matrix: dict[str, Any]
) -> Iterator[tuple[str, Any, dict[str, str]]]:
    from insightflow.packs import load_pack

    srv = server_matrix["get"](request.param)
    name = f"rst_{abs(hash(request.module.__name__)) % 10_000}"
    dsns = servers.provision(srv, name)
    load_pack("rst").generate(seed=42, size="tiny").write_server(dsns["admin"])
    return request.param, srv, dsns


def connector(srv: Any, dsn: str) -> Any:
    return create_connector(ConnectorConfig(id="pos", kind=srv.kind, dsn=dsn))


def test_read_only_even_with_a_write_capable_credential(db: Any) -> None:
    _name, srv, dsns = db
    c = connector(srv, dsns["rw"])
    try:
        rep = c.check_privileges()
        assert rep.session_read_only is True and rep.credential_can_write is True
        assert any(
            (f.severity == "warning" and "INSERT" in f.message.upper()) or "modify" in f.message
            for f in rep.findings
        )
        for stmt in (
            "INSERT INTO outlets (outlet_id, outlet_name, city, tables_count) VALUES (99, 'x', 'y', 1)",
            "DELETE FROM bills",
            "CREATE TABLE evil (x INT)",
            "UPDATE outlets SET city = 'z'",
        ):
            with pytest.raises(ExecutionError) as e:
                c._run(stmt, None if srv.kind == "mysql" else {}, op())
            assert e.value.code in ("IF-EXEC-READONLY", "IF-EXEC-PERMISSION"), (
                stmt,
                e.value.code,
                e.value.internal,
            )
        rows = c._run("SELECT count(*) FROM outlets", None if srv.kind == "mysql" else {}, op())[0]
        assert int(rows[0][0]) == 5  # nothing was written
    finally:
        c.close()


def test_privilege_reports(db: Any) -> None:
    _name, srv, dsns = db
    ro = connector(srv, dsns["ro"])
    admin = connector(srv, dsns["admin"])
    try:
        r = ro.check_privileges()
        assert (r.session_read_only, r.credential_can_write) == (True, False)
        a = admin.check_privileges()
        assert a.credential_can_write is True
        assert any("superuser" in f.message or "global" in f.message for f in a.findings)
        assert all(f.remediation for f in a.findings if f.severity == "warning")
    finally:
        ro.close()
        admin.close()


def test_deadline_and_cancel(db: Any) -> None:
    _name, srv, dsns = db
    c = connector(srv, dsns["ro"])
    heavy = (
        "SELECT sum(a.x * b.x) FROM generate_series(1, 20000000) a(x) CROSS JOIN generate_series(1, 50) b(x)"
        if srv.kind == "postgres"
        else "SELECT count(*) FROM information_schema.COLUMNS a, information_schema.COLUMNS b, information_schema.COLUMNS c"
    )
    params = None if srv.kind == "mysql" else {}
    try:
        t0 = time.monotonic()
        with pytest.raises(ExecutionError) as e:
            c._run(heavy, params, op(0.5))
        assert e.value.code == "IF-EXEC-TIMEOUT" and time.monotonic() - t0 < 5
        token = CancelToken()
        threading.Timer(0.5, token.cancel).start()
        t0 = time.monotonic()
        with pytest.raises(ExecutionError) as e:
            c._run(heavy, params, op(60, token))
        assert (
            e.value.code in ("IF-EXEC-CANCELLED", "IF-EXEC-TIMEOUT") and time.monotonic() - t0 < 5
        )
        assert c._run("SELECT 1", params, op())[0][0][0] == 1  # the session still works
    finally:
        c.close()


def test_introspection(db: Any) -> None:
    _name, srv, dsns = db
    c = connector(srv, dsns["ro"])
    try:
        snap = c.introspect(
            __import__(
                "insightflow.catalog.connectors.base", fromlist=["IntrospectScope"]
            ).IntrospectScope(),
            op(),
        )
        names = {t.name for t in snap.tables}
        assert {"bills", "bill_items", "outlets", "items", "payments"} <= names
        bills = snap.table("bills")
        assert bills is not None and bills.primary_key == ("bill_id",)
        assert {"outlets"} <= {fk.ref_table for fk in bills.foreign_keys}
        cols = {col.name: col.logical_type for col in bills.columns}
        assert cols["settled_at"] == "timestamp" and cols["bill_id"] == "integer"
        assert cols["sub_total"] == "decimal" and snap.dialect == srv.kind
    finally:
        c.close()


def test_dsn_errors_and_redaction(db: Any) -> None:
    _name, srv, dsns = db
    assert "ro_pass" not in dsn_reference(dsns["ro"])
    bad = dsns["ro"].replace("ro_pass", "wrong")
    with pytest.raises(ConnectorError) as e:
        connector(srv, bad)
    assert e.value.code == "IF-CONN-OPEN" and "wrong" not in str(e.value)
    with pytest.raises(ConnectorError):
        connector(srv, dsns["ro"] + "?bogus=1")


@pytest.fixture(scope="module")
def engines(
    db: Any, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[Any, Any, UserContext, Any]]:
    """The same pack, model and policy on SQLite (reference) and on the server."""
    from insightflow.packs import load_pack

    name, srv, dsns = db
    pack = load_pack("rst")
    ds = pack.generate(seed=42, size="tiny")
    w = tmp_path_factory.mktemp(f"eng_{name}")
    sqlite_path = ds.write_sqlite(w / "rst.sqlite")
    (w / "model.yaml").write_text(pack.model_with_golden_tests(ds))
    (w / "policy.yaml").write_text((pack.path / "policy.yaml").read_text())
    clients = []
    for kind, dsn, sub in (("sqlite", str(sqlite_path), "ref"), (srv.kind, dsns["ro"], "srv")):
        cfg = {"insightflow": {
            "metadata": {"path": str(w / f"{sub}.db")}, "cache": {"max_mb": 0},
            "connectors": [{"id": "pos", "kind": kind, "dsn": dsn}],
            "semantic": {"paths": [str(w / "model.yaml")]}, "policy": {"path": str(w / "policy.yaml")},
            "personas": {"role_map": pack.meta["role_map"]}, "security": {"certifier_roles": ["governance"]},
        }}  # fmt: skip
        (w / f"{sub}.yaml").write_text(yaml.safe_dump(cfg))
        c = InsightFlow.from_config(w / f"{sub}.yaml").open()
        gov = UserContext(tenant_id="eval", user_id="governance", roles=("governance",))
        c.discover(gov, "pos")
        c.build_value_index(gov, "pos")
        for o in c.run_golden_tests(gov, "pos"):
            assert o.passed, (kind, o.test_id, o.detail)
        for m in c.semantic_model(gov).model.metrics:
            with contextlib.suppress(Exception):  # derived metrics wait for their components
                c.certify(gov, m.id)
        for m in c.semantic_model(gov).model.metrics:
            with contextlib.suppress(Exception):  # derived metrics wait for their components
                c.certify(gov, m.id)
        clients.append(c)
    yield (
        clients[0],
        clients[1],
        UserContext(
            tenant_id="eval", user_id="mgr.south", roles=("area_manager",), timezone="Asia/Kolkata"
        ),
        ds,
    )
    for c in clients:
        c.close()


QUESTIONS = [
    "net sales last month",
    "net sales by outlet last month",
    "orders by channel last month",
    "top 3 items by net sales last month",
    "aov by outlet last month",
    "net sales by week last month",
    "cancellation rate by channel last month",
    "covers last month",
]


def _same(a: Any, b: Any) -> bool:
    if (
        isinstance(a, int | float | Decimal)
        and isinstance(b, int | float | Decimal)
        and not isinstance(a, bool)
    ):
        return abs(float(a) - float(b)) < 1e-6
    return str(a) == str(b)


def test_ask_answers_match_the_sqlite_reference(engines: Any) -> None:
    ref, srv, mgr, ds = engines
    from zoneinfo import ZoneInfo

    now = ds.now.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
    for q in QUESTIONS:
        a, b = ref.ask(q, mgr, now=now), srv.ask(q, mgr, now=now)
        assert (a.status, a.route, a.certified) == (b.status, b.route, b.certified), q
        assert a.data is not None and b.data is not None, q
        assert list(a.data.columns) == list(b.data.columns), q
        assert len(a.data.rows) == len(b.data.rows), q
        for ra, rb in zip(a.data.rows, b.data.rows, strict=True):
            assert all(_same(x, y) for x, y in zip(ra, rb, strict=True)), (q, ra, rb)
        assert a.answer == b.answer, q


def test_scope_is_enforced_on_the_server(engines: Any) -> None:
    _ref, srv, mgr, ds = engines
    from zoneinfo import ZoneInfo

    r = srv.ask(
        "net sales by outlet last month", mgr, now=ds.now.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
    )
    assert {row[0] for row in r.data.rows} == {
        "Koramangala",
        "Indiranagar",
    }  # the manager's outlets only


def test_unknown_kind_and_missing_extra_messages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import builtins

    real = builtins.__import__

    def fake(name: str, *a: Any, **k: Any) -> Any:
        if name == "pg8000":
            raise ImportError("no pg8000")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(ConnectorError, match=r"\[postgres\] extra"):
        create_connector(
            ConnectorConfig(id="pos", kind="postgres", dsn="postgresql://u@127.0.0.1/db")
        )
