"""The TypeScript contract (schema, generated types, fixtures) matches the pydantic models."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_exported_contract_has_no_drift() -> None:
    spec = importlib.util.spec_from_file_location(
        "export_contract", ROOT / "scripts" / "export_contract.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--check"]) == 0, "run: .venv/bin/python scripts/export_contract.py"
