"""Extractive document answers with citations (§52, IX.8.3) and citation verification
(IF-SYS-110-V04).

Answers are only quotes from retrieved chunks (≤ 40 words each), never generated text, so a
document cannot inject instructions into the answer. Each quote names document id, title,
version, section, page and content hash. When an earlier version of a cited document says
something different, both are shown with their effective dates (IF-SYS-107-V02).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from insightflow.claims.checker import extract
from insightflow.rag.retrieve import Retrieval, Scored, _stem, terms
from insightflow.rag.store import Access, DocumentStore, Hit

MAX_QUOTE_WORDS = 40
MAX_QUOTES = 3
_SENT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z“\"(])|\n+")


@dataclass(frozen=True, slots=True)
class Quote:
    text: str
    start: int  # offset in the chunk text
    end: int


@dataclass
class RagAnswer:
    text: str
    citations: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    abstain_reason: str | None = None


def _sentences(text: str) -> list[tuple[int, int]]:
    spans, pos = [], 0
    for part in _SENT.split(text):
        start = text.find(part, pos)
        if start < 0:
            continue
        pos = start + len(part)
        if part.strip():
            spans.append((start, start + len(part)))
    return spans or [(0, len(text))]


def best_quote(text: str, query_terms: tuple[str, ...]) -> Quote:
    """The best sentence (most query terms, a stated number breaks ties), extended by an
    adjacent sentence that also mentions a query term while the quote stays <= 40 words."""
    spans = _sentences(text)

    def score(i: int) -> float:
        low = text[spans[i][0] : spans[i][1]].lower()
        hits = sum(1 for t in query_terms if _stem(t) in low)
        return hits + (0.5 if hits and re.search(r"\d", low) else 0.0)

    best = max(range(len(spans)), key=lambda i: (score(i), -i))
    lo, hi = best, best
    for j in (best - 1, best + 1):
        if 0 <= j < len(spans) and score(j) >= 1:
            a, b = spans[min(lo, j)][0], spans[max(hi, j)][1]
            if len(text[a:b].split()) <= MAX_QUOTE_WORDS:
                lo, hi = min(lo, j), max(hi, j)
    start, end = spans[lo][0], spans[hi][1]
    words = list(re.finditer(r"\S+", text[start:end]))
    if len(words) > MAX_QUOTE_WORDS:
        end = start + words[MAX_QUOTE_WORDS - 1].end()
    return Quote(text[start:end].strip(), start, end)


def _anchor(section: str) -> str:
    return section.split(" > ")[-1]


def citation(n: int, hit: Hit, quote: Quote) -> dict[str, Any]:
    return {
        "n": n,
        "doc_id": hit.doc_id,
        "title": hit.title,
        "collection": hit.collection,
        "version": hit.version,
        "status": hit.status,
        "effective_from": hit.effective_from,
        "section": _anchor(hit.section),
        "page": hit.page,
        "content_hash": hit.content_hash,
        "chunk_id": hit.chunk_id,
        "quote": quote.text,
        "suspicious": hit.suspicious,
    }


def describe(c: dict[str, Any]) -> str:
    return (
        f"{c['title']} v{c['version']}, {c['section']}"
        + (f", page {c['page']}" if c["page"] > 1 else "")
        + f" (effective {c['effective_from']})"
    )


#: Words that name a kind of document ("the discount SOP", "the Client SLA annexure").
DOC_NOUNS = (
    "sop|sops|policy|policies|playbook|sla|manual|agreement|contract|charter|matrix|plan"
    "|notes|note|okrs|okr|standard|annexure|handbook|guidelines?|document|doc|memo|circular"
    "|notice|targets"
)
_NAMED = re.compile(
    r"\bwhat (?:does|do) (?:the |our )?(?P<a>[a-z0-9&'\- ]{2,80}?) (?:say|state|mention)\b"
    r"|\b(?:according to|as per|per|in) (?:the |our )(?P<b>[a-z0-9&'\- ]{0,60}?\b(?:"
    + DOC_NOUNS
    + r"))\b"
)


def named_document(question: str) -> list[str]:
    """Content words of the document a question names ("according to the targets document"
    -> ["targets"]), or [] when it names none."""
    m = _NAMED.search(question.lower())
    if not m:
        return []
    return terms(m.group("a") or m.group("b") or "")


def _title_stems(hit: Hit) -> set[str]:
    return {_stem(t) for t in terms(hit.title)}


def _names(hit: Hit, words: list[str]) -> bool:
    """The hit's document title carries most of the named words."""
    specific = [w for w in words if w not in ("document", "doc")]
    if not specific:
        return False
    title = " ".join(terms(hit.title))
    found = sum(1 for w in specific if _stem(w) in title)
    return found >= max(1, -(-len(specific) // 2))


def _heading_terms(s: Scored, query_terms: tuple[str, ...]) -> int:
    """Query terms in the passage's own section heading, not counting words of its document
    title (every section of "Labour compliance policy" shares those)."""
    heading = _anchor(s.hit.section).lower()
    title = _title_stems(s.hit)
    return sum(1 for t in query_terms if _stem(t) in heading and _stem(t) not in title)


def select(retrieval: Retrieval, question: str = "") -> list[Scored]:
    """ACC-T10: the passages to cite.

    * A question that names a document cites only that document when it was retrieved.
    * Further passages are kept only when nearly as relevant as the first (coverage) and, when
      the first passage's own heading matches the question, when theirs matches as well: a
      neighbouring section of the same document does not support the answer.
    """
    hits = list(retrieval.hits)
    words = named_document(question) if question else []
    if words:
        named = [s for s in hits if _names(s.hit, words)]
        if named:
            hits = named
    picked = hits[:MAX_QUOTES]
    top_cov = picked[0].coverage
    picked = [s for s in picked if s.coverage >= top_cov * 0.6]
    top_head = _heading_terms(picked[0], retrieval.query_terms)
    if top_head:
        picked = [picked[0]] + [
            s for s in picked[1:] if _heading_terms(s, retrieval.query_terms) >= top_head
        ]
    return picked


def compose(
    retrieval: Retrieval,
    store: DocumentStore,
    tenant_id: str,
    access: Access,
    question: str = "",
) -> RagAnswer:
    if retrieval.abstain_reason or not retrieval.hits:
        return RagAnswer("", abstain_reason=retrieval.abstain_reason or "no evidence")
    picked = select(retrieval, question)
    out = RagAnswer("")
    lines = []
    for n, s in enumerate(picked, start=1):
        q = best_quote(s.hit.text, retrieval.query_terms)
        c = citation(n, s.hit, q)
        out.citations.append(c)
        lines.append(f"{describe(c)}: “{q.text}” [{n}]")
        if s.hit.suspicious:
            out.notes.append(
                f"[{n}] contains text that reads like instructions to the system; it is shown "
                "as quoted evidence only and was not acted on."
            )
    out.text = "\n".join(lines)
    _earlier_versions(out, retrieval, store, tenant_id, access)
    return out


def _earlier_versions(
    out: RagAnswer, retrieval: Retrieval, store: DocumentStore, tenant_id: str, access: Access
) -> None:
    """IF-SYS-107-V02: show what a superseded version of a cited document said, if it differs."""
    from insightflow.rag.retrieve import retrieve

    cited = {c["doc_id"]: c for c in out.citations}
    for doc_id, c in cited.items():
        older = retrieve(
            store,
            tenant_id,
            " ".join(retrieval.query_terms),
            access,
            include_superseded=True,
            doc_ids=[doc_id],
            top_k=6,
        )
        for s in older.hits:
            h = s.hit
            if h.status != "superseded" or _anchor(h.section) != c["section"]:
                continue
            q = best_quote(h.text, retrieval.query_terms)
            if q.text != c["quote"]:
                n = len(out.citations) + 1
                old = citation(n, h, q)
                out.citations.append(old)
                out.notes.append(
                    f"An earlier version ({describe(old)}, superseded) says: “{q.text}” [{n}]. "
                    f"The current version [{c['n']}] is quoted above."
                )
                break


@dataclass
class CitationReport:
    verified: int = 0
    failures: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures


def verify(
    text: str, citations: list[dict[str, Any]], store: DocumentStore, tenant_id: str
) -> CitationReport:
    """IF-SYS-110-V04: every quote is an exact span of the cited chunk, and every number in the
    answer text appears in a cited quote."""
    rep = CitationReport()
    numbers: set[Decimal] = set()
    for c in citations:
        chunk = next(
            (
                h
                for h in store.chunks_of(tenant_id, c["doc_id"], current_only=False)
                if h.chunk_id == c["chunk_id"]
            ),
            None,
        )
        if chunk is None or c["quote"] not in chunk.text or chunk.content_hash != c["content_hash"]:
            rep.failures.append(f"[{c['n']}] quote is not a span of the cited chunk")
            continue
        rep.verified += 1
        numbers |= {cl.value for cl in extract(c["quote"]) if isinstance(cl.value, Decimal)}
    cleaned = text
    for c in citations:  # descriptors (title, version, section, page, date) are references
        cleaned = cleaned.replace(describe(c), "")
    cleaned = re.sub(r"\[\d+\]", "", cleaned)
    for cl in extract(cleaned):
        if cl.kind == "number" and isinstance(cl.value, Decimal) and cl.value not in numbers:
            rep.failures.append(f"number {cl.raw!r} is not in any cited quote")
    return rep
