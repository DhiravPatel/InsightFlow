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
    """Each engine's plan is re-parsed from its serialized form (closed schema), its hash is
    recomputed independently, and for retrieval the plan matches what was retrieved."""
    from insightflow.ir.document import ir_hash, parse_document
    from insightflow.ir.nodes import Retrieve

    seen: dict[str, str] = {}
    for persona, q in QUESTIONS:
        r = ask(env, persona, q)
        if r.status not in ("answered", "partial"):
            continue
        assert r.provenance.ir_hash, (q, r.route)
        meta = env.client._service.answer_meta(env.principal(persona), r.request_id)
        assert meta is not None and meta["ir_document"] is not None, (q, r.route)
        doc = parse_document(json.dumps(meta["ir_document"]))  # a fresh object from data
        check_invariants(doc)
        assert ir_hash(doc) == r.provenance.ir_hash == meta["ir_hash"], (q, r.route)
        nodes = list(doc.nodes.values())
        if r.route == "rag":
            (node,) = [n for n in nodes if isinstance(n, Retrieve)]
            cited = {c["collection"] for c in r.citations}
            assert cited and cited <= set(node.collections), (q, cited, node.collections)
            # The search ran on the node's text (the normalized question), not on a copy.
            assert "cash drawer" in node.query_text, node.query_text
        else:
            asked = {m for n in nodes for m in getattr(n, "metrics", ())} | {
                n.metric for n in nodes if isinstance(getattr(n, "metric", None), str)
            }  # MetricQuery.metrics, Decompose / Forecast .metric
            assert set(meta["metric_ids"]) <= asked and asked, (q, r.route, asked)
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
    paisa = Decimal("0.01")

    def exact(m: dict[str, Decimal]) -> dict[str, Decimal]:
        return {k: v.quantize(paisa) for k, v in m.items()}

    for name, other in (("chart", chart), ("export", export), ("dashboard", tiled)):
        assert exact(other) == exact(answer), name  # to the paisa: no tolerance
    # additive KPI = its parts, to the paisa
    assert Decimal(str(total.value)).quantize(paisa) == sum(answer.values()).quantize(paisa)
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
    import _posixsubprocess
    import multiprocessing.process
    import os

    def spawned(kind: str) -> Any:
        def deny(*_a: Any, **_k: Any) -> Any:
            events.append(kind)
            raise AssertionError(f"{kind} attempted")

        return deny

    monkeypatch.setattr(os, "fork", lambda: events.append("fork") or -1)
    for name in ("posix_spawn", "posix_spawnp", "system", "forkpty"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, spawned(name))
    # multiprocessing spawn/forkserver start children through _posixsubprocess.fork_exec.
    monkeypatch.setattr(_posixsubprocess, "fork_exec", spawned("fork_exec"))
    monkeypatch.setattr(multiprocessing.process.BaseProcess, "start", spawned("multiprocessing"))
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
    import time

    deadline = time.monotonic() + 3.0  # cancelled timers need a moment to exit
    while True:
        lingering = [  # daemon threads count too: a service on a daemon thread is a service
            t.name for t in threading.enumerate() if t.ident not in threads_before and t.is_alive()
        ]
        if not lingering or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert lingering == []  # no background service left running after close()


# -- ZC-06 data stays in place -------------------------------------------------------------


def _cells(con: Any, tables: list[str]) -> Iterator[str]:
    for t in tables:
        for row in con.execute(f'SELECT * FROM "{t}"').fetchall():
            for v in row:
                if v is not None:
                    yield v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)


def test_storage_audit_no_fact_rows_in_insightflow_files(env: Any, tmp_path: Path) -> None:
    """Reads InsightFlow's own stores *logically* (SQLite through its WAL, DuckDB through a
    copy), so content still in a write-ahead log is audited too."""
    import shutil

    import duckdb

    src = sqlite3.connect(env.sqlite_path)
    try:
        bill_nos = {r[0] for r in src.execute("SELECT bill_no FROM bills")}
        n_bills = src.execute("SELECT count(*) FROM bills").fetchone()[0]
        outlet_names = {r[0] for r in src.execute("SELECT outlet_name FROM outlets")}
    finally:
        src.close()
    ask(env, "vp", "net sales by outlet last month")  # the stores hold real content now
    own = [env.workdir / "catalog.db", *(env.workdir / "index").glob("*.db")]
    assert (env.workdir / "catalog.db").exists() and len(own) >= 2
    scanned = 0
    for f in own:
        con = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
        try:
            tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
                      if r[0].replace("_", "").isalnum()]  # fmt: skip
            for t in tables:
                count = con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
                assert count < n_bills or t.startswith("audit"), (f.name, t, count)
            cells = list(_cells(con, tables))
        finally:
            con.close()
        scanned += len(cells)
        leaked = sorted({c for c in cells if c in bill_nos})
        assert leaked == [], (f.name, leaked[:5])  # no bill identifier copied, WAL included
    assert scanned > 1000  # the scan saw the real content, not a 4 KB header
    for f in (env.workdir / ".insightflow").glob("*.duckdb"):
        copy = tmp_path / f.name
        shutil.copy(f, copy)
        if f.with_suffix(".duckdb.wal").exists():
            shutil.copy(f.with_suffix(".duckdb.wal"), copy.with_suffix(".duckdb.wal"))
        dcon = duckdb.connect(str(copy), read_only=True)
        try:
            names = [
                r[0]
                for r in dcon.execute("SELECT table_name FROM information_schema.tables").fetchall()
            ]
            assert not {c for c in _cells(dcon, names) if c in bill_nos}, f.name
        finally:
            dcon.close()
    # The value index holds dimension members only, never fact rows.
    store = env.client.store()
    tenant = env.certifier().tenant_id
    members = store.query(
        "SELECT dimension, original FROM value_index_meta WHERE tenant_id = ?", (tenant,)
    )
    assert members, "the value index was built"
    originals = {str(o) for _d, o in members}
    assert not originals & bill_nos
    assert len(members) < n_bills / 2
    assert {str(o) for d, o in members if d == "outlet"} == outlet_names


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
    # Granted the PII dimension and its table: the PII filters themselves must hold.
    pol["policy"]["grants"].insert(1, {"roles": ["pii_reader"], "metrics": ["net_sales"],
                                       "dimensions": ["outlet", "customer_name"],
                                       "tables": ["bills", "customers"], "row_scope": "all"})  # fmt: skip
    for g in pol["policy"]["grants"][2:]:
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
    assert "customer_name" not in body  # not granted here; see the PII grant below
    # A role *granted* the PII dimension and the customers table: the table is in the slice,
    # but neither the PII dimension nor the PII column is ever shown to a model.
    pii = UserContext(
        tenant_id=vp.tenant_id, user_id="pii.1", roles=("pii_reader",), timezone="Asia/Kolkata"
    )
    fake.prompts.clear()
    e.client.ask(q, pii, now=e.now)
    assert fake.prompts, "the question should reach the tier 1 drafter"
    body = json.dumps(fake.prompts[-1])
    prompt = fake.prompts[-1]["prompt"]
    assert "customers(" in prompt  # the granted table is offered ...
    i = body.find("customer_name")
    assert i < 0, body[max(0, i - 300) : i + 100]  # ... without its PII column or dimension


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
