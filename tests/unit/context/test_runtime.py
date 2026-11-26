"""Deadlines, cancellation and limits (v1 R08)."""

from __future__ import annotations

import threading
import time

import pytest

from insightflow.context.runtime import CancelToken, Deadline, Limits, OperationScope
from insightflow.errors import ExecutionError


def test_cancel_runs_callbacks_once_and_survives_failures() -> None:
    tok = CancelToken()
    calls: list[str] = []

    def boom() -> None:
        raise RuntimeError("x")

    tok.add_callback(boom)
    tok.add_callback(lambda: calls.append("a"))
    remove = tok.add_callback(lambda: calls.append("removed"))
    remove()
    tok.cancel("user")
    tok.cancel("again")
    assert calls == ["a"]
    assert tok.reason == "user"
    late: list[int] = []
    tok.add_callback(lambda: late.append(1))
    assert late == [1]
    with pytest.raises(ExecutionError) as e:
        tok.raise_if_cancelled()
    assert e.value.code == "IF-EXEC-CANCELLED"


def test_cancel_is_thread_safe() -> None:
    tok = CancelToken()
    hits: list[int] = []
    lock = threading.Lock()

    def cb() -> None:
        with lock:
            hits.append(1)

    tok.add_callback(cb)
    threads = [threading.Thread(target=tok.cancel) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert hits == [1]


def test_deadline() -> None:
    d = Deadline.after(0.05)
    assert not d.expired
    time.sleep(0.06)
    assert d.expired
    with pytest.raises(ExecutionError) as e:
        d.raise_if_expired()
    assert e.value.code == "IF-EXEC-TIMEOUT"
    with pytest.raises(ValueError, match="future"):
        Deadline.after(0)


@pytest.mark.parametrize("kw", [{"max_rows": 0}, {"max_bytes": 0}, {"timeout_s": 0}])
def test_limits_must_be_positive(kw: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="positive"):
        Limits(**kw)  # type: ignore[arg-type]


def test_operation_scope_checks_both() -> None:
    op = OperationScope(Limits(timeout_s=5))
    op.check()
    op.cancel.cancel()
    with pytest.raises(ExecutionError, match="cancelled"):
        op.check()
