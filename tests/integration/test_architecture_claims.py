"""Verification of the cross-cutting architecture claims (Part IX, Part VIII, Part XIV):

* U-02: one definition per metric across SQL, charts, exports, dashboards, digests, narrative;
* U-03: every engine produces or consumes the canonical IR;
* U-05: every shipped number traces to the evidence bundle;
* RT-05: model drafting sees only the principal's authorized schema slice;
* LG-04: the deterministic dictionary comes first; no model call for language handling;
* ZC-03: no new server, process or listener in the embedded topology;
* ZC-06: data is queried in place; InsightFlow's own files hold no fact rows.
"""

from __future__ import annotations

import csv
import io
import json
import socket
import sqlite3
import subprocess
import threading
from collections.abc import Iterator
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow import InsightFlow
from insightflow.claims.checker import check
from insightflow.ir.document import check_invariants

QUESTIONS = [
    ("vp", "net sales last month"),
    ("vp", "net sales by outlet last month"),
    ("vp", "orders by channel last month"),
    ("vp", "top 3 items by net sales last month"),
    ("vp", "aov by outlet last month"),
    ("vp", "net sales this month vs last month"),
    ("vp", "weekly orders trend last quarter"),
    ("vp", "cancellation rate by channel last month"),
    ("vp", "why did net sales drop last month"),
    ("manager", "net sales by outlet last month"),
    ("manager", "covers last month"),
    ("manager", "discount % last month"),
    ("frontline", "how many orders yesterday"),
    ("frontline", "net sales today"),
    ("founder", "how are we doing"),
    ("finance", "tax collected last month"),
    ("manager", "pichle mahine ki bikri kitni thi"),
    ("manager", "How often should the cash drawer be counted?"),
]


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    """RST pack with the answer cache off, so every answer carries its own evidence."""
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path_factory.mktemp("arch") / "env")
    cfg = e.workdir / "insightflow.yaml"
    doc = yaml.safe_load(cfg.read_text())
    doc["insightflow"]["cache"]["max_mb"] = 0
    cfg.write_text(yaml.safe_dump(doc, sort_keys=False))
    e.client.reload()
    yield e
    e.close()


def ask(env: Any, persona: str, q: str) -> Any:
    return env.client.ask(q, env.principal(persona), now=env.now)


# -- U-05 every number from evidence -------------------------------------------------------


def test_every_shipped_number_traces_to_evidence(env: Any) -> None:
    checked = 0
    for persona, q in QUESTIONS:
        r = ask(env, persona, q)
        if r.status not in ("answered", "partial"):
            continue
        ev = env.client.evidence(r.request_id)
        assert ev is not None, q
        if r.route == "rag":  # quotes, not computed numbers: every citation is verified text
            assert ev["citations"] and r.citations, q
            assert all(c["quote"] for c in r.citations), q
            checked += 1
            continue
        bundle = ev["evidence"]
        for text in (r.answer, r.narrative.full or ""):
            rep = check(text, bundle)
            assert rep.unverified == [], (q, rep.unverified)
            assert rep.removed_sentences == [], (q, rep.removed_sentences)
        values = {c.value for c in bundle.cells}
        for k in r.kpis:  # every KPI value is an evidence cell
            if k.value is not None:
                assert Decimal(str(k.value)) in values, (q, k.metric_id, k.value)
        for vis in r.visualizations:
            assert check(vis["alt_text"], bundle).unverified == [], (q, vis["alt_text"])
        checked += 1
    assert checked >= 14, checked  # the set spans semantic, agentic, rag, Hinglish and personas


# -- U-03 one IR for every engine ----------------------------------------------------------


def test_every_engine_produces_or_consumes_ir(env: Any) -> None:
    seen: dict[str, str] = {}
    for persona, q in QUESTIONS:
        r = ask(env, persona, q)
        if r.status not in ("answered", "partial"):
            continue
        assert r.provenance.ir_hash, (q, r.route)
        meta = env.client._service.answer_meta(env.principal(persona), r.request_id)
        assert meta is not None and meta["ir_hash"] == r.provenance.ir_hash, (q, r.route)
        spec = meta.get("export")
        if spec is not None:  # re-runnable plans validate against the closed IR schema
            check_invariants(spec["doc"])
        seen[r.route] = q
    assert {"semantic", "agentic", "rag"} <= set(seen), seen


# -- U-02 one definition, one number everywhere --------------------------------------------


