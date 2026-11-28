"""Browser-only profile extracts (IF-SYS-116-V01/V03/V04, SEC2-12), server side."""

from __future__ import annotations

import base64
import json
import os
import re
import stat
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest

from insightflow.browser import extract as ex
from insightflow.cli.main import main

pytest.importorskip("cryptography")
QUESTIONS = [
    "net sales last month",
    "net sales by outlet last month",
    "orders by channel last month",
    "top 3 items by net sales last month",
    "covers last month",
    "why did net sales drop last month",
]


@pytest.fixture(scope="module")
def setup(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[Any, Path, Path, dict[str, Path]]]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    root = tmp_path_factory.mktemp("extract")
    env = build(load_pack("rst"), root / "env")
    priv, pub = ex.generate_keypair(root / "keys")
    outs = {}
    for persona in ("frontline", "manager", "vp"):
        out = root / persona
        ex.build(env.client, env.principal(persona), source_id="pos_duck", out_dir=out, private_key_pem=priv.read_bytes(), questions=QUESTIONS, now=env.now)  # fmt: skip
        outs[persona] = out
    yield env, priv, pub, outs
    env.close()


def manifest(out: Path) -> dict[str, Any]:
    return json.loads((out / "manifest.json").read_bytes())


def run(out: Path, sql: str) -> list[tuple[Any, ...]]:
    con = duckdb.connect()
    for f in manifest(out)["files"]:
        con.execute(ex.view_sql(f, str(out / f["name"])))
    return con.execute(sql).fetchall()


def test_signature_and_expiry(setup: Any) -> None:
    _env, _priv, pub, outs = setup
    jwk = json.loads(pub.read_text())
    out = outs["manager"]
    body = (out / "manifest.json").read_bytes()
    sig = (out / "manifest.sig").read_text().strip()
    with pytest.raises(ex.ExtractError) as e:  # built "now" = fixture date, so already expired
        ex.verify(body, sig, jwk)
    assert e.value.code in ("IF-EXTRACT-EXPIRED",)
    tampered = body.replace(b'"mgr.south"', b'"vp.ops"')
    with pytest.raises(ex.ExtractError) as e:
        ex.verify(tampered, sig, jwk)
    assert e.value.code == "IF-EXTRACT-SIGNATURE"
    _p2, pub2 = ex.generate_keypair(out.parent / "other-keys")
    with pytest.raises(ex.ExtractError) as e:
        ex.verify(body, sig, json.loads(pub2.read_text()))
    assert e.value.code == "IF-EXTRACT-SIGNATURE"


def test_fresh_extract_verifies(setup: Any, tmp_path: Path) -> None:
    env, priv, pub, _outs = setup
    out = tmp_path / "fresh"
    ex.build(env.client, env.principal("vp"), source_id="pos_duck", out_dir=out, private_key_pem=priv.read_bytes(), questions=QUESTIONS[:1], ttl=timedelta(hours=1))  # fmt: skip
    doc = ex.verify(
        (out / "manifest.json").read_bytes(),
        (out / "manifest.sig").read_text().strip(),
        json.loads(pub.read_text()),
    )
    assert doc["format"] == "insightflow-extract/1" and doc["user_id"] == "vp.ops"


def test_rows_are_filtered_before_they_leave_the_server(setup: Any) -> None:
    _env, _p, _k, outs = setup
    scope = {"frontline": {1}, "manager": {1, 2}, "vp": {1, 2, 3, 4, 5}}
    for persona, out in outs.items():
        assert {r[0] for r in run(out, "SELECT DISTINCT outlet_id FROM bills")} == scope[persona], (
            persona
        )
        assert {r[0] for r in run(out, "SELECT outlet_id FROM outlets")} == scope[persona], persona
        # bill lines only for in-scope bills; lookup rows only those referenced
        assert run(
            out, "SELECT count(*) FROM bill_items WHERE bill_id NOT IN (SELECT bill_id FROM bills)"
        ) == [(0,)]
        assert run(
            out, "SELECT count(*) FROM items WHERE item_id NOT IN (SELECT item_id FROM bill_items)"
        ) == [(0,)]
    counts = {p: run(o, "SELECT count(*) FROM bills")[0][0] for p, o in outs.items()}
    assert counts["frontline"] < counts["manager"] < counts["vp"]


