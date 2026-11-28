"""Dashboards (DB-01, DB-02, IF-SYS-044), peer benchmarks (OH-05) and cache warm-up
(IF-SYS-112-V04) on the RST pack."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow import InsightFlow, UserContext
from insightflow.api.peers import bucket
from insightflow.errors import AuthError, RequestError

PUBLISH = ("- id: net_sales\n", "- id: net_sales\n  peer_benchmark: anonymized\n")


class Published:
    """The RST pack with net_sales published for anonymized peer benchmarks."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def model_with_golden_tests(self, ds: Any) -> str:
        return self._inner.model_with_golden_tests(ds).replace(*PUBLISH, 1)


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(Published(load_pack("rst")), tmp_path_factory.mktemp("dash") / "env")
    yield e
    e.close()


def ask(env: Any, persona: str, q: str) -> Any:
    return env.client.ask(q, env.principal(persona), now=env.now)


OUTLETS = {"Koramangala", "Indiranagar", "Bandra", "Powai", "Baner"}


# -- DB-01 pinned tiles --------------------------------------------------------------------


def test_tiles_store_ir_and_rerun_under_each_viewers_policy(env: Any) -> None:
    mgr, vp = env.principal("manager"), env.principal("vp")
    r = ask(env, "manager", "net sales by outlet last month")
    did = env.client.create_dashboard(mgr, "South review", shared_roles=list(vp.roles))
    pinned = env.client.pin(mgr, r.request_id, dashboard_id=did)
    tile = env.client.store().tiles(mgr.tenant_id, did)[0]
    assert tile["tile_id"] == pinned.tile_id and tile["title"] == "net sales by outlet last month"
    assert not any(o in tile["ir_json"] for o in OUTLETS)  # the plan only, no result data
    assert str(r.data.rows[0][1]) not in tile["ir_json"]
    mine = env.client.dashboard(mgr, did, now=env.now).tiles[0]
    theirs = env.client.dashboard(vp, did, now=env.now).tiles[0]
    assert {row[0] for row in mine.data.rows} == {"Koramangala", "Indiranagar"}
    assert {row[0] for row in theirs.data.rows} == OUTLETS  # same tile, the viewer's own scope
    assert mine.status == theirs.status == "answered"
    fl = env.principal("frontline")  # not shared with staff: indistinguishable from missing
    with pytest.raises(RequestError) as e:
        env.client.dashboard(fl, did, now=env.now)
    assert e.value.code == "IF-REQUEST-UNKNOWN"
    assert did in {d.dashboard_id for d in env.client.dashboards(vp)}
    assert did not in {d.dashboard_id for d in env.client.dashboards(fl)}


def test_a_viewer_without_grants_gets_no_data(env: Any) -> None:
    mgr = env.principal("manager")
    r = ask(env, "manager", "orders by channel last month")
    did = env.client.create_dashboard(mgr, "Shared with interns", shared_roles=["intern"])
    env.client.pin(mgr, r.request_id, dashboard_id=did)
    intern = UserContext(tenant_id=mgr.tenant_id, user_id="intern.1", roles=("intern",))
    t = env.client.dashboard(intern, did, now=env.now).tiles[0]
    assert t.status == "denied" and t.data is None and not t.kpis and not t.visualizations


def test_only_owners_change_dashboards_and_only_plans_can_be_pinned(env: Any) -> None:
    mgr, vp = env.principal("manager"), env.principal("vp")
    r = ask(env, "manager", "covers last month")
    did = env.client.create_dashboard(mgr, "Mine", shared_roles=list(vp.roles))
    tid = env.client.pin(mgr, r.request_id, dashboard_id=did).tile_id
    with pytest.raises(AuthError):
        env.client.remove_tile(vp, did, tid)
    with pytest.raises(AuthError):
        env.client.delete_dashboard(vp, did)
    with pytest.raises(RequestError) as e:  # another principal's answer
        env.client.pin(vp, r.request_id)
    assert e.value.code == "IF-REQUEST-UNKNOWN"
    doc = ask(env, "manager", "How often should the cash drawer be counted?")
    with pytest.raises(RequestError) as e:
        env.client.pin(mgr, doc.request_id)
    assert e.value.code == "IF-REQUEST-PIN-UNSUPPORTED"
    default = env.client.pin(mgr, r.request_id)  # no dashboard given: "My pinned answers"
    assert (
        env.client.store().dashboard(mgr.tenant_id, default.dashboard_id)["title"]
        == "My pinned answers"
    )
    env.client.remove_tile(mgr, did, tid)
    assert env.client.dashboard(mgr, did, now=env.now).tiles == ()
    env.client.delete_dashboard(mgr, did)
    with pytest.raises(RequestError):
        env.client.dashboard(mgr, did, now=env.now)
    for bad in ("", "x" * 200):
        with pytest.raises(RequestError):
            env.client.create_dashboard(mgr, bad)


