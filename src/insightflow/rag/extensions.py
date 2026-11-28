"""Custom document collections: a loader and an ACL mapper (EX-02, IF-SYS-008).

A loader adds a file type (for example a wiki or ticketing export) to the document index. It
turns one file into text pages plus metadata; the ACL mapper turns that metadata into
InsightFlow document ACLs (roles and org units), for example by mapping the source system's
groups onto policy roles.

Documents still land in one of the closed IR collection categories (``Retrieve.collections``
is part of the IR schema, so a plugin cannot widen it; ADR-055). Everything after loading is
the built-in path: content-hash versioning, chunking, FTS5, ACL prefilter in SQL, extractive
quotes and verified citations. A loader cannot reach the store or the policy engine. Its
output is bounded and validated:

* the file is at most ``MAX_DOC_BYTES`` before the loader sees it;
* pages are strings, at most 2,000 pages and ``MAX_DOC_BYTES`` of text in total;
* the ACL mapper must return ``{"roles": [...], "units": [...]}`` of identifiers. An empty
  mapping means "collection grants only", never "everyone".
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_args

from insightflow.ir.nodes import Collection
from insightflow.rag.extract import MAX_DOC_BYTES, SUPPORTED, DocumentError, Extracted

_SUFFIX = re.compile(r"^\.[a-z0-9]{1,10}$")
_ACL_ID = re.compile(r"^[A-Za-z0-9_.:@-]{1,128}$")
MAX_PAGES = 2000


@dataclass(frozen=True, slots=True)
class LoadedDocument:
    pages: tuple[str, ...]
    meta: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CollectionLoader:
    name: str
    suffixes: tuple[str, ...]
    collection: str  # one of the IR collection categories
    load: Callable[[Path], LoadedDocument]
    acl: Callable[[Mapping[str, Any], Path], Mapping[str, Any]] = lambda _m, _p: {}

    def validate(self) -> None:
        if not re.match(r"^[a-z][a-z0-9_]{1,63}$", self.name):
            raise DocumentError(f"invalid loader name {self.name!r}", code="IF-PLUGIN-INVALID")
        if self.collection not in get_args(Collection):
            raise DocumentError(
                f"loader {self.name!r}: collection must be one of {sorted(get_args(Collection))}",
                code="IF-PLUGIN-INVALID",
            )
        for s in self.suffixes:
            if not _SUFFIX.match(s) or s in SUPPORTED:
                raise DocumentError(
                    f"loader {self.name!r}: suffix {s!r} is invalid or built in",
                    code="IF-PLUGIN-INVALID",
                )

    def extract(self, path: Path) -> tuple[Extracted, dict[str, Any]]:
        """Run the loader and the ACL mapper with the bounds above; return (text, acl)."""
        if not path.is_file():
            raise DocumentError(f"not a file: {path.name}")
        if path.stat().st_size > MAX_DOC_BYTES:
            raise DocumentError(f"{path.name} is larger than {MAX_DOC_BYTES} bytes")
        try:
            doc = self.load(path)
        except DocumentError:
            raise
        except Exception as exc:  # a plugin bug is one bad file, never a crashed sync
            raise DocumentError(
                f"loader {self.name!r} failed on {path.name} ({type(exc).__name__})"
            ) from None
        if not isinstance(doc, LoadedDocument) or not all(isinstance(p, str) for p in doc.pages):
            raise DocumentError(f"loader {self.name!r} must return LoadedDocument with text pages")
        if (
            not doc.pages
            or len(doc.pages) > MAX_PAGES
            or sum(len(p) for p in doc.pages) > MAX_DOC_BYTES
        ):
            raise DocumentError(f"loader {self.name!r}: {path.name} is empty or too large")
        meta = dict(doc.meta)
        # The loader's declared category wins: file content must not move a document into a
        # collection that other roles are granted.
        meta["collection"] = self.collection
        try:
            raw_acl = self.acl(meta, path)
        except Exception as exc:
            raise DocumentError(
                f"ACL mapper of {self.name!r} failed ({type(exc).__name__})"
            ) from None
        acl: dict[str, Any] = {}
        for key in ("roles", "units"):
            vals = list((raw_acl or {}).get(key) or ())
            if not all(isinstance(v, str) and _ACL_ID.match(v) for v in vals):
                raise DocumentError(f"ACL mapper of {self.name!r} returned invalid {key}")
            if vals:
                acl[key] = vals
        unknown = set(raw_acl or {}) - {"roles", "units"}
        if unknown:
            raise DocumentError(
                f"ACL mapper of {self.name!r} returned unknown keys {sorted(unknown)}"
            )
        meta["acl"] = acl
        return Extracted(tuple(doc.pages), meta, f"plugin:{self.name}"), acl
