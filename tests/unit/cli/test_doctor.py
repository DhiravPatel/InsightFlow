"""CLI: `insightflow doctor --zero-cost` and `--licences` exit codes and output."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from insightflow.cli.main import EXIT_CONFIG, EXIT_FAIL, EXIT_OK, main


def test_doctor_zero_cost_default(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor", "--zero-cost"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "zero-cost: PASS" in out
    assert "attestation hash: sha256:" in out


def test_doctor_zero_cost_json_and_output_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dest = tmp_path / "attestation.json"
    assert main(["doctor", "--zero-cost", "--format", "json", "--output", str(dest)]) == EXIT_OK
    printed = json.loads(capsys.readouterr().out)
    assert json.loads(dest.read_text(encoding="utf-8")) == printed


def test_doctor_zero_cost_violation_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "insightflow.yaml"
    cfg.write_text("insightflow:\n  privacy: {external_model_calls: true}\n", encoding="utf-8")
    assert main(["doctor", "--zero-cost", "--config", str(cfg)]) == EXIT_CONFIG
    err = capsys.readouterr().err
    assert "IF-CFG-ZC-VIOLATION" in err
    assert "privacy.external_model_calls" in err


def test_doctor_extended_profile_fails_attestation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "insightflow.yaml"
    cfg.write_text("insightflow:\n  profile: extended\n", encoding="utf-8")
    assert main(["doctor", "--zero-cost", "--config", str(cfg)]) == EXIT_FAIL
    assert "zero-cost: FAIL" in capsys.readouterr().out


def test_doctor_requires_a_check(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"]) == EXIT_CONFIG


def test_doctor_licences_fails_on_unknown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text(
        'version = 1\n[[package]]\nname = "surely-not-installed-xyz"\nversion = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n',
        encoding="utf-8",
    )
    assert main(["doctor", "--licences", "--lock", str(lock)]) == EXIT_FAIL
    assert "1 not allowed" in capsys.readouterr().out


def test_doctor_licences_missing_lock(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor", "--licences", "--lock", str(tmp_path / "none.lock")]) == EXIT_CONFIG
