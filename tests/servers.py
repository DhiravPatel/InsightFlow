"""Throwaway PostgreSQL and MySQL servers on loopback for the connector suites (ADR-052).

Each server is initialised in a temporary directory, listens on 127.0.0.1 on a free port, and
is stopped and deleted at the end of the session. Nothing is reachable from outside the host.
Missing binaries skip the suites that need them, with the reason.
"""

from __future__ import annotations

import contextlib
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

PG_ADMIN_PASSWORD = "pg_admin_pass"  # throwaway loopback server only


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait(port: int, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
            return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"server on port {port} did not start")


def _which(*names: str) -> str | None:
    for n in names:
        found = shutil.which(n) or next(
            (
                str(p)
                for p in (Path("/opt/homebrew/bin") / n, Path("/usr/local/mysql/bin") / n)
                if p.exists()
            ),
            None,
        )
        if found:
            return found
    return None


@dataclass
class Server:
    kind: str
    port: int
    admin_dsn: str  # superuser/root, for loading fixtures
    stop: Callable[[], None] = field(default=lambda: None, repr=False)  # simulate an outage
    start: Callable[[], None] = field(default=lambda: None, repr=False)  # and the recovery

    def dsn(self, user: str, password: str, database: str) -> str:
        scheme = "postgresql" if self.kind == "postgres" else "mysql"
        return f"{scheme}://{user}:{password}@127.0.0.1:{self.port}/{database}"


def postgres_versions() -> list[Path]:
    """Every installed PostgreSQL bin directory (Homebrew keg per major version, or PATH)."""
    found = (
        sorted(Path("/opt/homebrew/opt").glob("postgresql@*/bin"))
        if Path("/opt/homebrew/opt").is_dir()
        else []
    )
    found = [p for p in found if (p / "initdb").exists()]
    if not found and shutil.which("initdb"):
        found = [Path(shutil.which("initdb") or "").parent]
    return found


@contextmanager
def postgres(bin_dir: Path | None = None) -> Iterator[Server]:
    if bin_dir is not None:
        initdb, pg_ctl = str(bin_dir / "initdb"), str(bin_dir / "pg_ctl")
    else:
        initdb, pg_ctl = _which("initdb"), _which("pg_ctl")
    if not initdb or not pg_ctl:
        raise FileNotFoundError("PostgreSQL binaries (initdb, pg_ctl) not found")
    root = Path(tempfile.mkdtemp(prefix="if-pg-"))
    data, sock = root / "data", root / "sock"
    sock.mkdir()
    port = _free_port()
    pwfile = root / "pw"
    pwfile.write_text(PG_ADMIN_PASSWORD)
    subprocess.run(
        [
            initdb,
            "-D",
            str(data),
            "-U",
            "postgres",
            "--auth=scram-sha-256",
            f"--pwfile={pwfile}",
            "--no-sync",
            "-E",
            "UTF8",
            "--locale=C",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            pg_ctl,
            "-D",
            str(data),
            "-l",
            str(root / "log"),
            "-w",
            "-o",
            f"-p {port} -k {sock} -c listen_addresses=127.0.0.1 -c fsync=off -c full_page_writes=off",
            "start",
        ],
        check=True,
        capture_output=True,
    )
    opts = [
        "-o",
        f"-p {port} -k {sock} -c listen_addresses=127.0.0.1 -c fsync=off -c full_page_writes=off",
    ]

    def stop() -> None:
        subprocess.run(
            [pg_ctl, "-D", str(data), "-m", "immediate", "-w", "-t", "30", "stop"],
            capture_output=True,
            check=True,
            timeout=60,
        )

    def start() -> None:
        subprocess.run(
            [pg_ctl, "-D", str(data), "-l", str(root / "log"), "-w", *opts, "start"],
            check=True,
            capture_output=True,
        )
        _wait(port)

    try:
        _wait(port)
        yield Server(
            "postgres",
            port,
            f"postgresql://postgres:{PG_ADMIN_PASSWORD}@127.0.0.1:{port}/postgres",
            stop,
            start,
        )
    finally:
        done = subprocess.run(
            [pg_ctl, "-D", str(data), "-m", "immediate", "-t", "30", "stop"],
            capture_output=True,
            check=False,
            timeout=60,
        )
        pidfile = data / "postmaster.pid"
        if done.returncode != 0 and pidfile.exists():  # never leave a server behind
            import os
            import signal

            with contextlib.suppress(ValueError, OSError):
                os.kill(int(pidfile.read_text().splitlines()[0]), signal.SIGKILL)
        shutil.rmtree(root, ignore_errors=True)


