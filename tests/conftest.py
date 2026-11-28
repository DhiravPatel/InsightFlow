"""Test-wide fixtures.

In-process network guard (IF-SYS-115-V02, CLAUDE.md non-negotiable 6): every pytest run blocks
and records non-loopback socket connections and DNS lookups. This is the inner layer; the CI
``network-denied`` job and ``make test-offline`` add an OS-level block on top
(scripts/run-offline.sh, ADR-010). Any recorded attempt fails the session even if the test
that made it swallowed the exception.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterator
from typing import Any

import pytest

ORIGINAL_CONNECT = socket.socket.connect
ORIGINAL_CONNECT_EX = socket.socket.connect_ex
ORIGINAL_GETADDRINFO = socket.getaddrinfo

NETWORK_ATTEMPTS: list[str] = []

_LOCAL_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", ""}


class NetworkBlockedError(OSError):
    pass


def _is_local_host(host: Any) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host is None:
        return True
    h = str(host).strip("[]").lower()
    if h in _LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(h.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _check(sock: socket.socket, address: Any) -> None:
    if sock.family == getattr(socket, "AF_UNIX", object()):
        return
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_local_host(host):
        NETWORK_ATTEMPTS.append(f"connect {address!r}")
        raise NetworkBlockedError(f"outbound network blocked in tests: {address!r}")


def _guarded_connect(self: socket.socket, address: Any) -> None:
    _check(self, address)
    ORIGINAL_CONNECT(self, address)


def _guarded_connect_ex(self: socket.socket, address: Any) -> int:
    _check(self, address)
    return ORIGINAL_CONNECT_EX(self, address)


def _guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
    if not _is_local_host(host):
        NETWORK_ATTEMPTS.append(f"getaddrinfo {host!r}")
        raise NetworkBlockedError(f"DNS lookup blocked in tests: {host!r}")
    return ORIGINAL_GETADDRINFO(host, *args, **kwargs)


socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
socket.getaddrinfo = _guarded_getaddrinfo


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    # Attempts made deliberately by the guard's own tests are cleared by the fixture below.
    if NETWORK_ATTEMPTS:
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(f"OUTBOUND NETWORK ATTEMPTS RECORDED: {NETWORK_ATTEMPTS}", red=True)
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture
def expect_network_attempt() -> Iterator[list[str]]:
    """For tests that deliberately try the network to prove the guard works."""
    before = len(NETWORK_ATTEMPTS)
    observed: list[str] = []
    yield observed
    observed.extend(NETWORK_ATTEMPTS[before:])
    del NETWORK_ATTEMPTS[before:]


# --- shared Phase 1 fixtures -----------------------------------------------------------

from collections.abc import Iterator as _Iterator  # noqa: E402
from pathlib import Path as _Path  # noqa: E402


@pytest.fixture(scope="session")
def rst(tmp_path_factory: pytest.TempPathFactory) -> Any:
    from tests.fixtures import rst as rst_mod

    return rst_mod.build(tmp_path_factory.mktemp("rst"))


@pytest.fixture(scope="session")
def rst_yaml(rst: Any) -> str:
    from tests.fixtures.rst_model import model_yaml

    text: str = model_yaml(rst)
    return text


@pytest.fixture(scope="session")
def rst_resolved(rst_yaml: str) -> Any:
    from insightflow.semantic import load_model_text

    return load_model_text(rst_yaml)


@pytest.fixture(params=["sqlite", "duckdb"])
def conn(request: pytest.FixtureRequest, rst: Any) -> _Iterator[Any]:
    from insightflow.catalog.connectors.duckdb import DuckDBConnector
    from insightflow.catalog.connectors.sqlite import SQLiteConnector

    c = (
        SQLiteConnector("pos", rst.sqlite_path)
        if request.param == "sqlite"
        else DuckDBConnector("pos", rst.duckdb_path)
    )
    yield c
    c.close()


def write_config(directory: _Path, rst: Any, **extra: Any) -> _Path:
    """Write an insightflow.yaml pointing at the fixture databases."""
    import yaml

    body: dict[str, Any] = {
        "metadata": {"path": str(directory / "catalog.db")},
        "connectors": [
            {"id": "pos", "kind": "sqlite", "dsn": str(rst.sqlite_path)},
            {"id": "pos_duck", "kind": "duckdb", "dsn": str(rst.duckdb_path)},
        ],
    }
    for k, v in extra.items():
        body[k] = v
    path = directory / "insightflow.yaml"
    path.write_text(yaml.safe_dump({"insightflow": body}), encoding="utf-8")
    return path


# --- shared Phase 2 fixtures -----------------------------------------------------------

NOW_IST = None  # set lazily to avoid importing zoneinfo at collection in every module


class App:
    """A client wired with the RST data, model, policy, personas and a built value index."""

    def __init__(self, directory: _Path, rst: Any, rst_yaml: str, **extra: Any) -> None:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from insightflow import InsightFlow, UserContext
        from tests.fixtures import policy as pol

        (directory / "model.yaml").write_text(rst_yaml, encoding="utf-8")
        (directory / "policy.yaml").write_text(pol.policy_yaml(), encoding="utf-8")
        cfg: dict[str, Any] = {
            "semantic": {"paths": [str(directory / "model.yaml")]},
            "policy": {"path": str(directory / "policy.yaml")},
            "personas": {"role_map": pol.ROLE_MAP},
            "security": {"certifier_roles": ["governance"]},
            "cache": {"engine": "duckdb", "path": str(directory / "cache.duckdb"), "max_mb": 16},
        }
        cfg.update(extra)
        self.config_path = write_config(directory, rst, **cfg)
        self.now = datetime(2026, 10, 15, 12, tzinfo=ZoneInfo("Asia/Kolkata"))

        def ctx(user: str, *roles: str, **kw: Any) -> Any:
            return UserContext(
                tenant_id="acme", user_id=user, roles=roles, timezone="Asia/Kolkata", **kw
            )

        self.ctx = ctx
        self.gov = ctx("gov", "governance")
        self.ceo = ctx("ceo", "ceo", can_view_sql=True)
        self.south = ctx("south.mgr", "area_manager")
        self.powai = ctx("powai.mgr", "store_manager")
        self.cashier = ctx("cashier.1", "cashier")
        self.nobody = ctx("intern", "intern")
        self.client = InsightFlow.from_config(self.config_path).open()
        self.client.build_value_index(self.gov, "pos")

    def ask(self, question: str, who: Any = None, **kw: Any) -> Any:
        return self.client.ask(question, who or self.ceo, now=kw.pop("now", self.now), **kw)


@pytest.fixture
def app(tmp_path: _Path, rst: Any, rst_yaml: str) -> _Iterator[App]:
    a = App(tmp_path, rst, rst_yaml)
    yield a
    a.client.close()


# --- shared Phase 3 fixtures (packs and eval) ---------------------------------------------


@pytest.fixture(scope="session")
def rst_pack_env(tmp_path_factory: pytest.TempPathFactory) -> _Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("rst"), tmp_path_factory.mktemp("pack_rst"))
    yield env
    env.close()


@pytest.fixture(scope="session")
def kit_env(tmp_path_factory: pytest.TempPathFactory) -> _Iterator[Any]:
    """A separate RST pack environment for the integration-kit suites (sidecar, adapters,
    MCP, digests, UI support). They warm the answer cache and record feedback on purpose,
    so they must not share state with the suites that assert on routes (cache vs semantic)."""
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("rst"), tmp_path_factory.mktemp("pack_rst_kit"))
    yield env
    env.close()


@pytest.fixture(scope="session")
def rtl_pack_env(tmp_path_factory: pytest.TempPathFactory) -> _Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("rtl"), tmp_path_factory.mktemp("pack_rtl"))
    yield env
    env.close()


@pytest.fixture(scope="session")
def ecm_pack_env(tmp_path_factory: pytest.TempPathFactory) -> _Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("ecm"), tmp_path_factory.mktemp("pack_ecm"))
    yield env
    env.close()


@pytest.fixture(scope="session")
def sas_pack_env(tmp_path_factory: pytest.TempPathFactory) -> _Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("sas"), tmp_path_factory.mktemp("pack_sas"))
    yield env
    env.close()


@pytest.fixture(scope="session")
def fin_pack_env(tmp_path_factory: pytest.TempPathFactory) -> _Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("fin"), tmp_path_factory.mktemp("pack_fin"))
    yield env
    env.close()


# --- Phase 10: throwaway database servers for the PostgreSQL / MySQL connectors -----------


@pytest.fixture(scope="session")
def server_matrix() -> _Iterator[dict[str, Any]]:
    """Every locally installed server: PostgreSQL majors and MySQL. Started lazily on first
    use, stopped at the end of the session. Empty when none is installed (suites skip)."""
    from contextlib import ExitStack

    from tests import servers

    started: dict[str, Any] = {}
    stack = ExitStack()

    def get(name: str) -> Any:
        if name not in started:
            if name.startswith("postgres"):
                bin_dir = next(
                    p
                    for p in servers.postgres_versions()
                    if p.parent.name.endswith(name.split("-")[1]) or name == "postgres-path"
                )
                started[name] = stack.enter_context(servers.postgres(bin_dir))
            else:
                started[name] = stack.enter_context(servers.mysql())
        return started[name]

    names = [
        f"postgres-{p.parent.name.split('@')[-1]}" if "@" in p.parent.name else "postgres-path"
        for p in servers.postgres_versions()
    ]
    if servers._which("mysqld"):
        names.append("mysql")
    yield {"names": names, "get": get}
    stack.close()
