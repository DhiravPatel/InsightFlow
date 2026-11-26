"""Host sizing check for ``insightflow doctor --sizing`` (spec VIII.6, ZC-HW-04).

Measures this machine with a short local micro-benchmark (DuckDB aggregate over generated
rows, sqlglot parse/generate loop) and maps CPU and RAM onto the VIII.6 host profiles:

* S: below 4 vCPU or 4 GB RAM -> Tier 0 only;
* M: >= 4 vCPU and >= 4 GB -> Tier 0 + embeddings + 1-3B model;
* L: >= 8 vCPU and >= 16 GB -> Tier 0-2.

Free RAM is read where the OS exposes it without extra dependencies (Linux
``/proc/meminfo``); elsewhere the report says it is unknown and classifies on total RAM, so
the recommendation is an upper bound there. :func:`tier_allowed` is what model loading will
call (M15) so a tier the host cannot support is refused with a logged reason, never silently
degraded (ZC-HW-04).
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Profile = Literal["S", "M", "L"]
_GB = 1024**3


@dataclass(frozen=True, slots=True)
class SizingReport:
    cpu_count: int
    total_ram_bytes: int | None
    available_ram_bytes: int | None
    duckdb_agg_ms: float
    sqlglot_roundtrips_per_s: float
    profile: Profile
    allowed_tiers: tuple[int, ...]
    notes: tuple[str, ...]


def _total_ram() -> int | None:
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError):
        return None


def _available_ram() -> int | None:
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    return None


def _bench_duckdb(rows: int) -> float:
    import duckdb

    con = duckdb.connect(
        ":memory:",
        config={
            "enable_external_access": False,
            "autoload_known_extensions": False,
            "autoinstall_known_extensions": False,
        },
    )
    try:
        start = time.perf_counter()
        con.execute(
            f"SELECT i % 97 AS k, sum(i * 1.5), count(*) FROM range({int(rows)}) t(i) "  # noqa: S608
            "GROUP BY 1"
        ).fetchall()
        return (time.perf_counter() - start) * 1000
    finally:
        con.close()


def _bench_sqlglot(seconds: float) -> float:
    import sqlglot

    sql = (
        "SELECT o.name, SUM(b.total - b.discount) AS net FROM bills AS b LEFT JOIN outlets AS o "
        "ON b.outlet_id = o.id WHERE b.status = 'settled' GROUP BY o.name ORDER BY net DESC"
    )
    n, start = 0, time.perf_counter()
    while time.perf_counter() - start < seconds:
        sqlglot.parse_one(sql, read="duckdb").sql(dialect="sqlite")
        n += 1
    return n / (time.perf_counter() - start)


def classify(cpu: int, ram_bytes: int | None) -> Profile:
    ram = ram_bytes or 0
    if cpu >= 8 and ram >= 16 * _GB:
        return "L"
    if cpu >= 4 and ram >= 4 * _GB:
        return "M"
    return "S"


TIERS_BY_PROFILE: dict[Profile, tuple[int, ...]] = {"S": (0,), "M": (0, 1), "L": (0, 1, 2)}


def measure(*, bench_rows: int = 1_000_000, bench_seconds: float = 0.5) -> SizingReport:
    cpu = os.cpu_count() or 1
    total, avail = _total_ram(), _available_ram()
    notes = []
    basis = avail if avail is not None else total
    if avail is None:
        notes.append(
            "available RAM is not exposed on this platform without extra tools; "
            "profile is based on total RAM and is an upper bound"
        )
    profile = classify(cpu, basis)
    return SizingReport(
        cpu_count=cpu,
        total_ram_bytes=total,
        available_ram_bytes=avail,
        duckdb_agg_ms=round(_bench_duckdb(bench_rows), 2),
        sqlglot_roundtrips_per_s=round(_bench_sqlglot(bench_seconds), 1),
        profile=profile,
        allowed_tiers=TIERS_BY_PROFILE[profile],
        notes=tuple(notes),
    )


def tier_allowed(report: SizingReport, tier: int) -> tuple[bool, str]:
    if tier in report.allowed_tiers:
        return True, f"tier {tier} allowed on host profile {report.profile}"
    return False, (
        f"tier {tier} refused: host profile {report.profile} supports tiers "
        f"{list(report.allowed_tiers)} (VIII.6, ZC-HW-04)"
    )


def render(report: SizingReport) -> str:
    def gb(v: int | None) -> str:
        return f"{v / _GB:.1f} GB" if v is not None else "unknown"

    lines = [
        "InsightFlow host sizing (spec VIII.6)",
        f"  CPUs: {report.cpu_count}   RAM total: {gb(report.total_ram_bytes)}   "
        f"available: {gb(report.available_ram_bytes)}",
        f"  DuckDB 1M-row group-by: {report.duckdb_agg_ms} ms   "
        f"sqlglot parse+generate: {report.sqlglot_roundtrips_per_s}/s",
        f"  host profile: {report.profile}   allowed model tiers: {list(report.allowed_tiers)}",
    ]
    lines += [f"  note: {n}" for n in report.notes]
    return "\n".join(lines)