def test_only_needed_columns_and_no_personal_data(setup: Any) -> None:
    _env, _p, _k, outs = setup
    for out in outs.values():
        tables = {f["table"] for f in manifest(out)["files"]}
        assert "customers" not in tables
        cols = {
            c["name"] for f in manifest(out)["files"] if f["table"] == "bills" for c in f["columns"]
        }
        assert "customer_id" not in cols and "customer_name" not in cols
        assert {"outlet_id", "sub_total", "discount_amount", "settled_at"} <= cols


def test_extract_queries_reproduce_server_answers(setup: Any) -> None:
    env, _p, _k, outs = setup
    checked = 0
    for persona, out in outs.items():
        m = manifest(out)
        assert [s["question"] for s in m["skipped"]] == ["why did net sales drop last month"]
        for q in m["queries"]:
            rows = run(out, q["sql"])
            keep = [i for i, c in enumerate(q["columns"]) if c["role"] != "dimension_key"]
            browser = [tuple(r[i] for i in keep) for r in rows]
            server = [
                tuple(r)
                for r in env.client.ask(
                    q["question"], env.principal(persona), now=env.now
                ).data.rows
            ]
            assert len(browser) == len(server), (persona, q["question"])
            for b, s in zip(browser, server, strict=True):
                for x, y in zip(b, s, strict=True):
                    if isinstance(x, int | float | Decimal) and not isinstance(x, bool):
                        assert abs(float(x) - float(y)) < 1e-6, (persona, q["question"], b, s)
                    else:
                        assert x == y, (persona, q["question"], b, s)
            checked += 1
    assert checked == 15  # 5 compiled questions x 3 principals


def test_size_cap_refuses_gracefully(setup: Any, tmp_path: Path) -> None:
    env, priv, _pub, _outs = setup
    with pytest.raises(ex.ExtractError) as e:
        ex.build(env.client, env.principal("vp"), source_id="pos_duck", out_dir=tmp_path / "big", private_key_pem=priv.read_bytes(), questions=QUESTIONS, max_bytes=4096)  # fmt: skip
    assert e.value.code == "IF-EXTRACT-TOO-LARGE"
    assert not list((tmp_path / "big").glob("*.csv"))


def test_source_must_be_duckdb(setup: Any, tmp_path: Path) -> None:
    env, priv, _pub, _outs = setup
    with pytest.raises(ex.ExtractError, match="DuckDB source"):
        ex.build(
            env.client,
            env.principal("vp"),
            source_id="pos",
            out_dir=tmp_path,
            private_key_pem=priv.read_bytes(),
        )


SECRET_PATTERNS = [
    re.compile(rb"PRIVATE KEY"),
    re.compile(rb"IF_SIDECAR_SECRET|IF_DB_DSN|password|passwd|secret", re.I),
    re.compile(rb"postgres(ql)?://|mysql://|\.sqlite\b|\.duckdb\b|catalog\.db"),
    re.compile(rb"/Users/|/home/|/private/|C:\\\\"),
]


def test_no_secrets_or_server_paths_in_the_extract(setup: Any) -> None:
    _env, priv, _pub, outs = setup
    assert stat.S_IMODE(os.stat(priv).st_mode) == 0o600
    for out in outs.values():
        for f in out.iterdir():
            data = f.read_bytes()
            for pat in SECRET_PATTERNS:
                assert not pat.search(data), (f.name, pat.pattern)
        assert base64.b64decode((out / "manifest.sig").read_text().strip())  # signature, not a key


def test_cli_keygen_and_build(
    setup: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import yaml

    env, _priv, _pub, _outs = setup
    assert main(["extract", "keygen", "--out", str(tmp_path / "k")]) == 0
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    doc["insightflow"]["cache"]["path"] = str(tmp_path / "c.duckdb")
    cfg = tmp_path / "insightflow.yaml"
    cfg.write_text(yaml.safe_dump(doc))
    p = env.pack.meta["principals"]["manager"]
    args = ["extract", "build", "--config", str(cfg), "--source", "pos_duck", "--key", str(tmp_path / "k" / "extract-signing.pem"), "--out", str(tmp_path / "x"), "--tenant", env.certifier().tenant_id, "--user", p["user"], "--now", env.now.isoformat()]  # fmt: skip
    for r in p["roles"]:
        args += ["--role", r]
    assert (
        main([*args, "--question", "net sales last month", "--question", "why did net sales drop"])
        == 0
    )
    out = capsys.readouterr().out
    assert "extract for mgr.south: 1 questions" in out and "skipped 'why did net sales drop'" in out
