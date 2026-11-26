"""Load semantic model YAML (ADR-004): safe YAML -> pydantic schema -> lint/resolve."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from insightflow.catalog.connectors.base import CatalogSnapshot
from insightflow.errors import SemanticModelError
from insightflow.semantic.lint import ResolvedModel, resolve
from insightflow.semantic.model import SemanticModel

MAX_MODEL_BYTES = 5 * 1024 * 1024


def parse_model(document: Any) -> SemanticModel:
    if not isinstance(document, dict):
        raise SemanticModelError("semantic model must be a YAML mapping")
    try:
        return SemanticModel.model_validate(document)
    except ValidationError as exc:
        issues = tuple(
            f"ERROR [SCHEMA] {'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors()
        )
        raise SemanticModelError(
            f"semantic model failed schema validation ({len(issues)} issue(s))", issues=issues
        ) from None


def load_model_text(text: str, catalog: CatalogSnapshot | None = None) -> ResolvedModel:
    if len(text.encode("utf-8")) > MAX_MODEL_BYTES:
        raise SemanticModelError(f"semantic model larger than {MAX_MODEL_BYTES} bytes")
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SemanticModelError(f"semantic model is not valid YAML: {exc}") from None
    return resolve(parse_model(document), catalog)


def load_model_file(
    path: str | Path, catalog: CatalogSnapshot | None = None
) -> tuple[ResolvedModel, str]:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise SemanticModelError(f"cannot read semantic model {p}: {exc.strerror}") from None
    return load_model_text(text, catalog), text