# -- DB-02 persona dashboards --------------------------------------------------------------


def test_persona_dashboard_follows_the_kpi_set_and_time_defaults(env: Any) -> None:
    mgr = env.principal("manager")
    assert env.client.persona(mgr).persona == "manager"
    did = env.client.persona_dashboard(mgr)
    view = env.client.dashboard(mgr, did, now=env.now)
    assert view.kind == "persona" and view.persona == "manager" and view.title == "My area"
    model = env.client.semantic_model(env.certifier()).model
    kpis = [m.id for m in model.metrics if "manager" in m.persona_default]
    titles = [t.title for t in view.tiles]
    assert len(view.tiles) == len(kpis) + 1  # plus the breakdown by outlet
    assert all("this week vs last week" in t for t in titles[:-1])
    assert titles[-1].endswith("by outlet, this week")
    assert all(t.status in ("answered", "partial") for t in view.tiles), [
        t.answer for t in view.tiles
    ]
    breakdown = view.tiles[-1]
    assert breakdown.data is not None and {row[0] for row in breakdown.data.rows} <= {
        "Koramangala",
        "Indiranagar",
    }
    assert env.client.persona_dashboard(mgr) == did  # rebuilt in place, not duplicated
    assert len(env.client.store().tiles(mgr.tenant_id, did)) == len(view.tiles)


# -- OH-05 peer benchmarks -----------------------------------------------------------------


def test_bucket_boundaries() -> None:
    assert [bucket(p, 10) for p in (1, 2, 3, 5, 6, 8, 10)] == [
        "top 10%", "top 25%", "above median", "above median", "below median", "bottom 25%", "bottom 25%",
    ]  # fmt: skip
    assert [bucket(p, 5) for p in range(1, 6)] == [
        "top 25%",
        "above median",
        "below median",
        "bottom 25%",
        "bottom 25%",
    ]


def test_peer_benchmark_reveals_buckets_not_peers(env: Any) -> None:
    mgr = env.principal("manager")
    b = env.client.peer_benchmark(mgr, "net_sales", period="last_month", now=env.now)
    assert b.peers == 5 and b.dimension == "outlet"
    assert {s.member for s in b.standings} == {"Koramangala", "Indiranagar"}
    for s in b.standings:
        assert s.bucket in ("top 10%", "top 25%", "above median", "below median", "bottom 25%")
    others = OUTLETS - {"Koramangala", "Indiranagar"}
    assert not any(o in b.answer for o in others) and not any(
        o in b.model_dump_json() for o in others
    )
    assert b.lower_quartile <= b.median <= b.upper_quartile and "peer median" in b.answer
    own = ask(
        env, "manager", "net sales by outlet last month"
    )  # own values match what they can see
    seen = {row[0]: float(row[1]) for row in own.data.rows}
    assert all(abs(float(s.value) - seen[s.member]) < 1e-6 for s in b.standings)
    ev = next(
        e for e in env.client.audit_events(env.certifier(), 10) if e["action"] == "peer.benchmark"
    )
    assert ev["outcome"] == "ok" and ev["payload"]["peers"] == 5
    assert "value" not in str(ev["payload"]) and str(b.median) not in str(ev["payload"])


def test_peer_benchmark_needs_publication_grant_and_group_size(env: Any, tmp_path: Path) -> None:
    mgr = env.principal("manager")
    with pytest.raises(AuthError) as e:
        env.client.peer_benchmark(mgr, "orders", now=env.now)  # not published for peers
    assert e.value.code == "IF-AUTH-PEER"
    intern = UserContext(tenant_id=mgr.tenant_id, user_id="intern.2", roles=("intern",))
    with pytest.raises(AuthError):
        env.client.peer_benchmark(intern, "net_sales", now=env.now)  # not granted
    with pytest.raises(RequestError):
        env.client.peer_benchmark(mgr, "net_sales", period="forever", now=env.now)
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    doc["insightflow"]["privacy"] = {"min_group_size": 6}
    doc["insightflow"]["metadata"]["path"] = str(tmp_path / "c.db")
    env.client.backup(tmp_path / "c.db")
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(doc))
    c = InsightFlow.from_config(tmp_path / "c.yaml").open()
    try:
        with pytest.raises(RequestError) as e:
            c.peer_benchmark(mgr, "net_sales", now=env.now)
        assert e.value.code == "IF-REQUEST-PEER-GROUP"
    finally:
        c.close()


