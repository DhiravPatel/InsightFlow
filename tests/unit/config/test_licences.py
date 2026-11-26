"""ZC-01 / IF-SYS-115-V01: licence checker over uv.lock."""

from __future__ import annotations

import email.message
import importlib.metadata as im
from pathlib import Path

import pytest

from insightflow.config.licences import (
    Verdict,
    check_lock,
    classify_expression,
    licence_from_metadata,
    read_lock,
    read_overrides,
)

REPO = Path(__file__).resolve().parents[3]


class FakeDist(im.Distribution):
    def __init__(self, name: str, version: str, **fields: str | list[str]) -> None:
        msg = email.message.Message()
        msg["Name"] = name
        msg["Version"] = version
        for key, value in fields.items():
            header = key.replace("_", "-")
            for v in value if isinstance(value, list) else [value]:
                msg[header] = v
        self._msg = msg

    @property
    def metadata(self) -> im.PackageMetadata:  # type: ignore[override]
        return self._msg  # type: ignore[return-value]

    def read_text(self, filename: str) -> str | None:
        return None

    def locate_file(self, path: str | object) -> Path:  # type: ignore[override]
        return Path(str(path))


@pytest.mark.parametrize(
    ("expr", "verdict"),
    [
        ("MIT", Verdict.ALLOWED),
        ("Apache-2.0 OR BSD-3-Clause", Verdict.ALLOWED),
        ("BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0", Verdict.ALLOWED),
        ("MPL-2.0", Verdict.ALLOWED),
        ("PSF-2.0", Verdict.ALLOWED),
        ("MIT-CMU", Verdict.ALLOWED),
        ("BSL-1.0", Verdict.ALLOWED),  # Boost: permissive
        ("BUSL-1.1", Verdict.DENIED),  # Business Source License
        ("GPL-3.0-only", Verdict.DENIED),
        ("AGPL-3.0-or-later", Verdict.DENIED),
        ("SSPL-1.0", Verdict.DENIED),
        ("Elastic-2.0", Verdict.DENIED),
        ("MIT AND GPL-2.0-only", Verdict.DENIED),
        ("MIT OR GPL-2.0-only", Verdict.ALLOWED),  # dual licence: we may choose MIT
        ("GPL-2.0-only OR AGPL-3.0-only", Verdict.DENIED),
        ("LGPL-3.0-only", Verdict.UNKNOWN),  # weak copyleft outside the list: human review
        ("MIT AND LGPL-2.1-only", Verdict.UNKNOWN),
        ("Apache-2.0 WITH LLVM-exception", Verdict.ALLOWED),
        ("GPL-2.0-only WITH Classpath-exception-2.0", Verdict.DENIED),
        ("(MIT OR Apache-2.0) AND BSD-3-Clause", Verdict.ALLOWED),
        ("(MIT OR Apache-2.0", Verdict.UNKNOWN),
        ("MIT AND", Verdict.UNKNOWN),
        ("MIT, Apache 2.0", Verdict.UNKNOWN),
        ("", Verdict.UNKNOWN),
        ("LicenseRef-Proprietary", Verdict.UNKNOWN),
    ],
)
def test_classify_expression(expr: str, verdict: Verdict) -> None:
    assert classify_expression(expr) is verdict


def test_metadata_precedence() -> None:
    d = FakeDist(
        "a",
        "1",
        License_Expression="MIT",
        License="GPL",
        Classifier="License :: OSI Approved :: GNU General Public License v3 (GPLv3)",
    )
    assert licence_from_metadata(d).expression == "MIT"
    d = FakeDist("b", "1", License="Apache 2.0")
    assert licence_from_metadata(d).expression == "Apache-2.0"
    d = FakeDist(
        "c",
        "1",
        License="Copyright (c) long text\nmore",
        Classifier="License :: OSI Approved :: BSD License",
    )
    m = licence_from_metadata(d)
    assert (m.source, classify_expression(m.expression or "")) == ("classifier", Verdict.ALLOWED)
    d = FakeDist(
        "d",
        "1",
        Classifier=[
            "License :: OSI Approved :: MIT License",
            "License :: OSI Approved :: Apache Software License",
        ],
    )
    assert licence_from_metadata(d).expression == "(MIT) OR (Apache-2.0)"
    assert licence_from_metadata(FakeDist("e", "1")).source == "none"


