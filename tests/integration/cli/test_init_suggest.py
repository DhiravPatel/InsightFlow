"""`insightflow init` (IF-SYS-114-V01) and `insightflow suggest --pack` (XIII.2 step 5)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow import InsightFlow
from insightflow.cli.main import main

GOV = ["--user", "gov", "--role", "governance"]


def test_init_writes_a_valid_zero_cost_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["init", "--dir", str(tmp_path), "--dsn", "data.sqlite"]) == 0
    for rel in (
        "insightflow.yaml",
        "semantic/model.yaml",
        "policy.yaml",
        ".insightflow/.gitignore",
    ):
        assert (tmp_path / rel).is_file(), rel
    cfg = yaml.safe_load((tmp_path / "insightflow.yaml").read_text())["insightflow"]
    assert cfg["profile"] == "zero_cost" and cfg["models"]["default_provider"] == "none"
    assert cfg["connectors"] == [{"id": "main", "kind": "sqlite", "dsn": "data.sqlite"}]
    sqlite3.connect(tmp_path / "data.sqlite").close()
    assert main(["doctor", "--zero-cost", "--config", str(tmp_path / "insightflow.yaml")]) == 0
    assert "zero-cost: PASS" in capsys.readouterr().out
    with InsightFlow.from_config(tmp_path / "insightflow.yaml") as client:
        client.open()
    cfg_path = str(tmp_path / "insightflow.yaml")
    assert main(["lint", "--config", cfg_path, *GOV]) == 0
    assert "0 metrics" in capsys.readouterr().out


def test_init_never_overwrites_without_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["init", "--dir", str(tmp_path)]) == 0
    (tmp_path / "policy.yaml").write_text("# mine\n")
    assert main(["init", "--dir", str(tmp_path)]) == 1
    assert "refusing to overwrite" in capsys.readouterr().err
    assert (tmp_path / "policy.yaml").read_text() == "# mine\n"
    assert main(["init", "--dir", str(tmp_path), "--force", "--mode", "sidecar"]) == 0
    assert "mode: sidecar" in (tmp_path / "insightflow.yaml").read_text()


@pytest.mark.parametrize("bad", [["--source-id", "Bad-Id"], ["--dsn", 'x"y']])
def test_init_validates_its_inputs(tmp_path: Path, bad: list[str]) -> None:
    assert main(["init", "--dir", str(tmp_path), *bad]) == 1
    assert not (tmp_path / "insightflow.yaml").exists()


def test_init_default_dsn_is_an_env_reference(tmp_path: Path) -> None:
    assert main(["init", "--dir", str(tmp_path)]) == 0
    assert 'dsn: "env:IF_DB_DSN"' in (tmp_path / "insightflow.yaml").read_text()


@pytest.fixture(scope="module")
def fixture_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from insightflow.packs import load_pack

    d = tmp_path_factory.mktemp("rst_fixture")
    return load_pack("rst").generate(seed=42, size="tiny").write_sqlite(d / "rst.sqlite")  # type: ignore[no-any-return]


def _project(tmp_path: Path, db: Path) -> str:
    assert main(["init", "--dir", str(tmp_path), "--dsn", str(db), "--source-id", "pos"]) == 0
    cfg = str(tmp_path / "insightflow.yaml")
    assert main(["discover", "--config", cfg, "--source", "pos", *GOV]) == 0
    return cfg


def _suggest(cfg: str, out: Path, *extra: str) -> int:
    return main(["suggest", "--config", cfg, "--source", "pos", "--pack", "rst", "--out", str(out), "--force", *GOV, *extra])  # fmt: skip


def test_suggest_maps_every_pack_metric_onto_the_pack_schema(
    tmp_path: Path, fixture_db: Path, capsys: Any
) -> None:
    cfg = _project(tmp_path, fixture_db)
    out = tmp_path / "semantic" / "model.yaml"
    assert _suggest(cfg, out) == 0
    text = capsys.readouterr().out
    doc = yaml.safe_load(out.read_text())
    pack_doc = yaml.safe_load(
        (Path(__file__).resolve().parents[3] / "src/insightflow/packs/rst/model.yaml").read_text()
    )
    assert {m["id"] for m in doc["metrics"]} == {m["id"] for m in pack_doc["metrics"]}
    assert all(m["certified"] is False for m in doc["metrics"])
    assert f"metrics: {len(pack_doc['metrics'])} mapped, 0 dropped" in text
    assert "lint: 0 errors" in text
    assert main(["lint", "--config", cfg, "--source", "pos", *GOV]) == 0


def test_suggest_with_a_renamed_schema_needs_the_mapping(
    tmp_path: Path, fixture_db: Path, capsys: Any
) -> None:
    db = tmp_path / "renamed.sqlite"
    shutil.copy(fixture_db, db)
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE bills RENAME TO invoices")
    con.execute("ALTER TABLE invoices RENAME COLUMN sub_total TO subtotal")
    con.commit()
    con.close()
    cfg = _project(tmp_path, db)
    out = tmp_path / "semantic" / "model.yaml"
    assert _suggest(cfg, out) in (0, 1)
    text = capsys.readouterr().out
    assert "dropped net_sales: entity bills not mapped (table bills not found)" in text
    kept = {m["id"] for m in yaml.safe_load(out.read_text())["metrics"]}
    assert "net_sales" not in kept and "aov" not in kept  # aov is a ratio over net_sales
    mapping = tmp_path / "map.yaml"
    mapping.write_text(
        yaml.safe_dump(
            {"tables": {"bills": "invoices"}, "columns": {"bills.sub_total": "subtotal"}}
        )
    )
    assert _suggest(cfg, out, "--map", str(mapping)) == 0
    text = capsys.readouterr().out
    doc = yaml.safe_load(out.read_text())
    net = next(m for m in doc["metrics"] if m["id"] == "net_sales")
    assert net["expression"] == "bills.subtotal - bills.discount_amount"  # entity id kept
    assert next(e for e in doc["entities"] if e["id"] == "bills")["table"] == "invoices"
    assert "lint: 0 errors" in text and "dropped net_sales" not in text


def test_suggest_drops_a_dimension_whose_column_is_missing(
    tmp_path: Path, fixture_db: Path, capsys: Any
) -> None:
    db = tmp_path / "nodaypart.sqlite"
    shutil.copy(fixture_db, db)
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE bills DROP COLUMN daypart")
    con.commit()
    con.close()
    cfg = _project(tmp_path, db)
    out = tmp_path / "semantic" / "model.yaml"
    assert _suggest(cfg, out) == 0
    text = capsys.readouterr().out
    assert "dropped daypart: column bills.daypart not found" in text
    assert "daypart" not in {d["id"] for d in yaml.safe_load(out.read_text())["dimensions"]}


def test_fixture_golden_tests_certify_on_the_fixture_only(
    tmp_path: Path, fixture_db: Path, capsys: Any
) -> None:
    cfg = _project(tmp_path, fixture_db)
    out = tmp_path / "semantic" / "model.yaml"
    assert _suggest(cfg, out, "--golden-from-fixture", "42") == 0
    capsys.readouterr()
    assert (
        main(["metric-test", "--config", cfg, "--source", "pos", "--metric", "net_sales", *GOV])
        == 0
    )
    assert "golden tests, 0 failed" in capsys.readouterr().out
    assert main(["certify", "--config", cfg, "--metric", "net_sales", *GOV]) == 0
    # The same expectations against other data fail, so they cannot certify by accident.
    other = tmp_path / "other"
    other.mkdir()
    from insightflow.packs import load_pack

    db2 = load_pack("rst").generate(seed=7, size="tiny").write_sqlite(other / "rst7.sqlite")
    cfg2 = _project(other, db2)
    assert _suggest(cfg2, other / "semantic" / "model.yaml", "--golden-from-fixture", "42") == 0
    capsys.readouterr()
    assert (
        main(["metric-test", "--config", cfg2, "--source", "pos", "--metric", "net_sales", *GOV])
        == 1
    )


def test_init_defaults_india_to_an_april_fiscal_year(tmp_path: Path) -> None:
    """NF-04: India tenants default to April-March; others to the calendar year. EV-06 dir."""
    import yaml as _yaml

    from insightflow.cli.scaffold import init_project
    from insightflow.semantic import load_model_text

    for locale, fy, tz in (
        ("en-IN", "04-01", "Asia/Kolkata"),
        ("hi-IN", "04-01", "Asia/Kolkata"),
        ("en-US", "01-01", "UTC"),
    ):
        d = tmp_path / locale
        init_project(d, dsn="./data", kind="files", locale=locale)
        model = load_model_text((d / "semantic" / "model.yaml").read_text())
        cal = model.model.calendar(None)
        assert (cal.fiscal_year_start, cal.timezone) == (fy, tz), locale
        assert (
            (d / "insightflow" / "eval" / "README.md")
            .read_text()
            .startswith("# Private evaluation cases")
        )
        assert (
            _yaml.safe_load((d / "insightflow.yaml").read_text())["insightflow"]["connectors"][0][
                "kind"
            ]
            == "files"
        )


def test_init_keeps_backslashes_in_the_dsn(tmp_path: Path) -> None:
    import yaml

    for dsn in (r"C:\data\exports", r"postgresql://u:p\ass@h/db", r"\n\t\e"):
        assert (
            main(["init", "--dir", str(tmp_path), "--force", "--kind", "files", "--dsn", dsn]) == 0
        )
        cfg = yaml.safe_load((tmp_path / "insightflow.yaml").read_text())
        assert cfg["insightflow"]["connectors"][0]["dsn"] == dsn