# -- IF-SYS-112-V04 warm-up ----------------------------------------------------------------


def test_warmup_precomputes_persona_tiles_under_the_cpu_cap(env: Any, tmp_path: Path) -> None:
    mgr = env.principal("manager")
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    cfg = doc["insightflow"]
    cfg["metadata"]["path"] = str(tmp_path / "w.db")
    cfg["cache"] = {"engine": "duckdb", "path": str(tmp_path / "w.duckdb"), "max_mb": 64,
                    "warmup": {"max_cpu_percent": 30, "principals": [
                        {"tenant_id": mgr.tenant_id, "user_id": mgr.user_id, "roles": list(mgr.roles),
                         "timezone": "Asia/Kolkata"}]}}  # fmt: skip
    env.client.backup(tmp_path / "w.db")
    (tmp_path / "w.yaml").write_text(yaml.safe_dump(doc))
    c = InsightFlow.from_config(tmp_path / "w.yaml").open()
    try:
        rep = c.warm_cache(now=env.now, idle_after_s=0)
        assert rep["enabled"] and rep["tiles"] >= 2 and rep["errors"] == 0
        assert rep["cache_bytes_added"] > 0 and rep["cpu_percent"] <= 31, rep
        did = c.persona_dashboard(mgr)
        tiles = c.dashboard(mgr, did, now=env.now).tiles
        assert tiles and all(t.route == "cache" for t in tiles), [t.route for t in tiles]
        assert ("cache.warmup",) in c.store().query("SELECT action FROM audit_events")
    finally:
        c.close()
    cfg["cache"] = {"engine": "duckdb", "path": str(tmp_path / "off.duckdb"), "max_mb": 0}
    cfg["metadata"]["path"] = str(tmp_path / "w.db")
    (tmp_path / "off.yaml").write_text(yaml.safe_dump(doc))
    off = InsightFlow.from_config(tmp_path / "off.yaml").open()
    try:
        assert off.warm_cache(now=env.now)["enabled"] is False
    finally:
        off.close()


# -- DB-03 digests of dashboards, browser routes and CLI -----------------------------------


def test_digest_renders_a_dashboard_per_recipient(env: Any, tmp_path: Path) -> None:
    from insightflow.jobs import digests as dg

    mgr, vp = env.principal("manager"), env.principal("vp")
    r = ask(env, "manager", "net sales by outlet last month")
    did = env.client.create_dashboard(mgr, "Outlet digest", shared_roles=list(vp.roles))
    env.client.pin(mgr, r.request_id, dashboard_id=did, title="Net sales by outlet")
    principals = env.pack.meta["principals"]
    recips = [{"tenant_id": mgr.tenant_id, "user_id": principals[p]["user"], "roles": principals[p]["roles"]}
              for p in ("manager", "vp", "frontline")]  # fmt: skip
    d = dg.Digest.model_validate({
        "id": "dash_digest", "title": "Outlet digest", "dashboard": did,
        "cadence": {"every": "month", "day": 1, "at": "08:00", "timezone": "Asia/Kolkata"},
        "recipients": recips, "delivery": {"kind": "file", "dir": str(tmp_path / "drop")},
    })  # fmt: skip
    assert dg.lint(env.client, [d], env.certifier()) == []
    res = dg.run(env.client, d, now=env.now, base_dir=tmp_path)
    status = {x.recipient: x.status for x in res.results}
    assert status == {
        "mgr.south": "delivered",
        "vp.ops": "delivered",
        principals["frontline"]["user"]: "skipped",
    }
    pages = {p.stem: p.read_text() for p in (tmp_path / "drop").rglob("*.html")}
    assert "Indiranagar" in pages["mgr.south"] and "Bandra" not in pages["mgr.south"]
    assert all(o in pages["vp.ops"] for o in OUTLETS)
    assert "<script" not in pages["vp.ops"]  # static HTML only
    bad = d.model_copy(update={"dashboard": "no_such_board"})
    assert any("unknown dashboard" in i for i in dg.lint(env.client, [bad], env.certifier()))
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="kpis or a dashboard"):
        dg.Digest.model_validate({**d.model_dump(), "dashboard": None, "kpis": []})


