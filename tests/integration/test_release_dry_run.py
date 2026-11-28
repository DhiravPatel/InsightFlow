"""Release dry run (IF-SYS-088 supply chain, IF-SYS-089 release management, M20 exit)."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import release_dry_run as rel  # noqa: E402

if shutil.which("uv") is None:
    pytest.skip("uv not on PATH", allow_module_level=True)


@pytest.fixture(scope="module")
def release(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any]]:
    out = tmp_path_factory.mktemp("rel") / "release"
    return out, rel.run(out)


def test_artifacts_checksums_and_reproducibility(release: Any) -> None:
    out, meta = release
    names = {p.name for p in out.iterdir()}
    assert names == {
        "insightflow-0.1.0-py3-none-any.whl", "insightflow-0.1.0.tar.gz", "sbom.cdx.json",
        "licences-python.md", "licences-node.txt", "attestation.json", "release.json", "SHA256SUMS",
    }  # fmt: skip
    sums = dict(reversed(ln.split("  ")) for ln in (out / "SHA256SUMS").read_text().splitlines())
    assert set(sums) == names - {"SHA256SUMS"}
    for name, digest in sums.items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest, name
    assert all(meta["reproducible"].values()) and len(meta["reproducible"]) == 2
    assert meta["smoke_install"] == {"version": "insightflow 0.1.0", "zero_cost": True}
    assert meta["licence_gates"] == {"python": True, "node": True} and meta["signed"] is False
    assert json.loads((out / "attestation.json").read_text())["zero_cost_ok"] is True


def test_wheel_contents(release: Any) -> None:
    out, _ = release
    with zipfile.ZipFile(out / "insightflow-0.1.0-py3-none-any.whl") as z:
        files = z.namelist()
    assert "insightflow/py.typed" in files
    assert any(
        f.startswith("insightflow/catalog/migrations/") and f.endswith(".sql") for f in files
    )
    assert (
        sum(1 for f in files if f.startswith("insightflow/packs/") and f.endswith("pack.yaml"))
        == 12
    )
    assert not any(f.startswith(("tests/", "docs/")) for f in files)


def test_sbom_scopes_licences_and_graph(release: Any) -> None:
    out, meta = release
    bom = json.loads((out / "sbom.cdx.json").read_text())
    assert (bom["bomFormat"], bom["specVersion"]) == ("CycloneDX", "1.5")
    assert bom["serialNumber"].startswith("urn:uuid:")
    comps = {c["purl"].split("@")[0]: c for c in bom["components"]}
    for core in ("duckdb", "sqlglot", "pydantic", "jsonschema", "pyyaml"):
        assert comps[f"pkg:pypi/{core}"]["scope"] == "required", core
    for extra in ("pg8000", "pymysql", "fastapi", "cryptography"):
        assert comps[f"pkg:pypi/{extra}"]["scope"] == "optional", extra
    for dev in ("pytest", "ruff", "mypy", "hypothesis"):
        assert comps[f"pkg:pypi/{dev}"]["scope"] == "excluded", dev
    assert comps["pkg:npm/vega"]["scope"] == "required"
    assert comps["pkg:npm/typescript"]["scope"] == "excluded"
    assert comps["pkg:npm/%40playwright/test"]["scope"] == "excluded"
    shipped = [c for c in bom["components"] if c["scope"] == "required"]
    assert shipped and all(c.get("licenses") for c in shipped)
    assert all(c.get("hashes") for c in bom["components"] if c["purl"].startswith("pkg:npm/"))
    refs = {c["bom-ref"] for c in bom["components"]} | {bom["metadata"]["component"]["bom-ref"]}
    for edge in bom["dependencies"]:
        assert edge["ref"] in refs and set(edge["dependsOn"]) <= refs, edge["ref"]
    assert (
        meta["sbom"]["shipped_without_licence"] == [] and meta["sbom"]["shipped_not_allowed"] == []
    )


def test_lockfile_parsers_on_synthetic_input(tmp_path: Path) -> None:
    assert rel._split_key("@scope/name@1.2.3(peer@4.0.0)") == ("@scope/name", "1.2.3")
    assert rel._split_key("left-pad@1.0.0") == ("left-pad", "1.0.0")
    lock = tmp_path / "pnpm-lock.yaml"
    lock.write_text(
        "lockfileVersion: '9.0'\nimporters:\n  pkg:\n    dependencies:\n      a: {specifier: 1.0.0, version: 1.0.0}\n"
        "    devDependencies:\n      d: {specifier: 1.0.0, version: 1.0.0}\n"
        "packages:\n  a@1.0.0: {resolution: {integrity: sha512-AAAA}}\n  b@2.0.0: {resolution: {integrity: sha512-AAAA}}\n"
        "  o@3.0.0: {resolution: {integrity: sha512-AAAA}}\n  d@1.0.0: {resolution: {integrity: sha512-AAAA}}\n"
        "snapshots:\n  a@1.0.0:\n    dependencies: {b: 2.0.0}\n    optionalDependencies: {o: 3.0.0}\n  b@2.0.0: {}\n  o@3.0.0: {optional: true}\n  d@1.0.0: {}\n"
    )
    comps, edges = rel.npm_components(lock, {("a", "1.0.0"): "MIT"})
    scope = {c["name"]: c["scope"] for c in comps}
    assert scope == {"a": "required", "b": "required", "o": "optional", "d": "excluded"}
    assert next(c for c in comps if c["name"] == "a")["licenses"] == [{"expression": "MIT"}]
    assert {"ref": "pkg:npm/a@1.0.0", "dependsOn": ["pkg:npm/b@2.0.0", "pkg:npm/o@3.0.0"]} in edges