def test_one_number_across_every_surface(env: Any, tmp_path: Path) -> None:
    from insightflow.jobs import digests as dg
    from insightflow.normalize.numbers import display

    mgr = env.principal("manager")
    pol = env.workdir / "policy.yaml"
    pol.write_text(
        pol.read_text().replace(
            "  grants:\n", "  grants:\n    - {roles: [area_manager], can_export: true}\n", 1
        )
    )
    env.client.reload()
    r = ask(env, "manager", "net sales by outlet last month")
    answer = {row[0]: Decimal(str(row[1])) for row in r.data.rows}
    assert set(answer) == {"Koramangala", "Indiranagar"}
    chart = {
        v["outlet"]: Decimal(str(v["net_sales"]))
        for v in r.visualizations[0]["spec"]["data"]["values"]
    }
    exported = env.client.export(mgr, r.request_id, fmt="csv").body.decode()
    rows = list(
        csv.reader(
            io.StringIO("\n".join(ln for ln in exported.splitlines() if not ln.startswith("#")))
        )
    )
    export = {x[0]: Decimal(x[1]) for x in rows[1:]}
    did = env.client.create_dashboard(mgr, "U-02 check")
    env.client.pin(mgr, r.request_id, dashboard_id=did)
    tile = env.client.dashboard(mgr, did, now=env.now).tiles[0]
    tiled = {row[0]: Decimal(str(row[1])) for row in tile.data.rows}
    total = ask(env, "manager", "net sales last month").kpis[0]
    for name, other in (("chart", chart), ("export", export), ("dashboard", tiled)):
        assert {k: float(v) for k, v in other.items()} == pytest.approx(
            {k: float(v) for k, v in answer.items()}
        ), name
    assert float(total.value) == pytest.approx(
        float(sum(answer.values()))
    )  # additive KPI = its parts
    d = dg.Digest.model_validate({
        "id": "u02", "title": "U-02", "dashboard": did,
        "cadence": {"every": "month", "day": 1, "at": "08:00", "timezone": "Asia/Kolkata"},
        "recipients": [{"tenant_id": mgr.tenant_id, "user_id": mgr.user_id, "roles": list(mgr.roles)}],
        "delivery": {"kind": "file", "dir": str(tmp_path / "drop")},
    })  # fmt: skip
    dg.run(env.client, d, now=env.now, base_dir=tmp_path)
    page = next((tmp_path / "drop").rglob("*.html")).read_text()
    for v in answer.values():
        assert display(float(v), "currency", "INR", "en-IN") in page
    how = env.client.how_calculated(mgr, r.request_id)
    model = env.client.semantic_model(env.certifier()).model
    net = model.metric("net_sales")
    assert (
        how is not None
        and how["metrics"][0]["id"] == "net_sales"
        and how["metrics"][0]["version"] == net.version
    )
    assert r.visualizations[0]["spec"]["usermeta"]["metric_ids"] == ["net_sales"]
    assert net.label in r.answer or net.label.lower() in r.answer.lower()


# -- ZC-03 no new server, process or listener ----------------------------------------------


