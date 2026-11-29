"""Compatibility matrix (IF-SYS-011/012, ADR-052): every pack's golden metric tests on every
locally installed database server, measured, written to docs/compatibility.md.

    .venv/bin/python scripts/compat_matrix.py [--out docs/compatibility.md]

Every row, SQLite and DuckDB included, is measured by this script. Servers are throwaway
instances on loopback.
"""

from __future__ import annotations

import argparse
import platform
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))


def export_folder(duckdb_path: Path, out: Path, fmt: str) -> Path:
    """Every table of a DuckDB fixture as ``<table>.csv`` or ``<table>.parquet`` in ``out``
    (the largest table as a Parquet folder partitioned by its first column, for parquet)."""
    import duckdb

    out.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        tables = [
            r[0]
            for r in con.execute(
                "SELECT table_name FROM duckdb_tables() ORDER BY estimated_size DESC"
            ).fetchall()
        ]
        for i, t in enumerate(tables):
            if fmt == "csv":
                con.execute(f"COPY \"{t}\" TO '{out / (t + '.csv')}' (HEADER, DELIMITER ',')")
            elif i == 0:
                col = con.execute(
                    "SELECT column_name FROM duckdb_columns() WHERE table_name = ? "
                    "ORDER BY column_index LIMIT 1 OFFSET 2",
                    [t],
                ).fetchone()[0]
                con.execute(f'COPY "{t}" TO \'{out / t}\' (FORMAT PARQUET, PARTITION_BY ("{col}"))')
            else:
                con.execute(f"COPY \"{t}\" TO '{out / (t + '.parquet')}' (FORMAT PARQUET)")
    finally:
        con.close()
    return out


