"""Join graph (IF-SYS-025) with cardinality-aware path finding (ACC-M08).

Edges come from the semantic model's ``joins``; ``rejected`` joins are never used. Each
traversal knows whether it can multiply rows of the base entity ("fan-out"): walking from the
many side to the one side of a ``many_to_one`` join is safe; the reverse direction, and any
``many_to_many`` join, fans out. Paths are chosen by lowest cost (fan-out and unreviewed
edges are expensive), with ties broken by join id so compilation is deterministic.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass

from insightflow.semantic.expressions import parse_column_ref
from insightflow.semantic.model import Join, SemanticModel

_FANOUT_COST = 1000
_UNREVIEWED_COST = 50


@dataclass(frozen=True, slots=True)
class JoinStep:
    join_id: str
    from_entity: str
    from_column: str
    to_entity: str
    to_column: str
    fanout: bool
    status: str


@dataclass(frozen=True, slots=True)
class JoinPath:
    steps: tuple[JoinStep, ...]

    @property
    def fanout(self) -> bool:
        return any(s.fanout for s in self.steps)

    @property
    def unreviewed(self) -> tuple[str, ...]:
        return tuple(s.join_id for s in self.steps if s.status != "approved")


def _fanout(card: str, forward: bool) -> bool:
    if card == "one_to_one":
        return False
    if card == "many_to_many":
        return True
    if card == "many_to_one":
        return not forward
    return forward  # one_to_many


class JoinGraph:
    def __init__(self, model: SemanticModel) -> None:
        self._edges: dict[str, list[JoinStep]] = {}
        for j in model.joins:
            if j.status == "rejected":
                continue
            for step in self._steps(j):
                self._edges.setdefault(step.from_entity, []).append(step)
        for steps in self._edges.values():
            steps.sort(key=lambda s: (s.join_id, s.to_entity))

    @staticmethod
    def _steps(j: Join) -> tuple[JoinStep, JoinStep]:
        left = parse_column_ref(j.left, where=f"join {j.id}")
        right = parse_column_ref(j.right, where=f"join {j.id}")
        fwd = JoinStep(
            j.id,
            left.entity,
            left.column,
            right.entity,
            right.column,
            _fanout(j.cardinality, True),
            j.status,
        )
        back = JoinStep(
            j.id,
            right.entity,
            right.column,
            left.entity,
            left.column,
            _fanout(j.cardinality, False),
            j.status,
        )
        return fwd, back

    def path(self, start: str, goal: str, *, allow_unreviewed: bool = True) -> JoinPath | None:
        if start == goal:
            return JoinPath(())
        # Dijkstra with deterministic tie-breaking on the sequence of join ids.
        heap: list[tuple[int, tuple[str, ...], str, tuple[JoinStep, ...]]] = [(0, (), start, ())]
        best: dict[str, int] = {}
        while heap:
            cost, ids, node, steps = heapq.heappop(heap)
            if node == goal:
                return JoinPath(steps)
            if best.get(node, 1 << 60) <= cost:
                continue
            best[node] = cost
            for s in self._edges.get(node, ()):
                if s.status != "approved" and not allow_unreviewed:
                    continue
                if any(p.from_entity == s.to_entity for p in steps) or s.to_entity == start:
                    continue  # no cycles
                c = (
                    cost
                    + 1
                    + (_FANOUT_COST if s.fanout else 0)
                    + (_UNREVIEWED_COST if s.status != "approved" else 0)
                )
                heapq.heappush(heap, (c, (*ids, s.join_id), s.to_entity, (*steps, s)))
        return None

    def tree(
        self, base: str, targets: set[str], *, allow_unreviewed: bool = True
    ) -> dict[str, JoinPath] | None:
        """Paths from ``base`` to each target, or None if any target is unreachable."""
        out: dict[str, JoinPath] = {}
        for t in sorted(targets):
            p = self.path(base, t, allow_unreviewed=allow_unreviewed)
            if p is None:
                return None
            out[t] = p
        return out
