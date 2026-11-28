"""Verified query library (IX.4, IF-SYS-100-V01..V07, ACC-M02, SEC2-14).

An entry is an owner-approved question -> IR template with typed slots. Matching masks the
slot-like spans of a question (time phrases -> ``{time}``, numbers -> ``{limit}``, dimension
values -> ``{<dimension>}``) and scores it against each paraphrase with a Dice coefficient over
content tokens; ``score >= direct_threshold`` (default 0.92) allows direct use (router R5).
Every slot must be resolved or the entry is not used (IF-SYS-100-V02).

Entries bind to metric versions; when the semantic model's version differs the entry is
quarantined and never served (IF-SYS-100-V04). Entries are tenant-scoped; shared entries
require an explicit publish (IF-SYS-100-V05). New entries start ``proposed`` and need an
approval by someone other than the proposer when four-eyes is on (IF-SYS-100-V07, SEC2-14).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from insightflow.catalog.store import MetadataStore
from insightflow.errors import InsightFlowError, IRValidationError
from insightflow.ir.document import IRDocument, parse_document
from insightflow.normalize.normalizer import NormalizedQuestion
from insightflow.semantic.lint import ResolvedModel
from insightflow.valueindex.index import ValueIndex

SHARED_TENANT = "*"
_STOP = frozenset(
    {
        "the",
        "a",
        "an",
        "of",
        "for",
        "in",
        "on",
        "at",
        "by",
        "me",
        "show",
        "give",
        "what",
        "is",
        "are",
        "was",
        "were",
        "how",
        "much",
        "many",
        "please",
        "tell",
        "kya",
        "hai",
        "ka",
        "ki",
        "ke",
    }
)
_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")


class VQLError(InsightFlowError):
    code = "IF-VQL-INVALID"


class Slot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: Literal["time", "integer", "value"]
    dimension: str | None = None
    default: Any = None
    min: int | None = 1
    max: int | None = 1000


class Entry(BaseModel):
    """IF-SYS-100-V01: every field is required except ``slots`` defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,95}$")
    canonical: str = Field(min_length=3, max_length=300)
    paraphrases: tuple[str, ...] = Field(min_length=1, max_length=50)
    ir: dict[str, Any]
    slots: dict[str, Slot] = Field(default_factory=dict)
    owner: str = Field(min_length=1)
    approved_at: datetime | None = None
    metric_versions: dict[str, int] = Field(min_length=1)
    test_result_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    def texts(self) -> list[str]:
        return [self.canonical, *self.paraphrases]


@dataclass(frozen=True, slots=True)
class Match:
    entry_id: str
    score: float
    document: IRDocument | None
    unresolved: tuple[str, ...]
    filled: dict[str, Any]
    paraphrase: str


def content_tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"\{[a-z0-9_]+\}|[\w]+", text.lower()) if t not in _STOP]


def dice(a: Sequence[str], b: Sequence[str]) -> float:
    sa, sb = set(a), set(b)
    return 2 * len(sa & sb) / (len(sa) + len(sb)) if sa or sb else 0.0


def _render(node: Any, values: Mapping[str, Any]) -> Any:
    if isinstance(node, str):
        m = re.fullmatch(r"\{\{([a-z][a-z0-9_]*)\}\}", node)
        if m:
            return values[m.group(1)]
        return node
    if isinstance(node, list):
        return [_render(v, values) for v in node]
    if isinstance(node, dict):
        return {k: _render(v, values) for k, v in node.items()}
    return node


def _placeholders(node: Any) -> set[str]:
    if isinstance(node, str):
        m = re.fullmatch(r"\{\{([a-z][a-z0-9_]*)\}\}", node)
        return {m.group(1)} if m else set()
    if isinstance(node, list):
        return set().union(*(_placeholders(v) for v in node)) if node else set()
    if isinstance(node, dict):
        return set().union(*(_placeholders(v) for v in node.values())) if node else set()
    return set()


def validate_entry(raw: Mapping[str, Any], model: ResolvedModel) -> Entry:
    """Schema + consistency lint for one entry (IF-SYS-100-V01)."""
    try:
        e = Entry.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        raise VQLError(
            f"entry {raw.get('id')!r}: {'.'.join(map(str, first['loc']))}: {first['msg']}"
        ) from None
    used = _placeholders(e.ir)
    missing = used - set(e.slots)
    if missing:
        raise VQLError(f"entry {e.id!r}: IR uses undeclared slots {sorted(missing)}")
    for text in e.texts():
        for name in _PLACEHOLDER.findall(text):
            if name not in e.slots:
                raise VQLError(f"entry {e.id!r}: text uses undeclared slot {{{name}}}")
    for name, slot in e.slots.items():
        if slot.type == "value" and (
            slot.dimension is None or model.model.dimension(slot.dimension) is None
        ):
            raise VQLError(f"entry {e.id!r}: slot {name!r} needs a known dimension")
    for mid in e.metric_versions:
        if model.model.metric(mid) is None:
            raise VQLError(f"entry {e.id!r}: unknown metric {mid!r}")
    return e


