"""Runs the PHP client's own unit tests (packages/php/tests/run.php) inside the suite."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

RUN = Path(__file__).resolve().parents[3] / "packages" / "php" / "tests" / "run.php"


def test_php_client_unit_tests() -> None:
    php = shutil.which("php")
    if php is None:
        pytest.skip("php is not installed")
    p = subprocess.run([php, str(RUN)], capture_output=True, text=True, timeout=120, check=False)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "0 failed" in p.stdout
