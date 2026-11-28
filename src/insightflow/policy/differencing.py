"""SEC2-06 differencing heuristics: per-principal query audit with alerts.

The attack: a scoped principal reads a *published* company aggregate of metric ``m`` for a
window ``w`` (OH-04 allows it, without breakdowns) and also reads ``m`` over their own whole
scope for the same ``w``. Company minus scope is then the value of everything outside the
scope. When the outside part is a group smaller than ``privacy.min_group_size``, that is a
small-cell disclosure the small-cell suppression (OH-07) never saw, because neither answer
alone was small.

The monitor records, per (tenant, user), which (metric, window) pairs were answered at
company scope and which over the principal's full scope (no filter that narrows it). When a
pair completes and ``0 < hidden < min_group_size`` it returns a finding; the caller audits it
and raises an alert. Detection is per process and bounded (principals, entries per principal,
time window). The same rule runs over the audit log across processes
(:func:`scan_events`, ``insightflow security differencing``), because the ask audit records
the (metric, scope, window) observations.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Observation:
    metric: str
    window: str
    #: ``company`` (published above-scope aggregate) or ``scope`` (the principal's whole scope).
    kind: str


@dataclass(frozen=True, slots=True)
class Finding:
    tenant_id: str
    user_id: str
    metric: str
    window: str
    hidden: dict[str, int]  # bound dimension -> members outside the principal's scope
    min_group_size: int

    def summary(self) -> str:
        parts = ", ".join(f"{n} {d} value(s)" for d, n in sorted(self.hidden.items()))
        return (
            f"differencing risk: company total minus this principal's scope isolates {parts} "
            f"of {self.metric} (below the minimum group size {self.min_group_size})"
        )


def hidden_counts(
    row_filters: Sequence[tuple[str, Sequence[Any]]], members: Callable[[str], Iterable[Any]]
) -> dict[str, int]:
    """Members of each bound dimension that lie outside the principal's row scope."""
    out: dict[str, int] = {}
    for dim, visible in row_filters:
        total = {str(v) for v in members(dim)}
        out[dim] = len(total - {str(v) for v in visible})
    return out


def risky(hidden: Mapping[str, int], min_group_size: int) -> dict[str, int]:
    return {d: n for d, n in hidden.items() if 0 < n < min_group_size}


class DifferencingMonitor:
    def __init__(
        self,
        *,
        min_group_size: int,
        window_s: float = 86_400,
        max_principals: int = 10_000,
        max_entries: int = 500,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.min_group_size = min_group_size
        self.window_s = window_s
        self.max_principals = max_principals
        self.max_entries = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        #: (tenant, user) -> (metric, window, kind) -> last seen
        self._seen: OrderedDict[tuple[str, str], OrderedDict[tuple[str, str, str], float]] = (
            OrderedDict()
        )
        self._reported: set[tuple[str, str, str, str]] = set()

    def observe(
        self,
        tenant_id: str,
        user_id: str,
        observations: Iterable[Observation],
        hidden: Mapping[str, int],
    ) -> list[Finding]:
        """Record observations for an answered request; return newly completed risky pairs."""
        bad = risky(hidden, self.min_group_size)
        now = self._clock()
        found: list[Finding] = []
        with self._lock:
            who = (tenant_id, user_id)
            seen = self._seen.pop(who, OrderedDict())
            self._seen[who] = seen  # most recently used last
            for key in [k for k, t in seen.items() if now - t > self.window_s]:
                del seen[key]
            for o in observations:
                seen.pop((o.metric, o.window, o.kind), None)
                seen[(o.metric, o.window, o.kind)] = now
                other = "scope" if o.kind == "company" else "company"
                rep = (tenant_id, user_id, o.metric, o.window)
                if bad and (o.metric, o.window, other) in seen and rep not in self._reported:
                    self._reported.add(rep)
                    found.append(
                        Finding(tenant_id, user_id, o.metric, o.window, bad, self.min_group_size)
                    )
            while len(seen) > self.max_entries:
                seen.popitem(last=False)
            while len(self._seen) > self.max_principals:
                self._seen.popitem(last=False)
            if len(self._reported) > 100_000:
                self._reported.clear()
        return found


def scan_events(events: Iterable[Mapping[str, Any]], *, min_group_size: int) -> list[Finding]:
    """Cross-process check over audit ``ask`` events (oldest first).

    Each event needs ``tenant_id``, ``actor`` and a payload with ``differencing``:
    ``{"observations": [[metric, window, kind], ...], "hidden": {dim: n}}``. Windows are not
    time-limited here: the caller chooses which events to pass."""
    seen: dict[tuple[str, str], set[tuple[str, str, str]]] = {}
    reported: set[tuple[str, str, str, str]] = set()
    out: list[Finding] = []
    for e in events:
        d = (e.get("payload") or {}).get("differencing")
        if not d:
            continue
        who = (str(e["tenant_id"]), str(e["actor"]))
        bad = risky({str(k): int(v) for k, v in (d.get("hidden") or {}).items()}, min_group_size)
        mine = seen.setdefault(who, set())
        for metric, window, kind in d.get("observations") or ():
            mine.add((metric, window, kind))
            other = "scope" if kind == "company" else "company"
            rep = (*who, metric, window)
            if bad and (metric, window, other) in mine and rep not in reported:
                reported.add(rep)
                out.append(Finding(who[0], who[1], metric, window, bad, min_group_size))
    return out