def entry_status(e: Entry, model: ResolvedModel) -> Literal["active", "quarantined"]:
    for mid, version in e.metric_versions.items():
        m = model.model.metric(mid)
        if m is None or m.version != version:
            return "quarantined"
    return "active"


class VerifiedQueryLibrary:
    def __init__(
        self, store: MetadataStore, *, direct_threshold: float = 0.92, four_eyes: bool = True
    ) -> None:
        self.store = store
        self.threshold = direct_threshold
        self.four_eyes = four_eyes

    # -- lifecycle ------------------------------------------------------------------------

    def _put(
        self,
        tenant_id: str,
        e: Entry,
        status: str,
        proposed_by: str,
        approved_by: str | None,
        shared: bool,
    ) -> None:
        body = e.model_dump(mode="json")
        with self.store.transaction() as con:
            con.execute(
                "DELETE FROM vql_text WHERE tenant_id = ? AND entry_id = ?", (tenant_id, e.id)
            )
            con.execute(
                "INSERT INTO verified_queries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (tenant_id, entry_id) DO UPDATE SET status=excluded.status, "
                "canonical=excluded.canonical, entry_json=excluded.entry_json, "
                "owner=excluded.owner, proposed_by=excluded.proposed_by, "
                "approved_by=excluded.approved_by, approved_at=excluded.approved_at, "
                "metric_versions_json=excluded.metric_versions_json, test_hash=excluded.test_hash, "
                "shared=excluded.shared",
                (
                    tenant_id,
                    e.id,
                    status,
                    e.canonical,
                    json.dumps(body, sort_keys=True),
                    e.owner,
                    proposed_by,
                    approved_by,
                    datetime.now(UTC).isoformat(timespec="seconds") if approved_by else None,
                    json.dumps(e.metric_versions, sort_keys=True),
                    e.test_result_hash,
                    int(shared),
                ),
            )
            for text in e.texts():
                con.execute(
                    "INSERT INTO vql_text (text, tenant_id, entry_id) VALUES (?, ?, ?)",
                    (text.lower(), tenant_id, e.id),
                )

    def propose(
        self, tenant_id: str, raw: Mapping[str, Any], model: ResolvedModel, proposed_by: str
    ) -> Entry:
        """Feedback or analyst candidate: stored as ``proposed`` and never served (V07)."""
        e = validate_entry(raw, model)
        self._put(tenant_id, e, "proposed", proposed_by, None, shared=False)
        return e

    def approve(self, tenant_id: str, entry_id: str, approver: str, model: ResolvedModel) -> Entry:
        row = self.store.query(
            "SELECT entry_json, proposed_by, status FROM verified_queries WHERE "
            "tenant_id = ? AND entry_id = ?",
            (tenant_id, entry_id),
        )
        if not row:
            raise VQLError(f"no entry {entry_id!r}", code="IF-VQL-UNKNOWN")
        entry_json, proposed_by, status = row[0]
        if status not in ("proposed", "quarantined"):
            raise VQLError(f"entry {entry_id!r} is {status}", code="IF-VQL-STATE")
        if self.four_eyes and approver == proposed_by:
            raise VQLError(
                "four-eyes rule: the proposer cannot approve their own entry",
                code="IF-VQL-FOUR-EYES",
            )
        e = validate_entry(json.loads(entry_json), model)
        if entry_status(e, model) != "active":
            raise VQLError(
                f"entry {entry_id!r} binds outdated metric versions; re-test it first",
                code="IF-VQL-QUARANTINED",
            )
        self._put(tenant_id, e, "active", proposed_by, approver, shared=False)
        return e

    def load_approved(
        self,
        tenant_id: str,
        entries: Iterable[Mapping[str, Any]],
        model: ResolvedModel,
        *,
        loaded_by: str,
        shared: bool = False,
    ) -> list[str]:
        """Owner-authored YAML entries that already carry an approval timestamp."""
        ids = []
        tenant = SHARED_TENANT if shared else tenant_id
        for raw in entries:
            e = validate_entry(raw, model)
            if e.approved_at is None:
                raise VQLError(f"entry {e.id!r} has no approved_at; use propose() instead")
            self._put(tenant, e, entry_status(e, model), loaded_by, e.owner, shared=shared)
            ids.append(e.id)
        return ids

    def refresh_status(self, tenant_id: str, model: ResolvedModel) -> list[str]:
        """Quarantine active entries whose metric versions changed (V04). Returns their ids."""
        quarantined = []
        for entry_id, entry_json in self.store.query(
            "SELECT entry_id, entry_json FROM verified_queries WHERE tenant_id IN (?, ?) AND "
            "status = 'active'",
            (tenant_id, SHARED_TENANT),
        ):
            if entry_status(Entry.model_validate(json.loads(entry_json)), model) == "quarantined":
                with self.store.transaction() as con:
                    con.execute(
                        "UPDATE verified_queries SET status = 'quarantined' WHERE entry_id = ? "
                        "AND tenant_id IN (?, ?)",
                        (entry_id, tenant_id, SHARED_TENANT),
                    )
                quarantined.append(entry_id)
        return quarantined

    def active_entries(self, tenant_id: str) -> list[Entry]:
        """Approved, non-quarantined entries of ``tenant_id`` plus shared ones (UI-01)."""
        rows = self.store.query(
            "SELECT entry_json FROM verified_queries WHERE tenant_id IN (?, ?) AND "
            "status = 'active' ORDER BY entry_id",
            (tenant_id, SHARED_TENANT),
        )
        return [Entry.model_validate(json.loads(r[0])) for r in rows]

    # -- matching -----------------------------------------------------------------------

    def _masked(
        self,
        q: NormalizedQuestion,
        values: ValueIndex | None,
        tenant_id: str,
        value_dims: Sequence[str],
        allowed_keys: Mapping[str, frozenset[Any]] | None,
    ) -> tuple[list[str], dict[str, Any]]:
        text = q.text
        found: dict[str, Any] = {}
        spans: list[tuple[int, int, str]] = []
        for t in q.times:
            spans.append((t.start, t.end, "{time}"))
            found.setdefault("time", t.range.model_dump(mode="json", exclude_none=True))
        for n in q.numbers:
            if all(n.end <= a or n.start >= b for a, b, _ in spans):
                spans.append((n.start, n.end, "{limit}"))
                found.setdefault("limit", n.value)
        out = text
        for a, b, ph in sorted(spans, reverse=True):
            out = out[:a] + ph + out[b:]
        tokens = out.split()
        if values is not None and value_dims:
            skip = {i for i, tok in enumerate(tokens) if tok.startswith("{")}
            for sm in values.scan(
                tenant_id, tokens, value_dims, allowed_keys=allowed_keys, skip=skip
            ):
                best = sm.lookup.best
                if best is not None:
                    for i in range(sm.start_token, sm.end_token):
                        tokens[i] = f"{{{best.dimension}}}" if i == sm.start_token else ""
                    found.setdefault(f"value:{best.dimension}", best.value)
        return [t for t in tokens if t], found

    def match(
        self,
        tenant_id: str,
        q: NormalizedQuestion,
        model: ResolvedModel,
        *,
        values: ValueIndex | None = None,
        allowed_keys: Mapping[str, frozenset[Any]] | None = None,
        limit: int = 3,
    ) -> list[Match]:
        rows = self.store.query(
            "SELECT entry_id, entry_json FROM verified_queries WHERE tenant_id IN (?, ?) AND "
            "status = 'active'",
            (tenant_id, SHARED_TENANT),
        )
        if not rows:
            return []
        entries = [Entry.model_validate(json.loads(j)) for _, j in rows]
        value_dims = sorted(
            {
                s.dimension
                for e in entries
                for s in e.slots.values()
                if s.type == "value" and s.dimension
            }
        )
        masked, found = self._masked(q, values, tenant_id, value_dims, allowed_keys)
        qtok = content_tokens(" ".join(masked))
        out: list[Match] = []
        for e in entries:
            if entry_status(e, model) != "active":
                continue  # never serve a quarantined entry (V04)
            best_score, best_text = 0.0, e.canonical
            for text in e.texts():
                s = dice(qtok, content_tokens(text))
                if s > best_score:
                    best_score, best_text = s, text
            if best_score <= 0:
                continue
            filled: dict[str, Any] = {}
            unresolved: list[str] = []
            for name, slot in e.slots.items():
                if slot.type == "time":
                    v = found.get("time", slot.default)
                elif slot.type == "integer":
                    raw = found.get("limit", slot.default)
                    v = int(raw) if raw is not None and int(raw) == raw else None
                    if v is not None and not ((slot.min or 0) <= v <= (slot.max or 10**9)):
                        v = None
                else:
                    raw = found.get(f"value:{slot.dimension}", slot.default)
                    v = {"type": "string", "value": raw} if isinstance(raw, str) else None
                if v is None:
                    unresolved.append(name)
                else:
                    filled[name] = v
            doc = None
            if not unresolved:
                try:
                    doc = parse_document(_render(e.ir, filled))
                except IRValidationError:
                    unresolved.append("<template>")
            out.append(Match(e.id, round(best_score, 4), doc, tuple(unresolved), filled, best_text))
        out.sort(key=lambda m: (-m.score, m.entry_id))
        return out[:limit]

    def select_exemplars(
        self, matches: Sequence[Match], *, k: int = 5, max_tokens: int = 1500
    ) -> list[Match]:
        """IF-SYS-100-V06: up to ``k`` exemplars, diverse in IR shape, within a token budget."""
        chosen: list[Match] = []
        shapes: set[str] = set()
        budget = max_tokens
        for m in matches:
            if m.document is None:
                continue
            shape = hashlib.sha256(
                json.dumps(
                    sorted(m.document.nodes["n1"].model_dump().keys())
                    if "n1" in m.document.nodes
                    else [],
                    default=str,
                ).encode()
            ).hexdigest()
            cost = len(m.document.model_dump_json()) // 4 + len(m.paraphrase) // 4
            if shape in shapes and len(chosen) >= 2:
                continue
            if cost > budget:
                continue
            chosen.append(m)
            shapes.add(shape)
            budget -= cost
            if len(chosen) >= k:
                break
        return chosen
