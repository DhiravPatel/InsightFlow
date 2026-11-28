"""ADR-001: lower layers never import higher layers (static check over src/)."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "insightflow"

LAYER = {
    "errors": 1, "_seal": 1, "config": 1, "context": 1, "obs": 1,
    "catalog": 2, "semantic": 2, "ir": 2,
    "policy": 3, "valueindex": 3, "normalize": 3, "understand": 3, "vql": 3,
    "compile": 4, "execute": 4, "cache": 4, "audit": 4,
    "verify": 5, "evidence": 5, "claims": 5, "confidence": 5,
    "router": 6, "rag": 6, "agent": 6, "models": 6,
    "charts": 7, "narrative": 7, "plugins": 7,
    "api": 8, "cli": 8, "integrations": 8, "eval": 8, "packs": 8, "jobs": 8, "improve": 8, "browser": 8,
}  # fmt: skip


def _package(path: Path) -> str:
    rel = path.relative_to(SRC).parts
    return rel[0].removesuffix(".py")


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("insightflow.")
        ):
            found.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("insightflow."):
                    found.add(a.name.split(".")[1])
    return found


def test_every_package_has_a_layer() -> None:
    packages = {p.name.removesuffix(".py") for p in SRC.iterdir()
                if (p.is_dir() and (p / "__init__.py").exists()) or (p.suffix == ".py" and p.name != "__init__.py")}  # fmt: skip
    assert packages <= set(LAYER), sorted(packages - set(LAYER))


def test_no_upward_imports() -> None:
    violations = []
    for path in SRC.rglob("*.py"):
        if path.parent == SRC and path.name == "__init__.py":
            continue  # the top-level package re-exports the public API
        pkg = _package(path)
        for target in _imports(path):
            if LAYER.get(target, 0) > LAYER[pkg]:
                violations.append(
                    f"{path.relative_to(SRC)} ({pkg}, L{LAYER[pkg]}) imports {target} (L{LAYER[target]})"
                )
    assert violations == []
