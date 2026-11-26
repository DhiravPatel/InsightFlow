"""Property tests for the zero-cost guard (ZC-CFG-01)."""

from __future__ import annotations

from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from insightflow.config.zero_cost import scan

segment = st.from_regex(r"[a-z][a-z0-9_]{0,10}", fullmatch=True).filter(
    lambda s: s != "connectors" and "key" not in s and "token" not in s
)
label = st.from_regex(r"[a-z][a-z0-9-]{0,12}", fullmatch=True)
remote_host = st.builds(lambda a, b: f"{a}.{b}.com", label, label)
loopback_host = st.sampled_from(["127.0.0.1", "localhost", "[::1]", "127.1.2.3"])
scheme = st.sampled_from(["http", "https", "grpc", "postgresql", "redis"])


def _nest(path: list[str], value: Any) -> dict[str, Any]:
    node: Any = value
    for part in reversed(path):
        node = {part: node}
    assert isinstance(node, dict)
    return node


@given(st.lists(segment, min_size=1, max_size=4), scheme, remote_host)
def test_any_remote_url_outside_connectors_is_flagged(path: list[str], sch: str, host: str) -> None:
    findings = scan(_nest(path, f"{sch}://{host}/x"))
    assert ".".join(path) in {f.key for f in findings}


@given(st.lists(segment, min_size=1, max_size=4), scheme, loopback_host)
def test_loopback_urls_never_flagged_by_url_rule(path: list[str], sch: str, host: str) -> None:
    findings = scan(_nest(path, f"{sch}://{host}:1234/x"))
    assert not [f for f in findings if f.rule == "ZC-R8"]


@given(st.lists(segment, min_size=0, max_size=3), remote_host)
def test_connector_subtree_is_exempt(path: list[str], host: str) -> None:
    findings = scan({"connectors": [_nest([*path, "dsn"], f"postgresql://{host}/db")]})
    assert findings == ()
