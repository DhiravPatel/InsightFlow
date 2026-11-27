"""Section-aware chunking (§48).

Markdown headings (``#``..``####``) and numbered clause headings ("§3.2 Discount cap",
"3.2 Discount cap") start sections; each chunk stays inside one section and one page, is at
most ``max_chars`` long and breaks on paragraph, then sentence boundaries. Chunk ids are a
hash of (document content hash, ordinal) so re-ingesting identical text reproduces them.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

MAX_CHARS = 900
_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_CLAUSE = re.compile(r"^(§\s?\d+(?:\.\d+)*|\d+(?:\.\d+)+)\s+[A-Z][^.]{2,80}$")
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])")


@dataclass(frozen=True, slots=True)
class Chunk:
    ordinal: int
    section: str  # heading path, e.g. "Discount SOP > §3.2 Discount cap"
    page: int  # 1-based
    text: str

    def chunk_id(self, content_hash: str) -> str:
        return hashlib.sha256(f"{content_hash}:{self.ordinal}".encode()).hexdigest()[:20]


def _split_long(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    out, cur = [], ""
    for s in _SENT.split(text):
        if cur and len(cur) + 1 + len(s) > limit:
            out.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
        while len(cur) > limit:  # a single very long sentence
            out.append(cur[:limit])
            cur = cur[limit:]
    if cur:
        out.append(cur)
    return out


def chunk_pages(pages: tuple[str, ...], title: str, max_chars: int = MAX_CHARS) -> list[Chunk]:
    chunks: list[Chunk] = []
    path: list[tuple[int, str]] = []  # (level, heading)

    def section() -> str:
        return " > ".join([title, *(h for _, h in path)]) if path else title

    def flush(buf: list[str], page_no: int) -> None:
        text = "\n".join(buf).strip()
        buf.clear()
        if not text:
            return
        paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        cur = ""
        for para in paras:
            for piece in _split_long(para, max_chars):
                if cur and len(cur) + 2 + len(piece) > max_chars:
                    chunks.append(Chunk(len(chunks), section(), page_no, cur))
                    cur = piece
                else:
                    cur = f"{cur}\n\n{piece}".strip()
        if cur:
            chunks.append(Chunk(len(chunks), section(), page_no, cur))

    for page_no, page in enumerate(pages, start=1):
        buf: list[str] = []
        for line in page.splitlines():
            h = _HEADING.match(line)
            clause = _CLAUSE.match(line.strip()) if not h else None
            if h or clause:
                flush(buf, page_no)
                level = len(h.group(1)) if h else 5
                heading = h.group(2) if h else line.strip()
                while path and path[-1][0] >= level:
                    path.pop()
                path.append((level, heading))
                continue
            buf.append(line)
        flush(buf, page_no)
    return chunks
