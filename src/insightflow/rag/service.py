"""Document service: ingestion from files/directories and principal-scoped retrieval.

Metadata per document comes from Markdown front matter or, for PDF/DOCX, a sidecar
``<file>.yaml``: ``id``, ``title``, ``collection``, ``effective_from`` and optional
``acl: {roles: [...], units: [...]}``. Directory sync re-ingests only changed files
(content hash) and can remove documents whose files disappeared (ZC-OPS-07).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, get_args

import yaml

from insightflow.ir.nodes import Collection
from insightflow.policy.engine import PolicyDecision
from insightflow.rag.answer import RagAnswer, compose
from insightflow.rag.extensions import CollectionLoader
from insightflow.rag.extract import SUPPORTED, DocumentError, Extracted, extract
from insightflow.rag.retrieve import Retrieval, retrieve
from insightflow.rag.store import Access, DocumentStore, IngestResult

COLLECTIONS: frozenset[str] = frozenset(get_args(Collection))
_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,95}$")


@dataclass
class SyncReport:
    results: list[IngestResult] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(1 for r in self.results if r.status == status)


def access_for(decision: PolicyDecision, roles: Iterable[str]) -> Access:
    return Access(frozenset(decision.collections), frozenset(roles), decision.doc_units)


class DocumentService:
    def __init__(self, store: DocumentStore, loaders: Sequence[CollectionLoader] = ()) -> None:
        self.store = store
        #: EX-02 plugin loaders by file suffix.
        self.loaders: dict[str, CollectionLoader] = {}
        for ld in loaders:
            self.add_loader(ld)

    def add_loader(self, loader: CollectionLoader) -> None:
        loader.validate()
        for s in loader.suffixes:
            if s in self.loaders:
                raise DocumentError(f"suffix {s!r} already has a loader", code="IF-PLUGIN-INVALID")
        for s in loader.suffixes:
            self.loaders[s] = loader

    def _extract(self, path: Path) -> Extracted:
        loader = self.loaders.get(path.suffix.lower())
        return loader.extract(path)[0] if loader is not None else extract(path)

    def _meta(
        self, path: Path, extracted_meta: dict[str, Any], overrides: dict[str, Any]
    ) -> dict[str, Any]:
        sidecar = path.with_name(path.name + ".yaml")
        meta: dict[str, Any] = {}
        if sidecar.is_file():
            loaded = yaml.safe_load(sidecar.read_text(encoding="utf-8")) or {}
            if not isinstance(loaded, dict):
                raise DocumentError(f"{sidecar.name} must be a mapping")
            meta.update(loaded)
        meta.update(extracted_meta)
        meta.update({k: v for k, v in overrides.items() if v is not None})
        meta.setdefault("id", re.sub(r"[^a-z0-9_.-]+", "_", path.stem.lower()))
        meta.setdefault("title", path.stem.replace("-", " ").replace("_", " ").title())
        doc_id = str(meta["id"])
        if not _ID.match(doc_id):
            raise DocumentError(f"invalid document id {doc_id!r}")
        if meta.get("collection") not in COLLECTIONS:
            raise DocumentError(
                f"{path.name}: collection must be one of {sorted(COLLECTIONS)}, "
                f"got {meta.get('collection')!r}"
            )
        return meta

    def ingest_file(
        self,
        tenant_id: str,
        path: Path,
        *,
        actor: str,
        today: date | None = None,
        **overrides: Any,
    ) -> IngestResult:
        ex = self._extract(path)
        meta = self._meta(path, ex.meta, overrides)
        acl = meta.get("acl") or {}
        return self.store.ingest(
            tenant_id,
            ex,
            doc_id=str(meta["id"]),
            collection=str(meta["collection"]),
            title=str(meta["title"]),
            source=path.name,
            effective_from=meta.get("effective_from"),
            acl_roles=acl.get("roles", ()),
            acl_units=acl.get("units", ()),
            actor=actor,
            today=today,
        )

    def sync_directory(
        self,
        tenant_id: str,
        directory: Path,
        *,
        actor: str,
        remove_missing: bool = False,
        today: date | None = None,
        pace: Callable[[], None] | None = None,
    ) -> SyncReport:
        """``pace`` is called before each file (ZC-OPS-07 idle-window and CPU throttling)."""
        rep = SyncReport()
        seen: set[str] = set()
        kinds = set(SUPPORTED) | set(self.loaders)
        files = sorted(p for p in directory.rglob("*") if p.suffix.lower() in kinds)
        for p in files:
            if pace is not None:
                pace()
            try:
                r = self.ingest_file(tenant_id, p, actor=actor, today=today)
            except DocumentError as exc:
                rep.errors.append(f"{p.name}: {exc.detail}")
                continue
            rep.results.append(r)
            seen.add(r.doc_id)
        if remove_missing:
            for d in {x["doc_id"] for x in self.store.documents(tenant_id)} - seen:
                self.store.remove(tenant_id, d)
                rep.removed.append(d)
        return rep

    def search(self, tenant_id: str, question: str, access: Access, **kw: Any) -> Retrieval:
        return retrieve(self.store, tenant_id, question, access, **kw)

    def answer(
        self, tenant_id: str, question: str, access: Access, **kw: Any
    ) -> tuple[Retrieval, RagAnswer]:
        r = retrieve(self.store, tenant_id, question, access, **kw)
        return r, compose(r, self.store, tenant_id, access, question)
