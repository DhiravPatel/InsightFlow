"""M18 exit: the XIII.2 adoption path runs end to end on Python, Node and PHP host apps."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_adoption_path_end_to_end(tmp_path: Path) -> None:
    missing = [t for t in ("node", "php") if shutil.which(t) is None]
    for f in ("packages/ui/dist/insight-ask.js", "packages/sdk-ts/dist/src/index.js"):
        if not (ROOT / f).exists():
            missing.append(f"{f} (make ts-build)")
    if missing:
        pytest.skip(f"needs {', '.join(missing)}")
    pytest.importorskip("fastapi")
    spec = importlib.util.spec_from_file_location(
        "adoption_path", ROOT / "scripts" / "adoption_path.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    report = mod.run(tmp_path / "adoption.md")
    assert [s["step"] for s in report["steps"]] == ["1", "2", "3", "4", "5", "6", "7", "8"]
    assert report["certification"]["not_certified"] == 0
    assert [h["status"] for h in report["hosts"]] == ["answered"] * 3
    assert all(h["certified"] for h in report["hosts"])
    assert len({h["answer"] for h in report["hosts"]}) == 1  # same answer, same scope, three stacks
    assert "Machine time only" in (tmp_path / "adoption.md").read_text()
