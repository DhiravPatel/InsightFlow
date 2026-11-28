"""Release dry run (IF-SYS-088, IF-SYS-089, M20 exit criterion): build and verify everything a
release would publish, offline, without publishing anything.

Writes ``dist/release/`` (or ``--out``):

* ``insightflow-<v>.tar.gz`` and ``insightflow-<v>-py3-none-any.whl``. They are built twice
  with ``SOURCE_DATE_EPOCH`` set to the last commit time, and the dry run fails unless both
  builds are byte-identical (reproducible build);
* a smoke install of the wheel into a fresh virtual environment, offline, which then runs
  ``insightflow --version`` and ``doctor --zero-cost`` from that environment;
* ``sbom.cdx.json``: CycloneDX 1.5 for the Python lock (``uv.lock``) and the TypeScript lock
  (``pnpm-lock.yaml``). Runtime, optional-extra and dev-only components are marked
  ``required``, ``optional`` and ``excluded``; licences come from installed metadata
  (``doctor --licences``) and ``pnpm licenses``;
* ``licences-python.md`` and ``licences-node.txt``: the two licence gates (ZC-01). Either
  gate failing fails the dry run;
* ``attestation.json``: the zero-cost attestation (ZC-CFG-02) of the default profile;
* ``release.json`` (version, commit, dirty flag, tool versions, reproducibility result) and
  ``SHA256SUMS`` over every file above.

Nothing is signed: a dry run has no release key. Signing is a maintainer step (ADR-053).

    .venv/bin/python scripts/release_dry_run.py [--out dist/release]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from insightflow.config.licences import check_lock, classify_expression  # noqa: E402


def sh(*argv: str, env: dict[str, str] | None = None, cwd: Path = ROOT) -> str:
    out = subprocess.run(list(argv), cwd=cwd, check=True, capture_output=True, text=True, env=env)
    return out.stdout


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _canon(name: str) -> str:
    import re

    return re.sub(r"[-_.]+", "-", name).lower()


# -- SBOM -------------------------------------------------------------------------------


def _closure(graph: dict[str, set[str]], start: Iterable[str]) -> set[str]:
    seen: set[str] = set()
    todo = list(start)
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        todo.extend(graph.get(n, ()))
    return seen


def python_components(lock: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """CycloneDX components + dependency edges from uv.lock; returns (components, deps, root)."""
    data = tomllib.loads(lock.read_text(encoding="utf-8"))
    pkgs = data.get("package", [])
    root = next(
        p for p in pkgs if "editable" in p.get("source", {}) or "virtual" in p.get("source", {})
    )
    graph: dict[str, set[str]] = {}
    for p in pkgs:
        deps = {_canon(d["name"]) for d in p.get("dependencies", [])}
        for extra in p.get("optional-dependencies", {}).values():
            if p is not root:
                deps |= {_canon(d["name"]) for d in extra}
        graph[_canon(p["name"])] = deps
    required = _closure(graph, (_canon(d["name"]) for d in root.get("dependencies", [])))
    optional = (
        _closure(
            graph,
            (_canon(d["name"]) for e in root.get("optional-dependencies", {}).values() for d in e),
        )
        - required
    )
    report = {
        (r.name, r.version): r for r in check_lock(lock, ROOT / "licence-overrides.toml").packages
    }
    comps, edges = [], []
    for p in sorted(pkgs, key=lambda p: (_canon(p["name"]), str(p["version"]))):
        if p is root:
            continue
        name, version = _canon(p["name"]), str(p["version"])
        ref = f"pkg:pypi/{name}@{version}"
        scope = "required" if name in required else "optional" if name in optional else "excluded"
        comp: dict[str, Any] = {
            "type": "library",
            "bom-ref": ref,
            "name": name,
            "version": version,
            "purl": ref,
            "scope": scope,
        }
        r = report.get((name, version))
        if r is not None and r.licence:
            comp["licenses"] = [{"expression": r.licence}]
        sd = p.get("sdist", {})
        if "hash" in sd and sd["hash"].startswith("sha256:"):
            comp["hashes"] = [{"alg": "SHA-256", "content": sd["hash"].split(":", 1)[1]}]
        comps.append(comp)
        deps = sorted(
            {
                f"pkg:pypi/{_canon(d['name'])}@{_version_of(pkgs, d)}"
                for d in p.get("dependencies", [])
            }
        )
        edges.append({"ref": ref, "dependsOn": deps})
    root_ref = f"pkg:pypi/{_canon(root['name'])}@{root['version']}"
    edges.append(
        {
            "ref": root_ref,
            "dependsOn": sorted(
                f"pkg:pypi/{n}@{_version_of(pkgs, {'name': n})}"
                for n in {_canon(d["name"]) for d in root.get("dependencies", [])}
            ),
        }
    )
    return comps, edges, root_ref


def _version_of(pkgs: list[dict[str, Any]], dep: dict[str, Any]) -> str:
    if "version" in dep:
        return str(dep["version"])
    return next(str(p["version"]) for p in pkgs if _canon(p["name"]) == _canon(dep["name"]))


def _split_key(key: str) -> tuple[str, str]:
    """``@scope/name@1.2.3(peer@x)`` -> (``@scope/name``, ``1.2.3``)."""
    base = key.split("(", 1)[0]
    at = base.rindex("@")
    return base[:at], base[at + 1 :]


def node_licences() -> dict[tuple[str, str], str]:
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        return {}
    data = json.loads(sh(pnpm, "licenses", "list", "--json"))
    out: dict[tuple[str, str], str] = {}
    for declared, items in data.items():
        for item in items:
            for v in item.get("versions", [item.get("version")]):
                out[(item["name"], str(v))] = declared
    return out


def npm_components(
    lock: Path, licences: dict[tuple[str, str], str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data = yaml.safe_load(lock.read_text(encoding="utf-8"))
    snaps: dict[str, Any] = data.get("snapshots") or {}
    graph: dict[str, set[str]] = {}  # hard dependencies
    soft: dict[str, set[str]] = {}  # optionalDependencies (often platform binaries)
    for key, snap in snaps.items():
        name, version = _split_key(key)
        node = f"{name}@{version}"
        for field, g in (("dependencies", graph), ("optionalDependencies", soft)):
            deps = (snap or {}).get(field) or {}
            g.setdefault(node, set()).update(f"{n}@{v.split('(', 1)[0]}" for n, v in deps.items())
    runtime_roots, dev_roots = set(), set()
    for imp in (data.get("importers") or {}).values():
        for kind, target in (("dependencies", runtime_roots), ("devDependencies", dev_roots)):
            for n, spec in ((imp or {}).get(kind) or {}).items():
                v = str(spec["version"])
                if not v.startswith("link:"):
                    target.add(f"{n}@{v.split('(', 1)[0]}")
    required = _closure(graph, runtime_roots)
    merged = {k: graph.get(k, set()) | soft.get(k, set()) for k in {*graph, *soft}}
    optional = _closure(merged, runtime_roots) - required
    comps, edges = [], []
    for key in sorted(data.get("packages") or {}):
        name, version = _split_key(key)
        ref = f"pkg:npm/{name.replace('@', '%40')}@{version}"
        node = f"{name}@{version}"
        comp: dict[str, Any] = {
            "type": "library",
            "bom-ref": ref,
            "name": name,
            "version": version,
            "purl": ref,
            "scope": "required"
            if node in required
            else "optional"
            if node in optional
            else "excluded",
        }
        lic = licences.get((name, version))
        if lic:
            comp["licenses"] = [{"expression": lic.strip("()")}]
        integrity = ((data["packages"][key] or {}).get("resolution") or {}).get("integrity", "")
        if integrity.startswith("sha512-"):
            import base64

            comp["hashes"] = [{"alg": "SHA-512", "content": base64.b64decode(integrity[7:]).hex()}]
        comps.append(comp)
        edges.append(
            {
                "ref": ref,
                "dependsOn": sorted(
                    f"pkg:npm/{d.rsplit('@', 1)[0].replace('@', '%40')}@{d.rsplit('@', 1)[1]}"
                    for d in merged.get(node, ())
                ),
            }
        )
    return comps, edges


def cyclonedx(version: str, commit: str, epoch: int) -> dict[str, Any]:
    py, py_edges, root_ref = python_components(ROOT / "uv.lock")
    npm, npm_edges = npm_components(ROOT / "pnpm-lock.yaml", node_licences())
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'insightflow/{version}/{commit}')}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tools": {
                "components": [
                    {
                        "type": "application",
                        "name": "insightflow release_dry_run.py",
                        "version": version,
                    }
                ]
            },
            "component": {
                "type": "library",
                "bom-ref": root_ref,
                "name": "insightflow",
                "version": version,
                "purl": root_ref,
                "licenses": [{"expression": "Apache-2.0"}],
            },
        },
        "components": py + npm,
        "dependencies": py_edges + npm_edges,
    }


# -- dry run ----------------------------------------------------------------------------


def build(out: Path, epoch: int) -> list[Path]:
    env = {**os.environ, "SOURCE_DATE_EPOCH": str(epoch)}
    sh("uv", "build", "--offline", "--out-dir", str(out), env=env)
    return sorted(p for p in out.iterdir() if p.suffix in (".whl", ".gz"))


def smoke_install(wheel: Path, work: Path) -> dict[str, str]:
    venv = work / "venv"
    py = venv / ("Scripts" if os.name == "nt" else "bin") / "python"
    # Runtime dependencies straight from uv.lock (locked versions and hashes, no extras, no
    # dev tools), then the wheel itself without resolution: a pinned production install.
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(venv)}
    try:
        sh(
            "uv",
            "sync",
            "--frozen",
            "--offline",
            "--no-dev",
            "--no-install-project",
            "--python",
            sys.executable,
            env=env,
        )
        sh("uv", "pip", "install", "--offline", "--no-deps", "--python", str(py), str(wheel))
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"smoke install failed: {exc.stderr}") from None
    cli = py.parent / "insightflow"
    return {
        "version": sh(str(cli), "--version", cwd=work).strip(),
        "doctor": sh(str(cli), "doctor", "--zero-cost", "--format", "json", cwd=work),
    }


def run(out: Path) -> dict[str, Any]:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    import insightflow

    version = insightflow.__version__
    commit = sh("git", "rev-parse", "HEAD").strip()
    dirty = bool(sh("git", "status", "--porcelain").strip())
    epoch = int(sh("git", "log", "-1", "--format=%ct").strip())
    with tempfile.TemporaryDirectory(prefix="if-release-") as tmp:
        a = build(Path(tmp) / "a", epoch)
        b = build(Path(tmp) / "b", epoch)
        reproducible = {p.name: sha256(p) == sha256(q) for p, q in zip(a, b, strict=True)}
        for p in a:
            shutil.copy2(p, out / p.name)
        wheel = next(p for p in a if p.suffix == ".whl")
        smoke = smoke_install(wheel, Path(tmp))
    if not all(reproducible.values()):
        raise SystemExit(f"build is not reproducible: {reproducible}")
    installed = json.loads(smoke["doctor"])
    sbom = cyclonedx(version, commit, epoch)
    (out / "sbom.cdx.json").write_text(json.dumps(sbom, indent=2, sort_keys=True) + "\n")
    lic_py = subprocess.run(
        [
            sys.executable,
            "-m",
            "insightflow.cli.main",
            "doctor",
            "--licences",
            "--format",
            "markdown",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    (out / "licences-python.md").write_text(lic_py.stdout)
    lic_node = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_node_licences.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    (out / "licences-node.txt").write_text(lic_node.stdout + lic_node.stderr)
    att = sh(
        sys.executable, "-m", "insightflow.cli.main", "doctor", "--zero-cost", "--format", "json"
    )
    (out / "attestation.json").write_text(att)

    # Every shipped component needs a verified licence, except npm optionalDependencies that
    # npm skips on this platform (pnpm cannot report a package it did not install): those are
    # listed, not hidden.
    def platform_optional(c: dict[str, Any]) -> bool:
        return c["purl"].startswith("pkg:npm/") and c["scope"] == "optional"

    unknown = [
        c["purl"]
        for c in sbom["components"]
        if c["scope"] != "excluded" and "licenses" not in c and not platform_optional(c)
    ]
    unverified = [
        c["purl"] for c in sbom["components"] if platform_optional(c) and "licenses" not in c
    ]
    denied = [
        c["purl"] for c in sbom["components"] if c["scope"] != "excluded" and "licenses" in c
        and classify_expression(c["licenses"][0]["expression"]).value != "allowed"
    ]  # fmt: skip
    meta = {
        "name": "insightflow",
        "version": version,
        "commit": commit,
        "dirty": dirty,
        "source_date_epoch": epoch,
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "uv": sh("uv", "--version").strip(),
        "platform": f"{platform.system()} {platform.machine()}",
        "reproducible": reproducible,
        "smoke_install": {"version": smoke["version"], "zero_cost": installed.get("zero_cost_ok")},
        "sbom": {
            "components": len(sbom["components"]),
            "by_scope": {
                s: sum(1 for c in sbom["components"] if c["scope"] == s)
                for s in ("required", "optional", "excluded")
            },
            "shipped_without_licence": unknown,
            "platform_optional_unverified": unverified,
            "shipped_not_allowed": denied,
        },
        "licence_gates": {"python": lic_py.returncode == 0, "node": lic_node.returncode == 0},
        "signed": False,
    }
    (out / "release.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    sums = "".join(
        f"{sha256(p)}  {p.name}\n" for p in sorted(out.iterdir()) if p.name != "SHA256SUMS"
    )
    (out / "SHA256SUMS").write_text(sums)
    problems = [k for k, ok in meta["licence_gates"].items() if not ok]
    if problems or unknown or denied or installed.get("zero_cost_ok") is not True:
        raise SystemExit(
            f"release dry run failed: gates={problems} unknown={unknown} denied={denied} zero_cost={installed.get('zero_cost_ok')}"
        )
    return meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "release")
    args = ap.parse_args(argv)
    meta = run(args.out)
    print(
        json.dumps(
            {
                k: meta[k]
                for k in ("version", "commit", "dirty", "reproducible", "sbom", "licence_gates")
            },
            indent=2,
        )
    )
    print(f"release dry run written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
