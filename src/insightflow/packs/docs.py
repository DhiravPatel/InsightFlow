"""Fixture documents (FX-03): Markdown with front matter, optional PDF copy.

The PDF writer is a minimal stdlib implementation (PDF 1.4, Helvetica, WinAnsi text) so the
fixtures exercise the real PDF extraction path without a new dependency. Characters outside
Latin-1 (e.g. ``₹``) are written as ``Rs.`` in the PDF.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

LINES_PER_PAGE = 46


@dataclass(frozen=True, slots=True)
class FixtureDoc:
    filename: str  # without extension
    meta: dict[str, Any]
    body: str
    pdf: bool = False
    truth: dict[str, Any] = field(default_factory=dict)

    @property
    def doc_id(self) -> str:
        return str(self.meta["id"])


def _pdf_text(s: str) -> str:
    s = s.replace("₹", "Rs. ").replace("\u2013", "-").replace("\u2014", "-")
    s = s.replace("§", "Sec. ")
    s = s.encode("latin-1", "replace").decode("latin-1")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_pdf(path: Path, title: str, body: str) -> Path:
    lines = [title, ""] + [ln.lstrip("# ") for ln in body.splitlines()]
    pages = [lines[i : i + LINES_PER_PAGE] for i in range(0, len(lines), LINES_PER_PAGE)] or [[]]
    objs: list[bytes] = []
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(pages)))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    font_obj = 3 + 2 * len(pages)
    for i, page in enumerate(pages):
        ops = ["BT", "/F1 11 Tf", "14 TL", "50 800 Td"]
        for ln in page:
            ops.append(f"({_pdf_text(ln)}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {4 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 {font_obj} 0 R >> >> >>".encode()
        )
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objs.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body_bytes in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body_bytes + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


def write_docs(docs: list[FixtureDoc], directory: Path) -> list[Path]:
    """Write each document as Markdown (front matter) and, when flagged, as a PDF whose
    metadata lives in ``<name>.pdf.yaml`` next to it."""
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for d in docs:
        md = directory / f"{d.filename}.md"
        front = yaml.safe_dump(d.meta, sort_keys=False, allow_unicode=True).strip()
        md.write_text(f"---\n{front}\n---\n{d.body}\n", encoding="utf-8")
        paths.append(md)
        if d.pdf:
            pdf = write_pdf(directory / f"{d.filename}.pdf", str(d.meta["title"]), d.body)
            meta = dict(d.meta, id=f"{d.meta['id']}_pdf", title=f"{d.meta['title']} (PDF)")
            (directory / f"{d.filename}.pdf.yaml").write_text(
                yaml.safe_dump(meta, sort_keys=False, allow_unicode=True), encoding="utf-8"
            )
            paths.append(pdf)
    return paths
