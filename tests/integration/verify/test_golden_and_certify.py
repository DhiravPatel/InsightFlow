"""Golden metric tests and certification gate (SM-01, SM-03, IF-SYS-113-V03)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow.catalog.store import MetadataStore
from insightflow.errors import SemanticModelError
from insightflow.semantic import load_model_text
from insightflow.verify.metric_tests import certify, record_outcomes, run_golden_tests


def test_all_golden_tests_pass_on_both_engines(conn: Any, rst_resolved: Any) -> None:
    outcomes = run_golden_tests(rst_resolved, conn)
    assert len(outcomes) == 9
    assert [o for o in outcomes if not o.passed] == []


def test_wrong_expectation_fails_with_diff(conn: Any, rst_yaml: str) -> None:
    doc = yaml.safe_load(rst_yaml)
    doc["golden_tests"][0]["expected"]["value"] = 1.0
    model = load_model_text(yaml.safe_dump(doc))
    bad = [o for o in run_golden_tests(model, conn) if not o.passed]
    assert [o.test_id for o in bad] == ["net_sales.scalar.jul"]
    assert "expected [1.0]" in bad[0].detail


def test_certification_requires_passing_tests_and_components(
    tmp_path: Path, conn: Any, rst_resolved: Any
) -> None:
    with MetadataStore(tmp_path / "c.db") as store:
        with pytest.raises(SemanticModelError) as e:
            certify(store, "acme", rst_resolved, "net_sales", "finance@example.invalid")
        assert e.value.code == "IF-SEM-NOT-CERTIFIABLE"
        assert any("has not run" in i for i in e.value.issues)
        record_outcomes(store, "acme", rst_resolved, run_golden_tests(rst_resolved, conn))
        with pytest.raises(SemanticModelError) as e:
            certify(store, "acme", rst_resolved, "aov", "finance@example.invalid")
        assert any("component metric net_sales is not certified" in i for i in e.value.issues)
        for mid in ("net_sales", "orders", "aov"):
            rec = certify(store, "acme", rst_resolved, mid, "finance@example.invalid", "ok")
            assert rec.version == 1
        assert store.approved_metric_versions("acme") == {
            ("net_sales", 1),
            ("orders", 1),
            ("aov", 1),
        }
        assert store.approved_metric_versions("globex") == frozenset()
        with pytest.raises(SemanticModelError) as e:
            certify(store, "acme", rst_resolved, "gross_sales", "finance@example.invalid")
        assert any("golden tests" in i for i in e.value.issues)


def test_failed_golden_test_blocks_certification(tmp_path: Path, conn: Any, rst_yaml: str) -> None:
    doc = yaml.safe_load(rst_yaml)
    doc["golden_tests"][1]["expected"]["rows"][0][1] = 0
    model = load_model_text(yaml.safe_dump(doc))
    with MetadataStore(tmp_path / "c.db") as store:
        record_outcomes(store, "acme", model, run_golden_tests(model, conn))
        with pytest.raises(SemanticModelError) as e:
            certify(store, "acme", model, "net_sales", "x")
        assert any("net_sales.by_outlet.aug failed" in i for i in e.value.issues)


def test_version_bump_drops_certification(
    tmp_path: Path, conn: Any, rst_resolved: Any, rst_yaml: str
) -> None:
    with MetadataStore(tmp_path / "c.db") as store:
        record_outcomes(store, "acme", rst_resolved, run_golden_tests(rst_resolved, conn))
        certify(store, "acme", rst_resolved, "net_sales", "x")
        doc = yaml.safe_load(rst_yaml)
        for m in doc["metrics"]:
            if m["id"] == "net_sales":
                m["version"] = 2
        bumped = load_model_text(yaml.safe_dump(doc))
        assert ("net_sales", 2) not in store.approved_metric_versions("acme")
        with pytest.raises(SemanticModelError):
            certify(store, "acme", bumped, "net_sales", "x")