def test_browser_routes(env: Any) -> None:
    import json

    from insightflow.integrations.web import AskEndpoint, WebRequest

    mgr = env.principal("manager")
    ep = AskEndpoint(env.client, lambda native: mgr, now=lambda: env.now)
    origin = "http://app.test"

    def call(method: str, path: str, body: Any = None, **h: str) -> tuple[int, Any]:
        raw = json.dumps(body).encode() if body is not None else b""
        headers = {"content-type": "application/json", **h} if method == "POST" else dict(h)
        out = ep.handle(WebRequest(method, path, {}, headers, raw, origin), None)
        assert isinstance(out.body, bytes)
        return out.status, json.loads(out.body)

    st, made = call("POST", "/dashboards", {"title": "From the browser"})
    assert st == 200
    st, err = call("POST", "/dashboards", {"title": "x"}, origin="http://evil.test")
    assert st == 403 and err["error"]["code"] == "IF-AUTH-ORIGIN"
    r = ask(env, "manager", "orders by channel last month")
    st, pinned = call(
        "POST", f"/answers/{r.request_id}/pin", {"dashboard_id": made["dashboard_id"]}
    )
    assert st == 200
    st, view = call("GET", f"/dashboards/{made['dashboard_id']}")
    assert st == 200 and view["tiles"][0]["status"] == "answered"
    st, lst = call("GET", "/dashboards")
    assert made["dashboard_id"] in {d["dashboard_id"] for d in lst["dashboards"]}
    st, peer = call("GET", "/peers/net_sales")
    assert st == 200 and peer["peers"] == 5
    st, _ = call("POST", f"/dashboards/{made['dashboard_id']}/tiles/{pinned['tile_id']}/delete", {})
    assert st == 200
    assert call("POST", f"/dashboards/{made['dashboard_id']}/delete", {})[0] == 200
    assert call("GET", f"/dashboards/{made['dashboard_id']}")[0] == 404


def test_cli_dashboard_and_peers(env: Any, capsys: pytest.CaptureFixture[str]) -> None:
    from insightflow.cli.main import main

    p = env.pack.meta["principals"]["manager"]
    who = ["--config", str(env.workdir / "insightflow.yaml"), "--tenant", env.certifier().tenant_id,
           "--user", p["user"], "--timezone", "Asia/Kolkata"] + [x for r in p["roles"] for x in ("--role", r)]  # fmt: skip
    env.client.close()
    try:
        assert main(["dashboard", "persona", *who]) == 0
        did = capsys.readouterr().out.strip()
        assert main(["dashboard", "show", did, "--now", env.now.isoformat(), *who]) == 0
        out = capsys.readouterr().out
        assert out.startswith("My area (persona)") and "this week vs last week" in out
        assert main(["dashboard", "list", *who]) == 0
        assert did in capsys.readouterr().out
        assert main(["peers", "net_sales", "--now", env.now.isoformat(), *who]) == 0
        out = capsys.readouterr().out
        assert "peer median" in out and "Bandra" not in out
    finally:
        env.client = InsightFlow.from_config(env.workdir / "insightflow.yaml").open()


def test_cli_run_job_warm_cache(
    env: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from insightflow.cli.main import main

    mgr = env.principal("manager")
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    doc["insightflow"]["metadata"]["path"] = str(tmp_path / "j.db")
    doc["insightflow"]["cache"] = {"engine": "duckdb", "path": str(tmp_path / "j.duckdb"), "max_mb": 32, "warmup": {
        "principals": [{"tenant_id": mgr.tenant_id, "user_id": mgr.user_id, "roles": list(mgr.roles)}]}}  # fmt: skip
    doc["insightflow"]["retrieval"]["refresh"] = {"idle_after_s": 0}
    env.client.backup(tmp_path / "j.db")
    (tmp_path / "j.yaml").write_text(yaml.safe_dump(doc))
    args = [
        "run-job",
        "warm-cache",
        "--config",
        str(tmp_path / "j.yaml"),
        "--now",
        env.now.isoformat(),
    ]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert out.startswith("warm-cache: ") and "0 errors" in out and "cap 25%" in out