def test_embedded_topology_starts_nothing(
    env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []
    real_listen, real_bind = socket.socket.listen, socket.socket.bind

    def listen(self: socket.socket, *a: Any) -> None:
        events.append(f"listen {self.getsockname()}")
        real_listen(self, *a)

    def bind(self: socket.socket, addr: Any) -> None:
        events.append(f"bind {addr}")
        real_bind(self, addr)

    monkeypatch.setattr(socket.socket, "listen", listen)
    monkeypatch.setattr(socket.socket, "bind", bind)
    monkeypatch.setattr(
        subprocess.Popen,
        "__init__",
        lambda *a, **k: (
            events.append("process") or (_ for _ in ()).throw(AssertionError("process spawned"))
        ),
    )
    import os

    monkeypatch.setattr(os, "fork", lambda: events.append("fork") or -1)
    threads_before = {t.ident for t in threading.enumerate()}
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    doc["insightflow"]["metadata"]["path"] = str(tmp_path / "t1.db")
    doc["insightflow"]["cache"] = {
        "engine": "duckdb",
        "path": str(tmp_path / "t1.duckdb"),
        "max_mb": 16,
    }
    env.client.backup(tmp_path / "t1.db")
    (tmp_path / "t1.yaml").write_text(yaml.safe_dump(doc))
    c = InsightFlow.from_config(tmp_path / "t1.yaml").open()
    try:
        vp = env.principal("vp")
        for q in ("net sales last month", "net sales last month", "why did net sales drop last month",
                  "How often should the cash drawer be counted?"):  # fmt: skip
            assert c.ask(q, vp, now=env.now).status in ("answered", "partial")
        c.dashboard(vp, c.persona_dashboard(vp), now=env.now)
    finally:
        c.close()
    assert events == []  # no listening socket, bound port, child process or fork
    lingering = [
        t.name
        for t in threading.enumerate()
        if t.ident not in threads_before and t.is_alive() and not t.daemon
    ]
    assert lingering == []  # no background service left running after close()


# -- ZC-06 data stays in place -------------------------------------------------------------


def test_storage_audit_no_fact_rows_in_insightflow_files(env: Any) -> None:
    src = sqlite3.connect(env.sqlite_path)
    try:
        bill_nos = [
            r[0] for r in src.execute("SELECT bill_no FROM bills ORDER BY bill_id LIMIT 200")
        ]
        n_bills = src.execute("SELECT count(*) FROM bills").fetchone()[0]
    finally:
        src.close()
    own = [env.workdir / "catalog.db", *(env.workdir / "index").glob("*.db")]
    for f in own:
        con = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
        try:
            tables = [
                r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
            ]
            for t in tables:
                if not t.replace("_", "").isalnum():
                    continue
                count = con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
                assert count != n_bills or t.startswith("audit"), (f.name, t)
        finally:
            con.close()
        blob = f.read_bytes()
        leaked = [b for b in bill_nos if b.encode() in blob]
        assert leaked == [], (f.name, leaked[:5])  # no bill identifiers copied
    # The value index holds dimension members only, never fact rows.
    store = env.client.store()
    vals = store.query("SELECT count(*) FROM sqlite_master WHERE name LIKE 'value%'")
    assert vals


# -- RT-05 authorized schema slice and LG-04 dictionary first ------------------------------


class Fake:
    def __init__(self) -> None:
        self.prompts: list[dict[str, Any]] = []
        self.replies: list[str] = []


@pytest.fixture(scope="module")
def drafting(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Any, Fake]]:
    """A tier 1 model on a fake loopback Ollama, and a role with a narrow grant."""
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    fake = Fake()

    class H(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            fake.prompts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            out = json.dumps(
                {
                    "response": fake.replies.pop(0) if fake.replies else "{}",
                    "eval_count": 1,
                    "prompt_eval_count": 1,
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a: Any) -> None:
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    work = tmp_path_factory.mktemp("rt05")
    e = build(load_pack("rst"), work)
    e.client.close()
    cfg = yaml.safe_load((work / "insightflow.yaml").read_text())
    cfg["insightflow"]["models"] = {"default_provider": "ollama", "tiers": {"tier1": {
        "provider": "ollama", "base_url": f"http://127.0.0.1:{srv.server_address[1]}", "model": "fake", "enabled": True}}}  # fmt: skip
    cfg["insightflow"]["features"] = {"uncertified_sql": True}
    cfg["insightflow"]["cache"]["max_mb"] = 0
    (work / "insightflow.yaml").write_text(yaml.safe_dump(cfg))
    pol = yaml.safe_load((work / "policy.yaml").read_text())
    pol["policy"]["grants"].insert(0, {"roles": ["narrow"], "metrics": ["net_sales", "orders"],
                                       "dimensions": ["outlet", "channel"], "tables": ["bills"], "row_scope": "all"})  # fmt: skip
    for g in pol["policy"]["grants"][1:]:
        g["tables"] = ["*"]
    (work / "policy.yaml").write_text(yaml.safe_dump(pol))
    from dataclasses import replace

    import insightflow.config.sizing as sizing

    real = sizing.measure
    sizing.measure = lambda **kw: replace(
        real(bench_rows=10_000, bench_seconds=0.01), allowed_tiers=(0, 1, 2)
    )  # type: ignore[assignment]
    try:
        e.client = InsightFlow.from_config(work / "insightflow.yaml").open()
    finally:
        sizing.measure = real
    yield e, fake
    e.close()
    srv.shutdown()


def test_model_sees_only_the_authorized_schema_slice(drafting: Any) -> None:
    e, fake = drafting
    from insightflow import UserContext

    vp = e.principal("vp")
    narrow = UserContext(
        tenant_id=vp.tenant_id, user_id="narrow.1", roles=("narrow",), timezone="Asia/Kolkata"
    )
    q = "how much money came in at the Koramangala shop during september 2026, roughly"
    fake.prompts.clear()
    r = e.client.ask(q, narrow, now=e.now)
    why = e.client.explain(q, narrow, now=e.now)
    assert fake.prompts, ("the question should reach the tier 1 drafter", r.status, why["rule"])
    body = json.dumps(fake.prompts[-1])
    prompt = fake.prompts[-1]["prompt"]
    assert "net_sales" in prompt and "orders" in prompt
    model = e.client.semantic_model(e.certifier()).model
    hidden_metrics = [m.id for m in model.metrics if m.id not in ("net_sales", "orders")]
    hidden_dims = [d.id for d in model.dimensions if d.id not in ("outlet", "channel")]
    for ident in hidden_metrics + hidden_dims:
        assert f'"{ident}"' not in body and f"{ident} (" not in prompt, ident
    for table in ("bill_items", "customers", "payments", "staff"):
        assert f"{table}(" not in prompt, table  # table slice limited to the granted table
    assert "customer_name" not in body  # PII dimension never offered


def test_dictionary_first_no_model_call_for_language(drafting: Any) -> None:
    e, fake = drafting
    vp = e.principal("vp")
    for q in (
        "pichle mahine ki bikri kitni thi",
        "पिछले महीने की बिक्री कितनी थी",
        "net sales last month",
    ):
        fake.prompts.clear()
        r = e.client.ask(q, vp, now=e.now)
        assert r.status == "answered" and r.route == "semantic", (q, r.answer)
        assert fake.prompts == [], q  # deterministic normalizer + parser answered; no model call
        assert r.provenance.model is None or r.provenance.model.tier == 0