def run_pack(srv: Any, pack_id: str) -> dict[str, Any]:
    """``srv`` is a test server, or a ("sqlite" | "duckdb", None) pair for the file sources."""
    from tests.servers import provision

    from insightflow import InsightFlow, UserContext
    from insightflow.packs import load_pack

    pack = load_pack(pack_id)
    ds = pack.generate(seed=42, size="tiny")
    with tempfile.TemporaryDirectory() as tmp:
        w = Path(tmp)
        if isinstance(srv, tuple) and srv[0] in ("files-csv", "files-parquet"):
            kind = "files"
            dsn = str(
                export_folder(ds.write_duckdb(w / "f.duckdb"), w / "export", srv[0].split("-")[1])
            )
        elif isinstance(srv, tuple):
            kind = srv[0]
            dsn = str(
                ds.write_sqlite(w / "f.sqlite")
                if kind == "sqlite"
                else ds.write_duckdb(w / "f.duckdb")
            )
        else:
            kind = srv.kind
            d = provision(srv, pack_id)
            ds.write_server(d["admin"])
            dsn = d["ro"]
        (w / "model.yaml").write_text(pack.model_with_golden_tests(ds), encoding="utf-8")
        (w / "policy.yaml").write_text(
            (pack.path / "policy.yaml").read_text(encoding="utf-8"), encoding="utf-8"
        )
        cfg = {"insightflow": {
            "metadata": {"path": str(w / "catalog.db")}, "cache": {"max_mb": 0},
            "connectors": [{"id": "pos", "kind": kind, "dsn": dsn}],
            "semantic": {"paths": [str(w / "model.yaml")]}, "policy": {"path": str(w / "policy.yaml")},
            "personas": {"role_map": pack.meta["role_map"]},
            "security": {"certifier_roles": list(pack.meta["certifier"]["roles"])},
        }}  # fmt: skip
        (w / "insightflow.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
        c = InsightFlow.from_config(w / "insightflow.yaml").open()
        try:
            gov = UserContext(
                tenant_id="eval",
                user_id=pack.meta["certifier"]["user"],
                roles=tuple(pack.meta["certifier"]["roles"]),
            )
            c.discover(gov, "pos")
            t0 = time.monotonic()
            outs = c.run_golden_tests(gov, "pos")
            secs = time.monotonic() - t0
            conn = c.connector("pos")
            driver = conn.capabilities()
            version = getattr(conn, "server_version", None) or (
                "bundled" if kind == "sqlite" else driver.driver_version
            )
        finally:
            c.close()
    return {
        "pack": pack_id,
        "tests": len(outs),
        "passed": sum(o.passed for o in outs),
        "failed": [o.test_id for o in outs if not o.passed],
        "seconds": round(secs, 1),
        "server": version,
        "driver": f"{driver.driver} {driver.driver_version}",
    }


def run(out: Path | None = None) -> list[dict[str, Any]]:
    from contextlib import nullcontext

    from tests import servers

    from insightflow.packs import available

    rows: list[dict[str, Any]] = []
    targets: list[tuple[str, Any]] = [
        ("SQLite (core)", lambda: nullcontext(("sqlite", None))),
        ("DuckDB (core)", lambda: nullcontext(("duckdb", None))),
        ("Files: CSV folder", lambda: nullcontext(("files-csv", None))),
        ("Files: Parquet folder", lambda: nullcontext(("files-parquet", None))),
    ]
    targets += [
        (f"PostgreSQL ({p.parent.name})", lambda p=p: servers.postgres(p))
        for p in servers.postgres_versions()
    ]
    if servers._which("mysqld"):
        targets.append(("MySQL", servers.mysql))
    for label, start in targets:
        with start() as srv:
            results = [run_pack(srv, pid) for pid in available()]
        rows.append(
            {
                "label": label,
                "kind": ("files" if str(srv[0]).startswith("files") else srv[0])
                if isinstance(srv, tuple)
                else srv.kind,
                "results": results,
            }
        )
    if out is not None:
        lines = [
            "# Connector compatibility matrix",
            "",
            f"Measured by `scripts/compat_matrix.py` on {time.strftime('%Y-%m-%d')} ({platform.system()} {platform.machine()}, "
            f"Python {platform.python_version()}). Each server is a throwaway instance on loopback; each pack's seeded fixture "
            "is loaded, discovered with a **read-only** credential, and every golden metric test of the pack is run through "
            "the compiler and connector for that dialect. Expected values come from the pure-Python reference (packs), "
            "not from another database.",
            "",
            "| Source | Server version | Driver | Packs | Golden metric tests | Failed |",
            "|---|---|---|---|---|---|",
        ]
        for r in rows:
            res = r["results"]
            tests, passed = sum(x["tests"] for x in res), sum(x["passed"] for x in res)
            failed = [f for x in res for f in x["failed"]]
            lines.append(
                f"| {r['label']} | {res[0]['server']} | {res[0]['driver']} | {len(res)} | {passed}/{tests} | {len(failed)}{' (' + ', '.join(failed[:5]) + ')' if failed else ''} |"
            )
        lines += [
            "",
            "Per pack:",
            "",
            "| Source | " + " | ".join(x["pack"] for x in rows[0]["results"]) + " |",
            "|---|" + "---|" * len(rows[0]["results"]),
        ]
        for r in rows:
            lines.append(
                f"| {r['label']} | "
                + " | ".join(f"{x['passed']}/{x['tests']}" for x in r["results"])
                + " |"
            )
        lines += [
            "",
            "Not covered: MariaDB, Amazon Aurora, PostgreSQL < 14 and MySQL < 8.0 (not installed here; MySQL 8.0.17+ is required "
            "for `CAST(... AS DOUBLE)`), SQL Server, Snowflake, BigQuery (later connectors through the connector SDK).",
            "",
        ]
        out.write_text("\n".join(lines), encoding="utf-8")
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "compatibility.md")
    args = ap.parse_args()
    rows = run(args.out)
    bad = [f for r in rows for x in r["results"] for f in x["failed"]]
    print(args.out.read_text())
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
