"""Document index (§46, §50, §51): SQLite WAL + FTS5 (porter stemming), local and offline.

* **Versions:** a document id may have several versions; the one with the latest
  ``effective_from`` that is not in the future is ``current``, the rest ``superseded``
  (kept for conflict reporting, IF-SYS-107-V02). Re-ingesting identical text is a no-op
  (content hash, ZC-OPS-07 incremental refresh).
* **ACL pre-filter (IX.8.3, SEC2-02):** collection grants, document roles and org units are
  conditions *inside* the retrieval SQL, so a chunk the principal may not read is never
  ranked, counted or returned.
* **Injection flag:** chunks whose text looks like instructions to the system are stored
  with ``suspicious = 1``; they can be quoted as evidence but are never used for threshold
  extraction or planning (SEC2-02).
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from insightflow.rag.chunk import chunk_pages
from insightflow.rag.extract import DocumentError, Extracted
from insightflow.understand.guard import screen

SCHEMA_VERSION = 1
_DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents (
    pk INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL, doc_id TEXT NOT NULL, version INTEGER NOT NULL,
    collection TEXT NOT NULL, title TEXT NOT NULL, source TEXT NOT NULL, fmt TEXT NOT NULL,
    content_hash TEXT NOT NULL, effective_from TEXT NOT NULL, status TEXT NOT NULL,
    ingested_at TEXT NOT NULL, ingested_by TEXT NOT NULL,
    UNIQUE (tenant_id, doc_id, version)
);
CREATE TABLE IF NOT EXISTS doc_acl (
    doc_pk INTEGER NOT NULL REFERENCES documents (pk) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('role', 'unit')), value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS doc_acl_pk ON doc_acl (doc_pk, kind);
CREATE TABLE IF NOT EXISTS chunks (
    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_pk INTEGER NOT NULL REFERENCES documents (pk) ON DELETE CASCADE,
    chunk_id TEXT NOT NULL, ordinal INTEGER NOT NULL, section TEXT NOT NULL, page INTEGER NOT NULL,
    text TEXT NOT NULL, suspicious INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks (doc_pk);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    title, section, text, tokenize = 'porter unicode61 remove_diacritics 2'
);
"""


@dataclass(frozen=True, slots=True)
class IngestResult:
    doc_id: str
    version: int
    status: str  # added | updated | unchanged
    chunks: int


@dataclass(frozen=True, slots=True)
class Hit:
    rowid: int
    score: float  # higher is better (negated FTS5 bm25)
    doc_id: str
    version: int
    collection: str
    title: str
    section: str
    page: int
    text: str
    content_hash: str
    effective_from: str
    status: str
    suspicious: bool
    chunk_id: str


