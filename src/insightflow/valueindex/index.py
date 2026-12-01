"""Value index: ground filter literals to real dimension values (IX.9, IF-SYS-102, VI-01..06).

Storage is the metadata store (FTS5 trigram table + metadata rows), tenant-scoped. Values are
loaded by the API layer through a gateway-approved ``SELECT DISTINCT`` bounded by
``max_values_per_column`` (VI-03); this module never touches customer databases itself.

Lookup order (VI-04): exact -> normalized (case/space/punctuation-insensitive) -> alias ->
whole-word partial -> trigram similarity >= threshold -> clarify with the top 5. Candidates
for a dimension bound to the org hierarchy are filtered by the principal's allowed keys before
they are returned (VI-05), so clarification options never reveal out-of-scope members.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from insightflow.catalog.store import MetadataStore
from insightflow.errors import InsightFlowError
from insightflow.normalize.normalizer import edit_distance

Method = Literal["exact", "normalized", "alias", "partial", "fuzzy"]
_EDGE_STOP = frozenset(
    {
        "ki",
        "ka",
        "ke",
        "ko",
        "of",
        "in",
        "for",
        "the",
        "a",
        "an",
        "at",
        "on",
        "by",
        "se",
        "mein",
        "me",
        "and",
        "or",
        "vs",
        "to",
        "from",
        "with",
        "is",
        "was",
        "kitni",
        "kitna",
        "kitne",
        "how",
        "much",
        "many",
        "what",
    }
)


class ValueIndexError(InsightFlowError):
    code = "IF-VALUEINDEX-FAILED"


def _edge(token: str) -> bool:
    """A value span never starts or ends with a function word or bare punctuation
    ("rate , tier a": the comma is not part of the value "Tier A")."""
    return token in _EDGE_STOP or not any(ch.isalnum() for ch in token)


def normalize_value(text: str) -> str:
    t = unicodedata.normalize("NFKC", str(text)).casefold()
    t = re.sub(r"[^\w]+", " ", t, flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip()


def trigrams(text: str) -> set[str]:
    padded = f"  {text} "
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def similarity(a: str, b: str) -> float:
    ta, tb = trigrams(a), trigrams(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def match_score(a: str, b: str) -> float:
    """Best of trigram overlap and edit-distance similarity (one typo in a long name is close)."""
    longest = max(len(a), len(b), 1)
    edit_sim = 1 - edit_distance(a, b, limit=longest) / longest
    return max(similarity(a, b), edit_sim)


@dataclass(frozen=True, slots=True)
class ValueMatch:
    dimension: str
    value: str  # original (raw) value as stored in the source
    key: Any
    method: Method
    score: float


@dataclass(frozen=True, slots=True)
class Lookup:
    status: Literal["matched", "ambiguous", "none"]
    matches: tuple[ValueMatch, ...]

    @property
    def best(self) -> ValueMatch | None:
        return self.matches[0] if self.status == "matched" else None


@dataclass(frozen=True, slots=True)
class SpanMatch:
    start_token: int
    end_token: int
    text: str
    lookup: Lookup


class ValueIndex:
    def __init__(
        self,
        store: MetadataStore,
        *,
        fuzzy_threshold: float = 0.8,
        on_alias_change: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.store = store
        self.threshold = fuzzy_threshold
        self.on_alias_change = on_alias_change
        self._members: dict[str, set[str]] = {}

    def known_members(self, tenant_id: str, dimensions: Iterable[str] | None = None) -> set[str]:
        """Indexed member names (optionally of some dimensions) for entity claims."""
        cached = self._members.get(tenant_id)
        if cached is None:
            rows = self.store.query(
                "SELECT dimension, original FROM value_index_meta WHERE tenant_id = ?", (tenant_id,)
            )
            cached = {f"{r[0]}\x1f{r[1]}" for r in rows}
            self._members[tenant_id] = cached
        wanted = None if dimensions is None else set(dimensions)
        return {
            k.split("\x1f", 1)[1]
            for k in cached
            if wanted is None or k.split("\x1f", 1)[0] in wanted
        }

    # -- building -------------------------------------------------------------------------

    def _invalidate(self, tenant_id: str) -> None:
        self._members.pop(tenant_id, None)

    def replace_dimension(
        self,
        tenant_id: str,
        dimension: str,
        values: Sequence[tuple[Any, Any, int]],
        *,
        truncated: bool,
    ) -> int:
        """Replace the indexed values of one dimension: ``(original, key, frequency)`` rows."""
        self._members.pop(tenant_id, None)
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with self.store.transaction() as con:
            con.execute(
                "DELETE FROM value_index WHERE tenant_id = ? AND dimension = ?",
                (tenant_id, dimension),
            )
            con.execute(
                "DELETE FROM value_index_meta WHERE tenant_id = ? AND dimension = ?",
                (tenant_id, dimension),
            )
            n = 0
            for vid, (original, key, freq) in enumerate(values, start=1):
                if original is None or str(original).strip() == "":
                    continue
                norm = normalize_value(str(original))
                con.execute(
                    "INSERT INTO value_index_meta VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        tenant_id,
                        dimension,
                        vid,
                        str(original),
                        norm,
                        json.dumps(key, default=str),
                        int(freq),
                        now,
                    ),
                )
                con.execute(
                    "INSERT INTO value_index (normalized, tenant_id, dimension, value_id) "
                    "VALUES (?, ?, ?, ?)",
                    (norm, tenant_id, dimension, vid),
                )
                n += 1
            con.execute(
                "INSERT INTO value_index_runs VALUES (?, ?, ?, ?, ?) ON CONFLICT "
                "(tenant_id, dimension) DO UPDATE SET values_n=excluded.values_n, "
                "truncated=excluded.truncated, built_at=excluded.built_at",
                (tenant_id, dimension, n, int(truncated), now),
            )
        return n

    def set_alias(
        self,
        tenant_id: str,
        dimension: str,
        alias: str,
        value: str,
        actor: str,
        *,
        keep_owner: bool = False,
    ) -> int:
        """VI-06 / IF-SYS-102-V05: owner-editable, versioned, audited aliases.

        ``keep_owner``: a model-declared default (``actor`` ``model:...``) does not replace an
        alias a person set for the same word; returns 0 when it is kept."""
        norm = normalize_value(alias)
        if not norm:
            raise ValueIndexError("alias is empty")
        known = self.store.query(
            "SELECT 1 FROM value_index_meta WHERE tenant_id=? AND dimension=? AND original=?",
            (tenant_id, dimension, value),
        )
        if not known:
            raise ValueIndexError(f"{value!r} is not an indexed value of {dimension!r}")
        prev = self.store.query(
            "SELECT version, value, created_by FROM value_aliases WHERE tenant_id=? AND "
            "dimension=? AND alias=?",
            (tenant_id, dimension, norm),
        )
        if keep_owner and prev:
            if not str(prev[0][2]).startswith("model:"):
                return 0  # a person's alias for this word stays
            if prev[0][1] == value:
                return int(prev[0][0])  # unchanged model default: no new version, no event
        version = (int(prev[0][0]) + 1) if prev else 1
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with self.store.transaction() as con:
            con.execute(
                "INSERT INTO value_aliases VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT "
                "(tenant_id, dimension, alias) DO UPDATE SET value=excluded.value, "
                "version=excluded.version, created_by=excluded.created_by, "
                "created_at=excluded.created_at",
                (tenant_id, dimension, norm, value, version, actor, now),
            )
        if self.on_alias_change is not None:
            self.on_alias_change(
                {
                    "tenant_id": tenant_id,
                    "dimension": dimension,
                    "alias": norm,
                    "value": value,
                    "previous": prev[0][1] if prev else None,
                    "version": version,
                    "actor": actor,
                }
            )
        return version

    def dimensions(self, tenant_id: str) -> dict[str, tuple[int, bool]]:
        rows = self.store.query(
            "SELECT dimension, values_n, truncated FROM value_index_runs WHERE tenant_id = ?",
            (tenant_id,),
        )
        return {r[0]: (int(r[1]), bool(r[2])) for r in rows}

    # -- lookup -------------------------------------------------------------------------

    def _rows(
        self, tenant_id: str, dims: Sequence[str], where: str, params: Sequence[Any]
    ) -> list[tuple[Any, ...]]:
        marks = ",".join("?" * len(dims))
        return self.store.query(
            f"SELECT dimension, original, key_json, normalized, frequency FROM value_index_meta "  # noqa: S608
            f"WHERE tenant_id = ? AND dimension IN ({marks}) AND {where}",
            (tenant_id, *dims, *params),
        )

    def lookup(
        self,
        tenant_id: str,
        text: str,
        dimensions: Iterable[str],
        *,
        allowed_keys: Mapping[str, frozenset[Any]] | None = None,
        limit: int = 5,
        fuzzy: bool = True,
    ) -> Lookup:
        dims = sorted(set(dimensions))
        if not dims or not str(text).strip():
            return Lookup("none", ())
        norm = normalize_value(text)

        def visible(dim: str, key_json: str | None) -> bool:
            if allowed_keys is None or dim not in allowed_keys:
                return True
            key = json.loads(key_json) if key_json else None
            return key in allowed_keys[dim] or str(key) in {str(k) for k in allowed_keys[dim]}

        def result(
            rows: list[tuple[Any, ...]], method: Method, score: Callable[[str], float]
        ) -> Lookup | None:
            seen: dict[tuple[str, str], ValueMatch] = {}
            for dim, original, key_json, normalized, _freq in rows:
                if visible(dim, key_json):
                    m = ValueMatch(
                        dim,
                        original,
                        json.loads(key_json) if key_json else None,
                        method,
                        round(score(normalized), 4),
                    )
                    seen.setdefault((dim, original), m)
            if not seen:
                return None
            ms = sorted(seen.values(), key=lambda m: (-m.score, m.dimension, m.value))
            return Lookup("matched" if len(ms) == 1 else "ambiguous", tuple(ms[:limit]))

        for method, where, params in (
            ("exact", "original = ?", (str(text),)),
            ("normalized", "normalized = ?", (norm,)),
        ):
            hit = result(self._rows(tenant_id, dims, where, params), method, lambda _n: 1.0)  # type: ignore[arg-type]
            if hit:
                return hit
        aliases = self.store.query(
            "SELECT a.dimension, m.original, m.key_json, m.normalized, m.frequency "  # noqa: S608
            "FROM value_aliases a JOIN value_index_meta m ON m.tenant_id = a.tenant_id "
            "AND m.dimension = a.dimension AND m.original = a.value "
            "WHERE a.tenant_id = ? AND a.alias = ? AND a.dimension IN "
            f"({','.join('?' * len(dims))})",
            (tenant_id, norm, *dims),
        )
        hit = result(aliases, "alias", lambda _n: 1.0)
        if hit:
            return hit
        if len(norm) >= 3:
            words = re.escape(norm)
            partial = [
                r
                for r in self._candidates(tenant_id, dims, norm)
                if re.search(rf"(?<!\w){words}(?!\w)", r[3])
            ]
            hit = result(partial, "partial", lambda n: len(norm) / max(len(n), 1))
            if hit:
                # A partial match is never silently picked when it is only part of a value.
                return Lookup("ambiguous", hit.matches) if hit.matches[0].score < 1 else hit
            if fuzzy:
                scored = [
                    r
                    for r in self._candidates(tenant_id, dims, norm)
                    if match_score(norm, r[3]) >= self.threshold
                ]
                hit = result(scored, "fuzzy", lambda n: match_score(norm, n))
                if hit:
                    return hit
        return Lookup("none", ())

    def _candidates(self, tenant_id: str, dims: Sequence[str], norm: str) -> list[tuple[Any, ...]]:
        grams = sorted({g for g in trigrams(norm) if g.strip() and len(g.strip()) == 3})
        if not grams:
            return []
        query = " OR ".join('"' + g.replace('"', '""') + '"' for g in grams[:64])
        marks = ",".join("?" * len(dims))
        return self.store.query(
            "SELECT m.dimension, m.original, m.key_json, m.normalized, m.frequency "  # noqa: S608
            "FROM value_index v JOIN value_index_meta m ON m.tenant_id = v.tenant_id "
            "AND m.dimension = v.dimension AND m.value_id = v.value_id "
            f"WHERE value_index MATCH ? AND v.tenant_id = ? AND m.dimension IN ({marks}) LIMIT 500",
            (query, tenant_id, *dims),
        )

    def suggest(
        self,
        tenant_id: str,
        text: str,
        dimensions: Iterable[str],
        *,
        allowed_keys: Mapping[str, frozenset[Any]] | None = None,
        threshold: float = 0.5,
        limit: int = 5,
    ) -> tuple[ValueMatch, ...]:
        """Looser candidates for an unrecognized word, used only to offer clarification."""
        dims = sorted(set(dimensions))
        norm = normalize_value(text)
        if not dims or len(norm) < 3:
            return ()
        out: dict[tuple[str, str], ValueMatch] = {}
        for dim, original, key_json, normalized, _f in self._candidates(tenant_id, dims, norm):
            key = json.loads(key_json) if key_json else None
            if (
                allowed_keys is not None
                and dim in allowed_keys
                and str(key) not in {str(k) for k in allowed_keys[dim]}
            ):
                continue
            score = max(
                match_score(norm, normalized),
                max((match_score(norm, w) for w in normalized.split()), default=0.0),
            )
            if score >= threshold:
                out.setdefault(
                    (dim, original), ValueMatch(dim, original, key, "fuzzy", round(score, 4))
                )
        return tuple(sorted(out.values(), key=lambda m: (-m.score, m.value))[:limit])

    def scan(
        self,
        tenant_id: str,
        tokens: Sequence[str],
        dimensions: Iterable[str],
        *,
        allowed_keys: Mapping[str, frozenset[Any]] | None = None,
        skip: set[int] | None = None,
        max_ngram: int = 4,
    ) -> list[SpanMatch]:
        """Find dimension values inside a tokenized question (longest spans first).

        A span never starts or ends with a function word ("ki", "of", "for"...), so
        "koramangala ki" is read as the value "koramangala", not as a partial match.
        """
        dims = list(dimensions)
        skip = skip or set()
        taken: set[int] = set()
        out: list[SpanMatch] = []
        for n in range(min(max_ngram, len(tokens)), 0, -1):
            for i in range(len(tokens) - n + 1):
                span = set(range(i, i + n))
                if span & (taken | skip):
                    continue
                text = " ".join(tokens[i : i + n])
                if not any(ch.isalnum() for ch in tokens[i] + tokens[i + n - 1]):
                    continue
                if len(normalize_value(text)) < 2:
                    continue
                edged = _edge(tokens[i]) or _edge(tokens[i + n - 1])
                look = self.lookup(
                    tenant_id,
                    text,
                    dims,
                    allowed_keys=allowed_keys,
                    fuzzy=len(text) >= 5 and not edged,
                )
                if edged and not (  # "tier a": an edge word is fine in an exact name
                    look.best is not None
                    and look.status == "matched"
                    and look.best.method in ("exact", "normalized", "alias")
                ):
                    continue
                if look.status != "none":
                    out.append(SpanMatch(i, i + n, text, look))
                    taken |= span
        return sorted(out, key=lambda s: s.start_token)
