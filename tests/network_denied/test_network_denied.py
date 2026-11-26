"""IF-SYS-115-V02 / ZC-02: Phase 0 code paths make no outbound attempts; blocks are real."""

from __future__ import annotations

import os
import socket
from pathlib import Path

import pytest

from insightflow.cli.main import main
from tests.conftest import NETWORK_ATTEMPTS, ORIGINAL_CONNECT

pytestmark = pytest.mark.network_denied

REPO = Path(__file__).resolve().parents[2]


def test_in_process_guard_blocks_and_records(expect_network_attempt: list[str]) -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(OSError, match="outbound network blocked"):
            s.connect(("203.0.113.10", 443))  # TEST-NET-3, never routable
    finally:
        s.close()
    with pytest.raises(OSError, match="DNS lookup blocked"):
        socket.getaddrinfo("example.com", 443)
    assert NETWORK_ATTEMPTS[-2:] == [
        "connect ('203.0.113.10', 443)",
        "getaddrinfo 'example.com'",
    ]  # the fixture removes these so the session-level check stays clean


def test_loopback_is_allowed() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        cli.connect(srv.getsockname())
    finally:
        cli.close()
        srv.close()


def test_phase0_commands_make_no_network_attempts(capsys: pytest.CaptureFixture[str]) -> None:
    before = list(NETWORK_ATTEMPTS)
    assert main(["doctor", "--zero-cost"]) == 0
    assert main(["doctor", "--licences", "--lock", str(REPO / "uv.lock")]) in (0, 1)
    capsys.readouterr()
    assert before == NETWORK_ATTEMPTS


@pytest.mark.skipif(
    os.environ.get("INSIGHTFLOW_OS_NETWORK_BLOCKED") != "1",
    reason="OS-level network block not active (run via scripts/run-offline.sh / CI job)",
)
def test_os_level_block_is_effective() -> None:
    """Bypass the in-process guard and prove the kernel/sandbox refuses outbound traffic."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(3)
    try:
        # Error text differs by mechanism (ENETUNREACH, EPERM, timeout), so match the type only.
        with pytest.raises(OSError):  # noqa: PT011
            ORIGINAL_CONNECT(s, ("1.1.1.1", 443))
    finally:
        s.close()