@dataclass(frozen=True, slots=True)
class Access:
    """What the principal may read: from the policy decision (never from the question)."""

    collections: frozenset[str]
    roles: frozenset[str]
    units: frozenset[str] | None  # None = unscoped


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class DocumentStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.con = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA foreign_keys=ON")
        with self._lock:
            self.con.executescript(_DDL)
            self.con.execute(
                "INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
            )

    def close(self) -> None:
        with self._lock:
            self.con.close()

    # -- ingestion --------------------------------------------------------------------

    def ingest(
        self,
        tenant_id: str,
        doc: Extracted,
        *,
        doc_id: str,
        collection: str,
        title: str,
        source: str,
        effective_from: date | str | None = None,
        acl_roles: Iterable[str] = (),
        acl_units: Iterable[str] = (),
        actor: str = "system",
        today: date | None = None,
    ) -> IngestResult:
        eff = str(effective_from or "1970-01-01")[:10]
        date.fromisoformat(eff)  # validates
        if not doc.text.strip():
            raise DocumentError(f"document {doc_id!r} has no extractable text")
        h = doc.content_hash
        with self._lock:
            row = self.con.execute(
                "SELECT pk, version FROM documents WHERE tenant_id=? AND doc_id=? "
                "AND content_hash=? AND effective_from=?",
                (tenant_id, doc_id, h, eff),
            ).fetchone()
            if row is not None:
                return IngestResult(doc_id, int(row[1]), "unchanged", 0)
            last = self.con.execute(
                "SELECT MAX(version) FROM documents WHERE tenant_id=? AND doc_id=?",
                (tenant_id, doc_id),
            ).fetchone()[0]
            version = int(last or 0) + 1
            chunks = chunk_pages(doc.pages, title)
            self.con.execute("BEGIN")
            try:
                cur = self.con.execute(
                    "INSERT INTO documents (tenant_id, doc_id, version, collection, title, source,"
                    " fmt, content_hash, effective_from, status, ingested_at, ingested_by)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'superseded', ?, ?)",
                    (
                        tenant_id,
                        doc_id,
                        version,
                        collection,
                        title,
                        source,
                        doc.fmt,
                        h,
                        eff,
                        _now(),
                        actor,
                    ),
                )
                pk = cur.lastrowid
                for r in sorted(set(acl_roles)):
                    self.con.execute("INSERT INTO doc_acl VALUES (?, 'role', ?)", (pk, r))
                for u in sorted(set(acl_units)):
                    self.con.execute("INSERT INTO doc_acl VALUES (?, 'unit', ?)", (pk, u))
                for c in chunks:
                    suspicious = int(screen(c.text).injection)
                    cur = self.con.execute(
                        "INSERT INTO chunks (doc_pk, chunk_id, ordinal, section, page, text,"
                        " suspicious) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (pk, c.chunk_id(h), c.ordinal, c.section, c.page, c.text, suspicious),
                    )
                    self.con.execute(
                        "INSERT INTO chunks_fts (rowid, title, section, text) VALUES (?, ?, ?, ?)",
                        (cur.lastrowid, title, c.section, c.text),
                    )
                self._restatus(tenant_id, doc_id, today or date.today())
                self.con.execute("COMMIT")
            except Exception:
                self.con.execute("ROLLBACK")
                raise
        return IngestResult(doc_id, version, "added" if version == 1 else "updated", len(chunks))

    def _restatus(self, tenant_id: str, doc_id: str, today: date) -> None:
        rows = self.con.execute(
            "SELECT pk, effective_from, version FROM documents WHERE tenant_id=? AND doc_id=?",
            (tenant_id, doc_id),
        ).fetchall()
        live = [r for r in rows if date.fromisoformat(r[1]) <= today] or rows
        current = max(live, key=lambda r: (r[1], r[2]))[0]
        self.con.execute(
            "UPDATE documents SET status = CASE WHEN pk=? THEN 'current' ELSE 'superseded' END "
            "WHERE tenant_id=? AND doc_id=?",
            (current, tenant_id, doc_id),
        )

    def remove(self, tenant_id: str, doc_id: str) -> int:
        with self._lock:
            pks = [
                r[0]
                for r in self.con.execute(
                    "SELECT pk FROM documents WHERE tenant_id=? AND doc_id=?", (tenant_id, doc_id)
                )
            ]
            self.con.execute("BEGIN")
            for pk in pks:
                self.con.execute(
                    "DELETE FROM chunks_fts WHERE rowid IN "
                    "(SELECT rowid FROM chunks WHERE doc_pk=?)",
                    (pk,),
                )
                self.con.execute("DELETE FROM chunks WHERE doc_pk=?", (pk,))
                self.con.execute("DELETE FROM doc_acl WHERE doc_pk=?", (pk,))
                self.con.execute("DELETE FROM documents WHERE pk=?", (pk,))
            self.con.execute("COMMIT")
        return len(pks)

    def documents(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.con.execute(
                "SELECT doc_id, version, collection, title, status, effective_from, content_hash,"
                " (SELECT COUNT(*) FROM chunks c WHERE c.doc_pk = d.pk) FROM documents d"
                " WHERE tenant_id=? ORDER BY doc_id, version",
                (tenant_id,),
            ).fetchall()
        keys = (
            "doc_id",
            "version",
            "collection",
            "title",
            "status",
            "effective_from",
            "content_hash",
            "chunks",
        )
        return [dict(zip(keys, r, strict=True)) for r in rows]

    # -- retrieval ----------------------------------------------------------------------

    def search(
        self,
        tenant_id: str,
        match: str,
        access: Access,
        *,
        weights: Sequence[float] = (1.0, 1.0, 1.0),
        include_superseded: bool = False,
        limit: int = 20,
        doc_ids: Sequence[str] | None = None,
    ) -> list[Hit]:
        """Rank chunks for an FTS5 MATCH expression, filtered by ``access`` in the same query."""
        if not access.collections or not match:
            return []
        where = ["chunks_fts MATCH ?", "d.tenant_id = ?"]
        params: list[Any] = [match, tenant_id]
        if "*" not in access.collections:
            where.append(f"d.collection IN ({','.join('?' * len(access.collections))})")
            params += sorted(access.collections)
        if not include_superseded:
            where.append("d.status = 'current'")
        if doc_ids:
            where.append(f"d.doc_id IN ({','.join('?' * len(doc_ids))})")
            params += list(doc_ids)
        roles = sorted(access.roles)
        where.append(
            "(NOT EXISTS (SELECT 1 FROM doc_acl a WHERE a.doc_pk = d.pk AND a.kind = 'role') OR "  # noqa: S608
            "EXISTS (SELECT 1 FROM doc_acl a WHERE a.doc_pk = d.pk AND a.kind = 'role' AND a.value "
            f"IN ({','.join('?' * len(roles)) or 'NULL'})))"
        )
        params += roles
        if access.units is not None:
            units = sorted(access.units)
            where.append(
                "(NOT EXISTS (SELECT 1 FROM doc_acl a WHERE a.doc_pk = d.pk AND a.kind = 'unit') "  # noqa: S608
                "OR EXISTS (SELECT 1 FROM doc_acl a WHERE a.doc_pk = d.pk AND a.kind = 'unit' AND "
                f"a.value IN ({','.join('?' * len(units)) or 'NULL'})))"
            )
            params += units
        w = ", ".join(f"{float(x):.3f}" for x in weights)
        sql = (
            f"SELECT c.rowid, -bm25(chunks_fts, {w}) AS score, d.doc_id, d.version, d.collection, "  # noqa: S608
            "d.title, c.section, c.page, c.text, d.content_hash, d.effective_from, d.status, "
            "c.suspicious, c.chunk_id FROM chunks_fts JOIN chunks c ON c.rowid = chunks_fts.rowid "
            "JOIN documents d ON d.pk = c.doc_pk WHERE " + " AND ".join(where) + " "
            "ORDER BY score DESC, c.rowid LIMIT ?"
        )
        params.append(int(limit))
        with self._lock:
            try:
                rows = self.con.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                return []  # malformed MATCH from unusual input: no evidence, never an error
        return [
            Hit(
                int(r[0]),
                float(r[1]),
                r[2],
                int(r[3]),
                r[4],
                r[5],
                r[6],
                int(r[7]),
                r[8],
                r[9],
                r[10],
                r[11],
                bool(r[12]),
                r[13],
            )
            for r in rows
        ]

    def chunks_of(self, tenant_id: str, doc_id: str, *, current_only: bool = True) -> list[Hit]:
        with self._lock:
            rows = self.con.execute(
                "SELECT c.rowid, 0.0, d.doc_id, d.version, d.collection, d.title, c.section, c.page,"  # noqa: S608, E501
                " c.text, d.content_hash, d.effective_from, d.status, c.suspicious, c.chunk_id"
                " FROM chunks c JOIN documents d ON d.pk = c.doc_pk WHERE d.tenant_id=? AND"
                " d.doc_id=?"
                + (" AND d.status='current'" if current_only else "")
                + " ORDER BY d.version, c.ordinal",
                (tenant_id, doc_id),
            ).fetchall()
        return [
            Hit(
                int(r[0]),
                0.0,
                r[2],
                int(r[3]),
                r[4],
                r[5],
                r[6],
                int(r[7]),
                r[8],
                r[9],
                r[10],
                r[11],
                bool(r[12]),
                r[13],
            )
            for r in rows
        ]

    def stats(self, tenant_id: str) -> dict[str, Any]:
        with self._lock:
            n_docs, n_cur = self.con.execute(
                "SELECT COUNT(*), SUM(status='current') FROM documents WHERE tenant_id=?",
                (tenant_id,),
            ).fetchone()
            n_chunks = self.con.execute(
                "SELECT COUNT(*) FROM chunks c JOIN documents d ON d.pk=c.doc_pk "
                "WHERE d.tenant_id=?",
                (tenant_id,),
            ).fetchone()[0]
        return {"versions": n_docs, "current": int(n_cur or 0), "chunks": n_chunks}