@contextmanager
def mysql() -> Iterator[Server]:
    mysqld = _which("mysqld")
    if not mysqld:
        raise FileNotFoundError("MySQL server binary (mysqld) not found")
    root = Path(tempfile.mkdtemp(prefix="if-my-"))
    data = root / "data"
    port = _free_port()
    subprocess.run(
        [mysqld, "--no-defaults", "--initialize-insecure", f"--datadir={data}"],
        check=True,
        capture_output=True,
    )
    argv = [
        mysqld,
        "--no-defaults",
        f"--datadir={data}",
        f"--port={port}",
        "--bind-address=127.0.0.1",
        f"--socket={root / 'mysql.sock'}",
        "--mysqlx=OFF",
        "--skip-log-bin",
        f"--pid-file={root / 'mysqld.pid'}",
        "--innodb-flush-log-at-trx-commit=0",
        "--default-time-zone=+00:00",
    ]
    procs = [subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]

    def stop() -> None:
        procs[-1].kill()  # abrupt, like a crash or a network cut
        procs[-1].wait(30)

    def start() -> None:
        procs.append(subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        _wait(port, 90)

    try:
        _wait(port, 90)
        yield Server("mysql", port, f"mysql://root@127.0.0.1:{port}/mysql", stop, start)
    finally:
        proc = procs[-1]
        proc.terminate()
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(root, ignore_errors=True)


def provision(server: Server, database: str) -> dict[str, str]:
    """Create ``database`` with a read-only user and a read-write user; return their DSNs."""
    if server.kind == "postgres":
        import pg8000.native

        con = pg8000.native.Connection(
            user="postgres",
            password=PG_ADMIN_PASSWORD,
            host="127.0.0.1",
            port=server.port,
            database="postgres",
        )
        con.run(f"CREATE DATABASE {database}")
        con.run(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='if_ro') THEN CREATE ROLE if_ro LOGIN PASSWORD 'ro_pass'; END IF; IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='if_rw') THEN CREATE ROLE if_rw LOGIN PASSWORD 'rw_pass'; END IF; END $$"
        )
        con.close()
        db = pg8000.native.Connection(
            user="postgres",
            password=PG_ADMIN_PASSWORD,
            host="127.0.0.1",
            port=server.port,
            database=database,
        )
        db.run("GRANT USAGE ON SCHEMA public TO if_ro, if_rw")
        db.run("GRANT CREATE ON SCHEMA public TO if_rw")
        db.run("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO if_ro")
        db.run(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO if_rw"
        )
        db.close()
        admin = f"postgresql://postgres:{PG_ADMIN_PASSWORD}@127.0.0.1:{server.port}/{database}"
    else:
        import pymysql

        con = pymysql.connect(
            user="root", password="", host="127.0.0.1", port=server.port, autocommit=True
        )
        with con.cursor() as cur:
            cur.execute(f"CREATE DATABASE {database}")
            cur.execute("CREATE USER IF NOT EXISTS 'if_ro'@'%' IDENTIFIED BY 'ro_pass'")
            cur.execute("CREATE USER IF NOT EXISTS 'if_rw'@'%' IDENTIFIED BY 'rw_pass'")
            cur.execute(f"GRANT SELECT ON {database}.* TO 'if_ro'@'%'")
            cur.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {database}.* TO 'if_rw'@'%'")
        con.close()
        admin = f"mysql://root@127.0.0.1:{server.port}/{database}"
    return {
        "admin": admin,
        "ro": server.dsn("if_ro", "ro_pass", database),
        "rw": server.dsn("if_rw", "rw_pass", database),
    }
