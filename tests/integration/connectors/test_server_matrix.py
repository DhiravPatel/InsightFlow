"""Every pack's golden metric tests on every installed PostgreSQL major and MySQL (ADR-052).
Same measurement as scripts/compat_matrix.py (docs/compatibility.md)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from insightflow.packs import available
from tests import servers

pytest.importorskip("pg8000")
pytest.importorskip("pymysql")
ROOT = Path(__file__).resolve().parents[3]
NAMES = [
    f"postgres-{p.parent.name.split('@')[-1]}" if "@" in p.parent.name else "postgres-path"
    for p in servers.postgres_versions()
]
if servers._which("mysqld"):
    NAMES.append("mysql")
if not NAMES:
    pytest.skip("no PostgreSQL or MySQL server binaries installed", allow_module_level=True)

_spec = importlib.util.spec_from_file_location(
    "compat_matrix", ROOT / "scripts" / "compat_matrix.py"
)
assert _spec is not None and _spec.loader is not None
compat = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compat)


@pytest.mark.parametrize("server", NAMES)
@pytest.mark.parametrize("pack_id", available())
def test_golden_metric_tests_pass(server_matrix: dict[str, Any], server: str, pack_id: str) -> None:
    srv = server_matrix["get"](server)
    r = compat.run_pack(srv, pack_id)
    assert r["tests"] > 0 and r["failed"] == [], r