LOCK = """
version = 1
requires-python = ">=3.11"

[[package]]
name = "myproj"
version = "0.1.0"
source = { editable = "." }

[[package]]
name = "good_pkg"
version = "1.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "bad-pkg"
version = "2.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "missing-pkg"
version = "3.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "skewed-pkg"
version = "4.0"
source = { registry = "https://pypi.org/simple" }
"""


def _setup(tmp_path: Path, overrides: str = "") -> tuple[Path, Path]:
    lock = tmp_path / "uv.lock"
    lock.write_text(LOCK, encoding="utf-8")
    ov = tmp_path / "licence-overrides.toml"
    ov.write_text(overrides, encoding="utf-8")
    return lock, ov


DISTS = {
    "good-pkg": FakeDist("good-pkg", "1.0", License_Expression="MIT"),
    "bad-pkg": FakeDist("bad-pkg", "2.0", License_Expression="AGPL-3.0-only"),
    "skewed-pkg": FakeDist("skewed-pkg", "4.1", License_Expression="MIT"),
}


def test_read_lock_skips_root_and_canonicalises(tmp_path: Path) -> None:
    lock, _ = _setup(tmp_path)
    pkgs, root = read_lock(lock)
    assert root == "myproj"
    assert [p.name for p in pkgs] == ["bad-pkg", "good-pkg", "missing-pkg", "skewed-pkg"]


def test_check_lock_verdicts(tmp_path: Path) -> None:
    lock, ov = _setup(tmp_path)
    report = check_lock(lock, ov, lookup=DISTS.get)
    by = {p.name: p for p in report.packages}
    assert by["good-pkg"].verdict is Verdict.ALLOWED
    assert by["bad-pkg"].verdict is Verdict.DENIED
    assert by["missing-pkg"].verdict is Verdict.UNKNOWN
    assert "not installed" in by["missing-pkg"].note
    assert by["skewed-pkg"].verdict is Verdict.UNKNOWN  # installed 4.1 != locked 4.0
    assert "differs from lock" in by["skewed-pkg"].note
    assert not report.ok


OVERRIDES = """
[[override]]
name = "missing_pkg"
licence = "BSD-3-Clause"
reason = "reviewed upstream LICENSE"
reviewed = "2026-11-26"

[[override]]
name = "bad-pkg"
licence = "MIT"
reason = "attempt to whitewash"
reviewed = "2026-11-26"

[[override]]
name = "skewed-pkg"
licence = "MIT"
reason = "fork"
reviewed = "2026-11-26"
"""


def test_overrides_fill_gaps_but_never_flip_denied(tmp_path: Path) -> None:
    lock, ov = _setup(tmp_path, OVERRIDES)
    report = check_lock(lock, ov, lookup=DISTS.get)
    by = {p.name: p for p in report.packages}
    assert (by["missing-pkg"].verdict, by["missing-pkg"].source) == (Verdict.ALLOWED, "override")
    assert by["skewed-pkg"].verdict is Verdict.ALLOWED
    assert by["bad-pkg"].verdict is Verdict.DENIED
    assert [p.name for p in report.failures()] == ["bad-pkg"]


def test_override_requires_all_fields(tmp_path: Path) -> None:
    p = tmp_path / "o.toml"
    p.write_text('[[override]]\nname = "x"\nlicence = "MIT"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="missing"):
        read_overrides(p)


def test_repository_lock_has_no_denied_licence() -> None:
    """Real uv.lock: nothing denied. Full allow-all is enforced by `make licences` in CI,
    where every extra is installed."""
    report = check_lock(REPO / "uv.lock", REPO / "licence-overrides.toml")
    denied = [p.name for p in report.packages if p.verdict is Verdict.DENIED]
    assert denied == []
    core = {"sqlglot", "duckdb", "pydantic", "jsonschema", "pyyaml"}
    by = {p.name: p.verdict for p in report.packages}
    assert all(by[c] is Verdict.ALLOWED for c in core)
