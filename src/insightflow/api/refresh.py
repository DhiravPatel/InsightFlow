"""Idle-window, CPU-capped document refresh (ZC-OPS-07).

Index refresh is incremental (content hash) and must not compete with answering on a shared
host. :class:`IdleThrottle` is called before each file of a directory sync:

1. **Idle window:** wait until no query is running and none was admitted for
   ``idle_after_s`` seconds, but never longer than ``max_idle_wait_s`` in total, so a busy
   host still gets its index refreshed eventually.
2. **CPU cap:** after each file, sleep so that this process's CPU time over the wall time
   of the refresh stays at or below ``max_cpu_percent`` of one core.

Both are measured, not estimated, and reported (waited, slept, CPU and wall seconds).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from insightflow.execute.coordinator import Admission
from insightflow.rag.service import SyncReport


@dataclass(slots=True)
class IdleThrottle:
    admission: Admission
    max_cpu_percent: int = 25
    idle_after_s: float = 2.0
    max_idle_wait_s: float = 300.0
    clock: Callable[[], float] = time.monotonic
    cpu_clock: Callable[[], float] = time.process_time
    sleep: Callable[[float], None] = time.sleep
    waited_s: float = 0.0
    slept_s: float = 0.0
    files: int = 0
    _start_wall: float | None = field(default=None, repr=False)
    _start_cpu: float = field(default=0.0, repr=False)

    def __call__(self) -> None:
        if self._start_wall is None:
            self._start_wall, self._start_cpu = self.clock(), self.cpu_clock()
        else:
            self._cap_cpu()
        self._await_idle()
        self.files += 1

    def finish(self) -> None:
        """Account for the last file (so the reported average respects the cap too)."""
        if self._start_wall is not None:
            self._cap_cpu()

    @property
    def cpu_s(self) -> float:
        return self.cpu_clock() - self._start_cpu if self._start_wall is not None else 0.0

    @property
    def wall_s(self) -> float:
        return self.clock() - self._start_wall if self._start_wall is not None else 0.0

    def _cap_cpu(self) -> None:
        cpu, wall = self.cpu_s, self.wall_s
        needed = cpu / (self.max_cpu_percent / 100) - wall
        if needed > 0:
            self.sleep(needed)
            self.slept_s += needed

    def _await_idle(self) -> None:
        if self.idle_after_s <= 0:
            return
        while self.waited_s < self.max_idle_wait_s:
            idle = self.admission.idle_for(self.clock())
            if idle >= self.idle_after_s:
                return
            step = min(self.idle_after_s - idle, 0.25, self.max_idle_wait_s - self.waited_s)
            self.sleep(max(step, 0.01))
            self.waited_s += max(step, 0.01)


@dataclass(frozen=True, slots=True)
class RefreshResult:
    report: SyncReport
    files: int
    waited_s: float
    slept_s: float
    cpu_s: float
    wall_s: float

    @property
    def cpu_percent(self) -> float:
        return 100 * self.cpu_s / self.wall_s if self.wall_s > 0 else 0.0
