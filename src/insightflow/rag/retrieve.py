"""Hybrid retrieval (§51, IX.8.3): lexical rankers fused by reciprocal rank fusion (RRF),
diversity (max chunks per document) and an evidence-strength test for abstention.

Rankers: BM25 over title + section + text, and BM25 over title + section only (headings
carry clause names such as "§3.2 Discount cap"). A vector ranker plugs into the same fusion
when an embedder is configured (``[vector]``/``[embed]``); none ships in this release, so
retrieval is lexical-only (ADR-031). Access control is applied inside every ranker's query.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from insightflow.rag.store import Access, DocumentStore, Hit

RRF_K = 60
MAX_PER_DOC = 2
MIN_COVERAGE = 0.5
STOPWORDS = frozenset(
    [
        "a",
        "about",
        "above",
        "after",
        "all",
        "also",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "my",
        "no",
        "nor",
        "not",
        "of",
        "on",
        "or",
        "our",
        "ours",
        "please",
        "say",
        "says",
        "said",
        "should",
        "show",
        "tell",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "ka",
        "ki",
        "ke",
        "ko",
        "hai",
        "hain",
        "tha",
        "thi",
        "kya",
        "kitna",
        "kitni",
        "kitne",
        "mein",
        "me",
        "se",
        "aur",
        "bhi",
        "our",
        "document",
        "documents",
        "doc",
        "docs",
    ]
)
_TOKEN = re.compile(r"[a-z][a-z0-9]+")


def terms(text: str) -> list[str]:
    """Content terms of a (normalized) question, in order, without duplicates."""
    out = [t for t in _TOKEN.findall(text.lower()) if t not in STOPWORDS]
    return list(dict.fromkeys(out))


def match_expr(ts: Sequence[str], columns: str | None = None) -> str:
    body = " OR ".join(f'"{t}"' for t in ts)
    if not body:
        return ""
    return f"{{{columns}}} : ({body})" if columns else body


def _stem(t: str) -> str:
    return t[:5] if len(t) > 5 else t


def coverage(ts: Sequence[str], hit: Hit) -> tuple[float, list[str]]:
    hay = f"{hit.title} {hit.section} {hit.text}".lower()
    matched = [t for t in ts if _stem(t) in hay]
    return (len(matched) / len(ts) if ts else 0.0), matched


@dataclass(frozen=True, slots=True)
class Scored:
    hit: Hit
    rrf: float
    coverage: float
    matched: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Retrieval:
    query_terms: tuple[str, ...]
    hits: tuple[Scored, ...]
    abstain_reason: str | None = None

    @property
    def top(self) -> Scored | None:
        return self.hits[0] if self.hits else None


Ranker = Callable[[Sequence[str]], list[Hit]]


def retrieve(
    store: DocumentStore,
    tenant_id: str,
    question: str,
    access: Access,
    *,
    top_k: int = 5,
    max_per_doc: int = MAX_PER_DOC,
    min_coverage: float = MIN_COVERAGE,
    include_superseded: bool = False,
    extra_terms: Sequence[str] = (),
    doc_ids: Sequence[str] | None = None,
    collections: Sequence[str] | None = None,
) -> Retrieval:
    ts = list(dict.fromkeys([*terms(question), *(t for t in extra_terms if t not in STOPWORDS)]))
    if not ts:
        return Retrieval((), (), "the question has no searchable terms")
    if collections is not None:  # narrow to the requested collections, never widen
        wanted = set(collections)
        allowed = wanted if "*" in access.collections else wanted & set(access.collections)
        access = Access(frozenset(allowed), access.roles, access.units)
    if not access.collections:
        return Retrieval(tuple(ts), (), "no document collection is readable for you")

    def body(q: Sequence[str]) -> list[Hit]:
        return store.search(
            tenant_id,
            match_expr(q),
            access,
            weights=(1.0, 1.0, 1.0),
            include_superseded=include_superseded,
            limit=40,
            doc_ids=doc_ids,
        )

    def headings(q: Sequence[str]) -> list[Hit]:
        return store.search(
            tenant_id,
            match_expr(q, "title section"),
            access,
            weights=(1.0, 2.0, 0.0),
            include_superseded=include_superseded,
            limit=40,
            doc_ids=doc_ids,
        )

    fused: dict[int, float] = {}
    by_id: dict[int, Hit] = {}
    for ranker in (body, headings):
        for rank, h in enumerate(ranker(ts), start=1):
            fused[h.rowid] = fused.get(h.rowid, 0.0) + 1.0 / (RRF_K + rank)
            by_id[h.rowid] = h
    scored = []
    for rowid, score in fused.items():
        cov, matched = coverage(ts, by_id[rowid])
        scored.append(Scored(by_id[rowid], score, cov, tuple(matched)))
    scored.sort(key=lambda s: (-s.rrf, -s.coverage, s.hit.rowid))
    per_doc: dict[tuple[str, int], int] = {}
    kept: list[Scored] = []
    for s in scored:
        key = (s.hit.doc_id, s.hit.version)
        if per_doc.get(key, 0) >= max_per_doc:
            continue
        per_doc[key] = per_doc.get(key, 0) + 1
        kept.append(s)
        if len(kept) >= top_k:
            break
    reason = None
    if not kept:
        reason = "no readable document matches the question"
    elif kept[0].coverage < min_coverage and len(kept[0].matched) < 2:
        reason = f"the best passage covers only {len(kept[0].matched)} of {len(ts)} question terms"
    return Retrieval(tuple(ts), tuple(kept), reason)
