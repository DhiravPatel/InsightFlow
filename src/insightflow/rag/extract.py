"""Document text extraction (§47): Markdown/text natively, PDF and DOCX through the `[docs]`
extra (pypdf, python-docx; imported lazily). Every format yields pages of plain text so
citations can name a page; Markdown front matter carries document metadata.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from insightflow.errors import InsightFlowError

MAX_DOC_BYTES = 20 * 1024 * 1024
SUPPORTED = (".md", ".markdown", ".txt", ".pdf", ".docx")


class DocumentError(InsightFlowError):
    code = "IF-DOC-INVALID"


@dataclass(frozen=True, slots=True)
class Extracted:
    pages: tuple[str, ...]  # one entry per page (a single entry for text formats)
    meta: dict[str, Any] = field(default_factory=dict)
    fmt: str = "text"

    @property
    def text(self) -> str:
        return "\n\n".join(self.pages)

    @property
    def content_hash(self) -> str:
        return "sha256:" + hashlib.sha256(self.text.encode("utf-8")).hexdigest()


_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def parse_front_matter(text: str) -> tuple[dict[str, Any], str]:
    m = _FRONT.match(text)
    if not m:
        return {}, text
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as exc:
        raise DocumentError(f"invalid front matter: {exc}") from None
    if not isinstance(meta, dict):
        raise DocumentError("front matter must be a mapping")
    return meta, text[m.end() :]


def extract(path: Path) -> Extracted:
    if not path.is_file():
        raise DocumentError(f"not a file: {path}")
    if path.stat().st_size > MAX_DOC_BYTES:
        raise DocumentError(f"{path.name} is larger than {MAX_DOC_BYTES} bytes")
    suffix = path.suffix.lower()
    if suffix in (".md", ".markdown", ".txt"):
        meta, body = parse_front_matter(path.read_text(encoding="utf-8"))
        return Extracted((body,), meta, "markdown" if suffix != ".txt" else "text")
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:  # pragma: no cover - depends on the [docs] extra
            raise DocumentError("PDF extraction needs the [docs] extra (pypdf)") from None
        try:
            reader = PdfReader(str(path))
            pages = tuple((p.extract_text() or "").strip() for p in reader.pages)
        except Exception as exc:  # pypdf raises many exception types for broken files
            raise DocumentError(f"cannot read PDF {path.name}: {type(exc).__name__}") from None
        return Extracted(pages, {}, "pdf")
    if suffix == ".docx":
        try:
            import docx
        except ImportError:  # pragma: no cover - depends on the [docs] extra
            raise DocumentError("DOCX extraction needs the [docs] extra (python-docx)") from None
        try:
            d = docx.Document(str(path))
        except Exception as exc:
            raise DocumentError(f"cannot read DOCX {path.name}: {type(exc).__name__}") from None
        lines = []
        for p in d.paragraphs:
            style = (p.style.name or "").lower() if p.style is not None else ""
            level = re.search(r"heading (\d)", style)
            prefix = "#" * int(level.group(1)) + " " if level else ""
            if p.text.strip():
                lines.append(prefix + p.text.strip())
        return Extracted(("\n\n".join(lines),), {}, "docx")
    raise DocumentError(f"unsupported document type {suffix!r}; supported: {SUPPORTED}")
