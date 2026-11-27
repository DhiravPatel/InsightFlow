"""Every declarative pack (M16, ADR-045): lint clean against its fixture catalog, deterministic
fixture, and every metric passes its golden tests against the pure-Python reference and
certifies (IF-SYS-113-V01..V03)."""

from __future__ import annotations

from pathlib import Path

import pytest

from insightflow.eval.environment import build
from insightflow.packs import load_pack
from insightflow.packs.framework import available, lint_pack

DECLARATIVE = [p for p in available() if load_pack(p).declarative]


def test_all_ten_declarative_packs_exist() -> None:
    assert sorted(DECLARATIVE) == sorted(
        ["ecm", "sas", "fin", "crm", "inv", "hrp", "mkt", "sup", "mfg", "log"]
    )


@pytest.mark.parametrize("pack_id", DECLARATIVE)
def test_pack_golden_metrics_pass_and_certify(pack_id: str, tmp_path: Path) -> None:
    pack = load_pack(pack_id)
    ds = pack.generate(42, "tiny")
    assert ds.fingerprint() == pack.generate(42, "tiny").fingerprint()
    errors = [i for i in lint_pack(pack, ds) if i.severity == "error"]
    assert not errors, errors
    env = build(pack, tmp_path / pack_id)
    try:
        failed = [o for o in env.golden if not o.passed]
        assert env.golden and not failed, failed[:3]
        model = env.client._model(env.certifier())
        assert set(env.certified) == {m.id for m in model.model.metrics}
        assert env.doc_truth  # FX-03 documents with ground truth
    finally:
        env.close()
