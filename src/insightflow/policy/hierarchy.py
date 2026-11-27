"""Organization hierarchy service (IF-SYS-109, OH-01..OH-03, OH-06).

* Ingestion validates a forest: unique ids, known parents, no cycles, declared unit types.
* A principal's scope is the union of subtrees under units where they hold a scoping role,
  plus the units where they hold any other role (OH-01). Expired or not-yet-valid memberships
  are ignored (OH-06, fail closed).
* Each snapshot has a content version that feeds the policy fingerprint, so caches invalidate
  on a reorg (OH-03, IF-SYS-109-V04).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from insightflow.errors import InsightFlowError
from insightflow.policy.model import KeyValue, OrgModel


class HierarchyError(InsightFlowError):
    code = "IF-ORG-INVALID"


@dataclass(frozen=True, slots=True)
class Scope:
    units: frozenset[str]
    #: dimension id -> allowed key values (union over scoped units).
    keys: dict[str, frozenset[KeyValue]]


class Hierarchy:
    def __init__(self, org: OrgModel) -> None:
        self.org = org
        self._units = {u.id: u for u in org.units}
        problems = self._validate()
        if problems:
            raise HierarchyError(
                f"org hierarchy rejected: {'; '.join(problems[:10])}"
                + (f" (+{len(problems) - 10} more)" if len(problems) > 10 else "")
            )
        self._children: dict[str, list[str]] = {}
        for u in org.units:
            if u.parent is not None:
                self._children.setdefault(u.parent, []).append(u.id)
        body = json.dumps(org.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        self.version = hashlib.sha256(body.encode()).hexdigest()[:16]

    def _validate(self) -> list[str]:
        problems: list[str] = []
        ids = [u.id for u in self.org.units]
        dups = sorted({i for i in ids if ids.count(i) > 1})
        if dups:
            problems.append(f"duplicate unit ids {dups}")
        types = set(self.org.unit_types)
        bound = {b.dimension for b in self.org.bindings}
        for u in self.org.units:
            if types and u.type not in types:
                problems.append(f"unit {u.id} has undeclared type {u.type!r}")
            if u.parent is not None and u.parent not in self._units:
                problems.append(f"unit {u.id} has unknown parent {u.parent!r}")
            for dim in u.keys:
                if dim not in bound:
                    problems.append(f"unit {u.id} has keys for unbound dimension {dim!r}")
        for u in self.org.units:  # cycle check: walk to the root
            seen = {u.id}
            cur = u.parent
            while cur is not None and cur in self._units:
                if cur in seen:
                    problems.append(f"cycle through unit {u.id}")
                    break
                seen.add(cur)
                cur = self._units[cur].parent
        for m in self.org.memberships:
            if m.unit not in self._units:
                problems.append(f"membership of {m.user} references unknown unit {m.unit!r}")
        return problems

    def subtree(self, unit_id: str) -> set[str]:
        out, stack = set(), [unit_id]
        while stack:
            u = stack.pop()
            if u in out:
                continue
            out.add(u)
            stack.extend(self._children.get(u, ()))
        return out

    def ancestors(self, unit_id: str) -> set[str]:
        out: set[str] = set()
        cur = self._units[unit_id].parent if unit_id in self._units else None
        while cur is not None and cur not in out:
            out.add(cur)
            cur = self._units[cur].parent if cur in self._units else None
        return out

    def scope_for(self, user_id: str, *, now: datetime, extra_units: Iterable[str] = ()) -> Scope:
        units: set[str] = set()
        scoping = set(self.org.scoping_roles)
        for m in self.org.memberships:
            if m.user != user_id:
                continue
            if (m.valid_from and now < m.valid_from) or (m.valid_until and now >= m.valid_until):
                continue
            units |= self.subtree(m.unit) if m.role in scoping else {m.unit}
        units |= {u for u in extra_units if u in self._units}
        keys: dict[str, set[KeyValue]] = {b.dimension: set() for b in self.org.bindings}
        for uid in units:
            for dim, values in self._units[uid].keys.items():
                keys.setdefault(dim, set()).update(values)
        return Scope(frozenset(units), {k: frozenset(v) for k, v in keys.items()})
