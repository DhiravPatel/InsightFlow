"""In-process metrics in the Prometheus text format 0.0.4 (ZC-OPS-03).

Standard library only and nothing is pushed anywhere: the host scrapes ``GET /v1/metrics``
on the loopback sidecar (``observability.metrics_endpoint: true``) or calls
:meth:`Registry.render` itself.

Labels are a closed, low-cardinality set (status, route, error code). Tenant, user, question
and SQL text never become labels: metrics are not a side channel around the audit log and
its access rules.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable

Labels = tuple[tuple[str, str], ...]

#: Seconds; covers cache hits (ms) to the 30 s default deadline.
BUCKETS: tuple[float, ...] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)

_HELP = {
    "insightflow_ask_total": ("counter", "Answered, refused and failed ask() calls."),
    "insightflow_ask_duration_seconds": ("histogram", "Wall time of ask() by route."),
    "insightflow_source_errors_total": ("counter", "Source errors by InsightFlow error code."),
    "insightflow_answer_cache_errors_total": (
        "counter",
        "Answer-cache read/write failures treated as misses.",
    ),
    "insightflow_answer_cache_bytes": ("gauge", "Bytes held by the answer cache."),
    "insightflow_build_info": ("gauge", "Always 1; the version is a label."),
}


def _escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt(labels: Labels, extra: Labels = ()) -> str:
    items = (*labels, *extra)
    if not items:
        return ""
    return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in items) + "}"


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


class Registry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, Labels], float] = {}
        self._hist: dict[tuple[str, Labels], list[float]] = {}  # bucket counts + sum + count
        self._gauges: dict[str, Callable[[], Iterable[tuple[Labels, float]]]] = {}

    def inc(self, name: str, amount: float = 1.0, **labels: str) -> None:
        key = (name, tuple(sorted(labels.items())))
        with self._lock:
            self._counters[key] = self._counters.get(key, 0.0) + amount

    def observe(self, name: str, value: float, **labels: str) -> None:
        key = (name, tuple(sorted(labels.items())))
        with self._lock:
            h = self._hist.setdefault(key, [0.0] * (len(BUCKETS) + 2))
            for i, b in enumerate(BUCKETS):
                if value <= b:
                    h[i] += 1
            h[-2] += value
            h[-1] += 1

    def gauge(self, name: str, read: Callable[[], Iterable[tuple[Labels, float]]]) -> None:
        """Register a gauge read at scrape time (e.g. cache size)."""
        with self._lock:
            self._gauges[name] = read

    def value(self, name: str, **labels: str) -> float:
        with self._lock:
            return self._counters.get((name, tuple(sorted(labels.items()))), 0.0)

    def render(self) -> str:
        with self._lock:
            counters = dict(self._counters)
            hist = {k: list(v) for k, v in self._hist.items()}
            gauges = dict(self._gauges)
        lines: list[str] = []
        names = sorted({n for n, _ in counters} | {n for n, _ in hist} | set(gauges))
        for name in names:
            kind, text = _HELP.get(name, ("untyped", name))
            lines += [f"# HELP {name} {text}", f"# TYPE {name} {kind}"]
            for (n, labels), v in sorted(counters.items()):
                if n == name:
                    lines.append(f"{name}{_fmt(labels)} {_num(v)}")
            for (n, labels), h in sorted(hist.items()):
                if n != name:
                    continue
                for i, b in enumerate(BUCKETS):
                    lines.append(f"{name}_bucket{_fmt(labels, (('le', _num(b)),))} {_num(h[i])}")
                lines.append(f"{name}_bucket{_fmt(labels, (('le', '+Inf'),))} {_num(h[-1])}")
                lines.append(f"{name}_sum{_fmt(labels)} {_num(h[-2])}")
                lines.append(f"{name}_count{_fmt(labels)} {_num(h[-1])}")
            if name in gauges:
                try:
                    samples = list(gauges[name]())
                except Exception:  # noqa: S112 - a broken gauge must not break the scrape
                    continue
                lines += [f"{name}{_fmt(labels)} {_num(v)}" for labels, v in samples]
        return "\n".join(lines) + "\n"
