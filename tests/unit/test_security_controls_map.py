"""The Part XV control map (tests/security/controls.yaml) covers every SEC2 id with real tests."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_every_control_is_mapped_to_existing_tests() -> None:
    spec = yaml.safe_load((ROOT / "tests/security/controls.yaml").read_text())
    assert sorted(spec["controls"]) == [f"SEC2-{i:02d}" for i in range(1, 15)]
    nodes = [t for c in spec["controls"].values() for t in c["tests"]]
    nodes += [t for ts in spec["baseline"].values() for t in ts]
    for c in spec["controls"].values():
        assert c["tests"] and c["threat"]
    for node in nodes:
        path, fn = node.split("::")
        src = (ROOT / path).read_text()
        assert re.search(rf"^(async )?def {re.escape(fn)}\(", src, re.M), node
