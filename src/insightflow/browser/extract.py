"""Signed, expiring, pre-filtered extracts for the browser-only profile (T5, IF-SYS-116, SEC2-12).

``build`` runs on the server, under one principal's identity:

1. **Questions.** Each question of the extract (by default the principal's suggestions) is
   planned and compiled exactly as execution compiles it (``compile_scoped``): authorized
   for the principal, with their row-scope predicates, in the DuckDB dialect. Parameters are
   bound as typed SQL literals, so the browser runs the compiler's SQL as is. Questions whose
   plan is not a single governed metric query are left out and listed.
2. **Data.** Each table those queries read is exported as typed CSV *already filtered* to the
   principal's row scope, so row-level security is applied before the data leaves the
   server (VIII.4). Filtering follows the model's many-to-one joins:
   * a table with a join path to the scoping key is filtered through that path;
   * a lookup table with no path keeps only the rows referenced by an already-filtered
     table;
   * a table that cannot be scoped is refused for a scoped principal (fail closed).

   Only the columns the queries read are exported, so personal data the principal cannot
   use (for example customer names) is never shipped.
3. **Limits.** The total size is capped (default 200 MB, VIII.4); above the cap the build
   refuses with ``IF-EXTRACT-TOO-LARGE``.
4. **Signature.** A manifest (principal, policy fingerprint, expiry, file hashes, queries) is
   signed with Ed25519. The browser verifies it with the public key only: no secret, no
   connector credential and no key that could sign is ever in the browser (V04).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from collections import deque
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext
from insightflow.errors import InsightFlowError

FORMAT = "insightflow-extract/1"
CSV_OPTIONS = "header=true, auto_detect=false, nullstr='\\N', allow_quoted_nulls=false"
DEFAULT_MAX_BYTES = 200 * 1024 * 1024


class ExtractError(InsightFlowError):
    code = "IF-EXTRACT-INVALID"


def view_sql(file: dict[str, Any], path: str) -> str:
    """The statement that loads one extract file as a typed view (same in the browser)."""
    cols = ", ".join(
        f"{exp.Literal.string(c['name']).sql()}: {exp.Literal.string(c['type']).sql()}"
        for c in file["columns"]
    )
    return f"CREATE VIEW {_q(file['table'])} AS SELECT * FROM read_csv({exp.Literal.string(path).sql()}, {CSV_OPTIONS}, columns={{{cols}}})"


# -- keys -------------------------------------------------------------------------------------


def generate_keypair(directory: Path) -> tuple[Path, Path]:
    """Write ``extract-signing.pem`` (private, mode 0600: keep it on the server) and
    ``extract-public.jwk.json`` (public: ship it with the browser app)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    directory.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    priv = directory / "extract-signing.pem"
    fd = os.open(priv, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    jwk = {"kty": "OKP", "crv": "Ed25519", "x": base64.urlsafe_b64encode(raw).rstrip(b"=").decode()}
    pub = directory / "extract-public.jwk.json"
    pub.write_text(json.dumps(jwk, indent=1) + "\n", encoding="utf-8")
    return priv, pub


def _signer(private_key_pem: bytes) -> Any:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ExtractError("the signing key must be an Ed25519 private key")
    return key


def verify(manifest_bytes: bytes, signature_b64: str, public_jwk: dict[str, str]) -> dict[str, Any]:
    """Server-side verification (tests and tooling); the browser does the same with WebCrypto."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    raw = base64.urlsafe_b64decode(public_jwk["x"] + "=" * (-len(public_jwk["x"]) % 4))
    try:
        Ed25519PublicKey.from_public_bytes(raw).verify(
            base64.b64decode(signature_b64), manifest_bytes
        )
    except InvalidSignature:
        raise ExtractError("extract signature is invalid", code="IF-EXTRACT-SIGNATURE") from None
    doc = json.loads(manifest_bytes)
    if datetime.fromisoformat(doc["expires_at"]) <= datetime.now(UTC):
        raise ExtractError("extract has expired", code="IF-EXTRACT-EXPIRED")
    return doc  # type: ignore[no-any-return]


# -- SQL helpers ------------------------------------------------------------------------------


def _literal(v: Any) -> exp.Expression:
    if v is None:
        return exp.Null()
    if isinstance(v, bool):
        return exp.Boolean(this=v)
    if isinstance(v, int | float | Decimal):
        return exp.Literal.number(str(v))
    if isinstance(v, datetime):
        return exp.cast(exp.Literal.string(v.isoformat(sep=" ")), "TIMESTAMP")
    if isinstance(v, date):
        return exp.cast(exp.Literal.string(v.isoformat()), "DATE")
    return exp.Literal.string(str(v))


def bind(sql: str, params: dict[str, Any]) -> str:
    """Replace ``$name`` placeholders with typed literals (DuckDB dialect)."""
    tree = sqlglot.parse_one(sql, read="duckdb")

    def sub(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Placeholder) and node.name in params:
            return _literal(params[node.name])
        if isinstance(node, exp.Parameter):
            name = node.name
            if name in params:
                return _literal(params[name])
        return node

    bound = tree.transform(sub).sql(dialect="duckdb")
    if re.search(r"\$[A-Za-z_][A-Za-z0-9_]*", bound):
        raise ExtractError("unbound parameter left in compiled SQL")
    return bound


def _columns_by_table(sqls: list[str]) -> dict[str, set[str]]:
    cols: dict[str, set[str]] = {}
    for sql in sqls:
        tree = sqlglot.parse_one(sql, read="duckdb")
        aliases = {t.alias_or_name: t.name for t in tree.find_all(exp.Table)}
        for c in tree.find_all(exp.Column):
            if c.table:
                cols.setdefault(aliases.get(c.table, c.table), set()).add(c.name)
    return cols


# -- row scope through the join graph --------------------------------------------------------


@dataclass(frozen=True)
class _Edge:
    left: str  # entity id
    left_col: str
    right: str
    right_col: str


def _graph(model: Any) -> tuple[dict[str, str], list[_Edge]]:
    tables = {e.id: e.table for e in model.entities}
    edges = []
    for j in model.joins:
        if j.cardinality != "many_to_one" or getattr(j, "status", "approved") == "rejected":
            continue
        le, lc = j.left.split(".", 1)
        re_, rc = j.right.split(".", 1)
        edges.append(_Edge(le, lc, re_, rc))
    return tables, edges


def _path(start: str, goal: str, edges: list[_Edge]) -> list[_Edge] | None:
    if start == goal:
        return []
    seen = {start}
    q: deque[tuple[str, list[_Edge]]] = deque([(start, [])])
    while q:
        node, path = q.popleft()
        for e in edges:
            if e.left == node and e.right not in seen:
                if e.right == goal:
                    return [*path, e]
                seen.add(e.right)
                q.append((e.right, [*path, e]))
    return None


def _path_literal(p: Path) -> str:
    """A file path as a SQL string literal (quotes doubled)."""
    return "'" + str(p).replace("'", "''") + "'"


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def scoped_select(
    entity: str,
    tables: dict[str, str],
    edges: list[_Edge],
    filters: list[tuple[str, str, tuple[Any, ...]]],
    *,
    columns: list[str] | None = None,
    _depth: int = 0,
) -> str | None:
    """SQL selecting ``entity``'s rows inside the principal's scope, or None if impossible.
    ``filters`` are (entity, key column, allowed values) for every row-scope binding."""
    t = tables[entity]
    proj = ", ".join(f"{_q(entity)}.{_q(c)}" for c in columns) if columns else f"{_q(entity)}.*"
    joins, wheres = [], []
    for f_entity, f_col, values in filters:
        path = _path(entity, f_entity, edges)
        if path is None:
            break
        alias_of = {entity: entity}
        for e in path:
            if e.right not in alias_of:
                alias_of[e.right] = e.right
                joins.append(
                    f"JOIN {_q('src')}.{_q(tables[e.right])} AS {_q(e.right)} ON {_q(alias_of[e.left])}.{_q(e.left_col)} = {_q(e.right)}.{_q(e.right_col)}"
                )
        vals = (
            ", ".join(
                exp.Literal.number(v).sql()
                if isinstance(v, int)
                else exp.Literal.string(str(v)).sql()
                for v in values
            )
            or "NULL"
        )
        wheres.append(f"{_q(f_entity)}.{_q(f_col)} IN ({vals})")
    else:
        where = f" WHERE {' AND '.join(wheres)}" if wheres else ""
        return f"SELECT DISTINCT {proj} FROM {_q('src')}.{_q(t)} AS {_q(entity)} {' '.join(joins)}{where}"
    # No path to a scoping key: a lookup table keeps only rows an already-scoped table points at.
    if _depth > 4:
        return None
    parts = []
    for e in edges:
        if e.right == entity and e.left != entity:
            inner = scoped_select(
                e.left, tables, edges, filters, columns=[e.left_col], _depth=_depth + 1
            )
            if inner is not None:
                parts.append(
                    f"{_q(entity)}.{_q(e.right_col)} IN (SELECT {_q(e.left_col)} FROM ({inner}))"
                )
    if not parts:
        return None
    return f"SELECT {proj} FROM {_q('src')}.{_q(t)} AS {_q(entity)} WHERE {' OR '.join(parts)}"


# -- build ------------------------------------------------------------------------------------


@dataclass
class BuildResult:
    directory: Path
    manifest: dict[str, Any]
    skipped: list[dict[str, str]]
    total_bytes: int


def build(
    engine: InsightFlow,
    ctx: UserContext,
    *,
    source_id: str,
    out_dir: Path,
    private_key_pem: bytes,
    questions: list[str] | None = None,
    ttl: timedelta = timedelta(hours=8),
    max_bytes: int = DEFAULT_MAX_BYTES,
    now: datetime | None = None,
    expires_at: datetime | None = None,
) -> BuildResult:
    """``now`` is the instant questions are resolved at ("last month"); the extract expires
    ``ttl`` after it unless ``expires_at`` is given (replays of historical data)."""
    import duckdb

    from insightflow.ir.nodes import MetricQuery

    cfg = next((c for c in engine.config.config.connectors if c.id == source_id), None)
    if cfg is None or cfg.kind != "duckdb":
        raise ExtractError(
            "browser extracts are built from a DuckDB source (the WASM engine's dialect)"
        )
    signer = _signer(private_key_pem)
    when = now or datetime.now(UTC)
    model = engine.semantic_model(ctx)
    asks = (
        questions
        if questions is not None
        else [s["text"] for s in engine.suggestions(ctx, limit=20, now=when)]
    )
    queries: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for q in dict.fromkeys(asks):
        route, doc = engine.plan_document(q, ctx, now=when)
        if (
            doc is None
            or route not in ("semantic", "verified_query")
            or not isinstance(doc.nodes[doc.root], MetricQuery)
            or len(doc.nodes) != 1
        ):
            skipped.append(
                {"question": q, "reason": f"route {route}: not a single governed metric query"}
            )
            continue
        try:
            cq = engine.compile_scoped(ctx, doc, source_id=source_id, now=when)[doc.root]
        except InsightFlowError as exc:
            skipped.append({"question": q, "reason": exc.code})
            continue
        node = doc.nodes[doc.root]
        labels = {}
        for mid in node.metrics:  # type: ignore[union-attr]
            m = model.model.metric(mid)
            if m is not None:
                labels[mid] = {"label": m.label, "unit": m.unit, "currency": m.currency}
        queries.append(
            {
                "question": q,
                "normalized": " ".join(q.lower().split()),
                "sql": bind(cq.sql, dict(cq.params)),
                "tables": sorted(cq.tables),
                "columns": [{"name": c.name, "role": c.role} for c in cq.output],
                "metrics": labels,
                "window": list(cq.window) if cq.window else None,
                "certified": cq.certified,
            }
        )
    if not queries:
        raise ExtractError("none of the questions compiles to a governed metric query")
    decision = engine.policy_decision(ctx, now=when)
    tables, edges = _graph(model.model)
    entity_of = {t: e for e, t in tables.items()}
    filters: list[tuple[str, str, tuple[Any, ...]]] = []
    if not decision.unscoped:
        for rf in decision.row_filters:
            dim = model.model.dimension(rf.dimension)
            key = dim.key if dim is not None and dim.key else (dim.column if dim else None)
            if key is None:
                raise ExtractError(f"cannot scope dimension {rf.dimension!r}")
            ent, col = key.split(".", 1)
            filters.append((ent, col, tuple(rf.values)))
    needed = _columns_by_table([qq["sql"] for qq in queries])
    out_dir.mkdir(parents=True, exist_ok=True)
    files = []
    total = 0
    src_path = engine.config.resolve_path(cfg.dsn)
    con = duckdb.connect(":memory:")
    try:
        con.execute(f"ATTACH {_path_literal(src_path)} AS src (READ_ONLY)")
        exported = sorted({t for qq in queries for t in qq["tables"]})
        for table in exported:
            entity = entity_of.get(table)
            if entity is None:
                raise ExtractError(f"table {table!r} has no entity in the model")
            cols = sorted(needed.get(entity, set()) | needed.get(table, set()))
            # Join keys travel only towards tables that are exported too: a foreign key to a
            # table the browser never gets (customers, staff) is not shipped.
            for e in edges:
                if e.left == entity and tables.get(e.right) in exported:
                    cols.append(e.left_col)
                if e.right == entity and tables.get(e.left) in exported:
                    cols.append(e.right_col)
            for f_ent, f_col, _v in filters:
                if f_ent == entity:
                    cols.append(f_col)
            have = {r[0] for r in con.execute(f"DESCRIBE src.{_q(table)}").fetchall()}
            cols = sorted({c for c in cols if c in have})
            sql = (
                scoped_select(entity, tables, edges, filters, columns=cols)
                if filters
                else (
                    f"SELECT {', '.join(f'{_q(entity)}.{_q(c)}' for c in cols)} FROM {_q('src')}.{_q(table)} AS {_q(entity)}"
                )
            )
            if sql is None:
                raise ExtractError(
                    f"table {table!r} cannot be filtered to the principal's scope",
                    code="IF-EXTRACT-UNSCOPED",
                )
            target = out_dir / f"{table}.csv"
            # Typed CSV (ADR-051): DuckDB-WASM reads CSV in its core, while Parquet support
            # is downloaded from a remote extension repository at run time. Every value is
            # quoted and NULL is the unquoted marker \N, so empty strings survive exactly.
            schema = [
                {"name": r[0], "type": r[1]} for r in con.execute(f"DESCRIBE {sql}").fetchall()
            ]
            con.execute(
                f"COPY ({sql}) TO {_path_literal(target)} (FORMAT csv, HEADER true, FORCE_QUOTE *, NULLSTR '\\N')"
            )
            data = target.read_bytes()
            total += len(data)
            if total > max_bytes:
                for f in out_dir.glob("*.csv"):
                    f.unlink()
                raise ExtractError(
                    f"extract exceeds the {max_bytes} byte cap", code="IF-EXTRACT-TOO-LARGE"
                )
            rows = con.execute(f"SELECT count(*) FROM ({sql})").fetchone()
            files.append(
                {
                    "name": target.name,
                    "table": table,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "bytes": len(data),
                    "rows": int(rows[0]) if rows else 0,
                    "columns": schema,
                }
            )
    finally:
        con.close()
    manifest = {
        "format": FORMAT,
        "tenant_id": ctx.tenant_id,
        "user_id": ctx.user_id,
        "policy_fingerprint": decision.fingerprint,
        "created_at": when.astimezone(UTC).isoformat(timespec="seconds"),
        "expires_at": (expires_at or (when + ttl)).astimezone(UTC).isoformat(timespec="seconds"),
        "dialect": "duckdb",
        "max_bytes": max_bytes,
        "total_bytes": total,
        "files": files,
        "queries": queries,
        "skipped": skipped,
    }
    body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    (out_dir / "manifest.json").write_bytes(body)
    (out_dir / "manifest.sig").write_text(
        base64.b64encode(signer.sign(body)).decode() + "\n", encoding="ascii"
    )
    return BuildResult(out_dir, manifest, skipped, total)
