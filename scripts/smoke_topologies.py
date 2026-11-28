"""T1–T4 smoke tests against the host profile S budget (VIII.6, VIII.8, M20 exit criterion).

Profile S is a shared app server with 1 GB free RAM, 2 vCPU, Tier 0 only, lexical retrieval,
and an L1–L4 p95 of at most 1.5 s plus DB time. Each topology runs as its own OS process
against the seeded RST pack (SQLite source, models disabled, answer cache **off**, so every
ask compiles and executes):

* T1: embedded library. A Python process opens the client and asks the question set.
* T2: sidecar. ``insightflow sidecar`` on loopback; the questions are sent over HTTP with
  signed context tokens.
* T3: studio. ``insightflow studio`` on loopback: sign in, the overview page, then asks
  through its ``/insights`` endpoint.
* T4: batch. ``insightflow run-job digest:<id>`` renders and delivers a digest to a drop
  folder.

Measured per topology: success, peak RSS of the process (``wait4``), and ask latency
(p50/p95/max; the first, cold ask is reported separately). The run fails if any topology
fails, any peak RSS exceeds 1 GB, or any warm p95 exceeds 1.5 s. The DB is in-process
SQLite, so "DB time" is included in the 1.5 s, which is stricter than the target.

Honesty: this measures the host it runs on. CPU is limited to 2 cores only where
``taskset`` exists (Linux); elsewhere the report says it was not enforced. Memory is
measured, not capped.

    .venv/bin/python scripts/smoke_topologies.py [--out docs/eval/smoke-profile-s.md]
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

RSS_BUDGET_MB = 1024
P95_BUDGET_S = 1.5
SECRET = "smoke-" + "k" * 42
QUESTIONS = [  # L1–L4: lookups, breakdowns, rankings, ratios, time series
    "net sales last month",
    "orders last month",
    "net sales by outlet last month",
    "orders by channel last month",
    "top 3 items by net sales last month",
    "aov by outlet last month",
    "net sales by week last month",
    "cancellation rate by channel last month",
    "covers last month",
    "top 5 outlets by orders last month",
]
PERSONAS = ("frontline", "manager", "vp")

T1_CHILD = r"""
import json, sys, time
from datetime import datetime
from insightflow import InsightFlow, UserContext
cfg, now, plan = sys.argv[1], datetime.fromisoformat(sys.argv[2]), json.loads(sys.argv[3])
t0 = time.monotonic()
client = InsightFlow.from_config(cfg).open()
open_s = time.monotonic() - t0
out = []
for p in plan:
    ctx = UserContext(tenant_id=p["tenant"], user_id=p["user"], roles=tuple(p["roles"]), timezone="Asia/Kolkata")
    t = time.monotonic()
    r = client.ask(p["q"], ctx, now=now)
    out.append({"s": time.monotonic() - t, "status": r.status})
client.close()
print(json.dumps({"open_s": open_s, "asks": out}))
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _cpu_prefix() -> tuple[list[str], str]:
    taskset = shutil.which("taskset")
    if taskset and (os.cpu_count() or 1) >= 2:
        return [taskset, "-c", "0,1"], "2 CPUs (taskset -c 0,1)"
    return (
        [],
        f"not enforced on {platform.system()} (no CPU affinity tool); host has {os.cpu_count()} CPUs",
    )


def _env() -> dict[str, str]:
    return {
        **os.environ,
        "OMP_NUM_THREADS": "2",
        "IF_SIDECAR_SECRET": SECRET,
        "PYTHONPATH": str(ROOT / "src"),
    }


def _wait(proc: subprocess.Popen[Any], timeout: float = 120) -> tuple[int, float]:
    """Reap ``proc`` with wait4: (exit status, peak RSS in MB)."""
    deadline = time.monotonic() + timeout
    while True:
        pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
        if pid:
            proc.returncode = os.waitstatus_to_exitcode(status)
            rss = usage.ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)
            return proc.returncode, round(rss, 1)
        if time.monotonic() > deadline:
            proc.kill()
            raise TimeoutError(f"pid {proc.pid} did not exit")
        time.sleep(0.05)


def _summary(lat: list[float]) -> dict[str, Any]:
    warm = sorted(lat[1:]) or sorted(lat)
    p95 = warm[min(len(warm) - 1, round(0.95 * (len(warm) - 1)))]
    return {
        "asks": len(lat),
        "cold_s": round(lat[0], 3),
        "p50_s": round(statistics.median(warm), 3),
        "p95_s": round(p95, 3),
        "max_s": round(max(warm), 3),
    }


def _http(
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    method: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=60) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:
        return None


def _until_up(url: str, proc: subprocess.Popen[Any], timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early ({proc.returncode})")
        try:
            _http(url)
            return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(url)


def setup(work: Path) -> dict[str, Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    env = build(load_pack("rst"), work / "env")
    tenant = env.certifier().tenant_id
    principals = env.pack.meta["principals"]
    env.close()
    cfg_path = env.workdir / "insightflow.yaml"
    doc = yaml.safe_load(cfg_path.read_text())
    cfg = doc["insightflow"]
    cfg["cache"]["max_mb"] = 0  # measure compile + execute, not cache hits
    cfg["runtime"] = {**cfg.get("runtime", {}), "max_memory_mb": 512}
    digest = {
        "id": "smoke", "title": "Smoke brief", "kpis": ["net_sales", "orders", "aov"],
        "breakdowns": [{"metric": "net_sales", "by": "outlet", "top": 5}],
        "cadence": {"every": "month", "day": 1, "at": "08:00", "timezone": "Asia/Kolkata"},
        "recipients": [{"tenant_id": tenant, "user_id": principals[p]["user"], "roles": principals[p]["roles"], "email": f"{p}@example.invalid"} for p in PERSONAS],
        "delivery": {"kind": "file", "dir": str(work / "drop")},
    }  # fmt: skip
    (work / "digests.yaml").write_text(yaml.safe_dump({"digests": [digest]}))
    cfg["digests"] = {"paths": [str(work / "digests.yaml")]}
    cfg_path.write_text(yaml.safe_dump(doc, sort_keys=False))
    plan = [{"q": q, "tenant": tenant, "user": principals[p]["user"], "roles": list(principals[p]["roles"])} for p in PERSONAS for q in QUESTIONS]  # fmt: skip
    return {
        "config": cfg_path,
        "now": env.now.isoformat(),
        "plan": plan,
        "work": work,
        "tenant": tenant,
    }


def t1(s: dict[str, Any], cpu: list[str]) -> dict[str, Any]:
    with tempfile.TemporaryFile("w+") as errf:
        proc = subprocess.Popen(
            [
                *cpu,
                sys.executable,
                "-c",
                T1_CHILD,
                str(s["config"]),
                s["now"],
                json.dumps(s["plan"]),
            ],
            stdout=subprocess.PIPE,
            stderr=errf,
            text=True,
            env=_env(),
            cwd=s["work"],
        )
        assert proc.stdout is not None
        out = proc.stdout.read()  # EOF at exit; the child is reaped by wait4 for its RSS
        code, rss = _wait(proc, 600)
        errf.seek(0)
        err = errf.read()
    if code != 0:
        return {"ok": False, "error": err[-2000:]}
    data = json.loads(out)
    lat = [a["s"] for a in data["asks"]]
    statuses = [a["status"] for a in data["asks"]]
    return {
        "ok": all(st in ("answered", "partial", "refused", "clarify") for st in statuses),
        "open_s": round(data["open_s"], 3),
        "rss_mb": rss,
        **_summary(lat),
        "statuses": {k: statuses.count(k) for k in sorted(set(statuses))},
    }


def _serve(cmd: list[str], s: dict[str, Any], cpu: list[str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [*cpu, sys.executable, "-m", "insightflow.cli.main", *cmd],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env=_env(),
        cwd=s["work"],
    )


def t2(s: dict[str, Any], cpu: list[str]) -> dict[str, Any]:
    from insightflow import UserContext
    from insightflow.integrations.tokens import sign_context_token

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    proc = _serve(["sidecar", "--config", str(s["config"]), "--port", str(port)], s, cpu)
    lat, statuses = [], []
    try:
        _until_up(base + "/v1/health", proc)
        for p in s["plan"]:
            ctx = UserContext(
                tenant_id=p["tenant"],
                user_id=p["user"],
                roles=tuple(p["roles"]),
                timezone="Asia/Kolkata",
            )
            tok = sign_context_token(ctx, SECRET.encode(), ttl_s=600)
            body = json.dumps({"question": p["q"]}).encode()
            t = time.monotonic()
            code, _h, raw = _http(
                base + "/v1/ask",
                data=body,
                headers={"content-type": "application/json", "authorization": f"Bearer {tok}"},
            )
            lat.append(time.monotonic() - t)
            statuses.append(json.loads(raw)["status"] if code == 200 else f"http_{code}")
    finally:
        proc.terminate()
        _code, rss = _wait(proc)
    # The sidecar answers questions relative to the real clock, not the fixture date, so a
    # "last month" question may legitimately find no rows; the smoke checks transport and
    # the contract (HTTP 200 with a valid status), latency and memory.
    ok = all(not st.startswith("http_") and st != "failed" for st in statuses)
    return {
        "ok": ok,
        "rss_mb": rss,
        **_summary(lat),
        "statuses": {k: statuses.count(k) for k in sorted(set(statuses))},
    }


def t3(s: dict[str, Any], cpu: list[str]) -> dict[str, Any]:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    gov = ["--tenant", s["tenant"], "--user", "governance", "--role", "governance"]
    proc = _serve(["studio", "--config", str(s["config"]), "--port", str(port), *gov], s, cpu)
    lat, statuses, pages = [], [], {}
    try:
        assert proc.stderr is not None
        token = None
        deadline = time.monotonic() + 60
        while token is None and time.monotonic() < deadline:
            line = proc.stderr.readline()
            m = re.search(r"/login\?token=(\S+)", line)
            token = m.group(1) if m else None
        if token is None:
            raise RuntimeError("studio did not print its sign-in URL")
        _until_up(base + "/login", proc)
        code, headers, _ = _http(f"{base}/login?token={token}")
        cookie = headers.get("set-cookie", "").split(";")[0]
        pages["login"] = code
        h = {"cookie": cookie, "host": f"127.0.0.1:{port}"}
        for path in ("/", "/metrics", "/feedback", "/drift"):
            pages[path] = _http(base + path, headers=h)[0]
        for q in QUESTIONS:
            body = json.dumps({"question": q}).encode()
            t = time.monotonic()
            code, _h, raw = _http(
                base + "/insights/ask",
                data=body,
                headers={**h, "content-type": "application/json", "origin": base},
            )
            lat.append(time.monotonic() - t)
            statuses.append(json.loads(raw).get("status", "?") if code == 200 else f"http_{code}")
    finally:
        proc.terminate()
        _code, rss = _wait(proc)
    ok = pages.get("login") == 303 and all(
        pages[k] == 200 for k in ("/", "/metrics", "/feedback", "/drift")
    )
    ok = ok and all(not st.startswith("http_") and st != "failed" for st in statuses)
    return {
        "ok": ok,
        "rss_mb": rss,
        "pages": pages,
        **_summary(lat),
        "statuses": {k: statuses.count(k) for k in sorted(set(statuses))},
    }


def t4(s: dict[str, Any], cpu: list[str]) -> dict[str, Any]:
    gov = ["--tenant", s["tenant"], "--user", "governance", "--role", "governance"]
    t = time.monotonic()
    proc = subprocess.Popen(
        [
            *cpu,
            sys.executable,
            "-m",
            "insightflow.cli.main",
            "run-job",
            "--config",
            str(s["config"]),
            "digest:smoke",
            "--now",
            s["now"],
            *gov,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_env(),
        cwd=s["work"],
    )
    code, rss = _wait(proc, 600)
    took = time.monotonic() - t
    out = proc.stdout.read() if proc.stdout else ""
    files = sorted(
        str(p.relative_to(s["work"] / "drop")) for p in (s["work"] / "drop").rglob("*.html")
    )
    return {
        "ok": code == 0 and len(files) == len(PERSONAS) and "delivered" in out,
        "rss_mb": rss,
        "wall_s": round(took, 3),
        "delivered": files,
    }


def run(out: Path | None) -> dict[str, Any]:
    cpu, cpu_note = _cpu_prefix()
    with tempfile.TemporaryDirectory(prefix="if-smoke-") as tmp:
        s = setup(Path(tmp))
        results = {"T1": t1(s, cpu), "T2": t2(s, cpu), "T3": t3(s, cpu), "T4": t4(s, cpu)}
    for r in results.values():
        r["rss_ok"] = r.get("rss_mb") is not None and r["rss_mb"] <= RSS_BUDGET_MB
        r["p95_ok"] = r.get("p95_s", 0) <= P95_BUDGET_S
        r["pass"] = bool(r["ok"] and r["rss_ok"] and r["p95_ok"])
    report = {
        "measured_at": time.strftime("%Y-%m-%d"),
        "host": f"{platform.system()} {platform.machine()}, {os.cpu_count()} CPUs, Python {platform.python_version()}",
        "cpu_limit": cpu_note,
        "budget": {"rss_mb": RSS_BUDGET_MB, "p95_s": P95_BUDGET_S},
        "results": results,
        "pass": all(r["pass"] for r in results.values()),
    }
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render(report))
        out.with_suffix(".json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def render(rep: dict[str, Any]) -> str:
    lines = [
        "# T1–T4 smoke tests, host profile S budget",
        "",
        f"Measured by `scripts/smoke_topologies.py` on {rep['measured_at']} ({rep['host']}).",
        f"CPU limit: {rep['cpu_limit']}. Memory is measured (peak RSS via `wait4`), not capped.",
        "Profile S budget: peak RSS ≤ 1 GB per process and warm L1–L4 p95 ≤ 1.5 s. The source is",
        "in-process SQLite, so DB time is inside the 1.5 s. Answer cache off; models off (Tier 0).",
        f"Seeded RST pack (tiny), {len(QUESTIONS)} questions × {len(PERSONAS)} principals for T1/T2, {len(QUESTIONS)} for T3.",
        "",
        "**This host is not profile-S hardware.** These numbers show the topologies work within",
        "the budget here; they are not a substitute for running this script on a real 2 vCPU / 1 GB host.",
        "",
        "| Topology | Result | Peak RSS (MB) | Cold ask (s) | p50 (s) | p95 (s) | Max (s) | Notes |",
        "|---|---|---:|---:|---:|---:|---:|---|",
    ]
    names = {"T1": "T1 embedded", "T2": "T2 sidecar", "T3": "T3 studio", "T4": "T4 run-job"}
    for k, r in rep["results"].items():
        notes = ", ".join(f"{s}: {n}" for s, n in r.get("statuses", {}).items())
        if k == "T4":
            notes = f"wall {r.get('wall_s')} s, delivered {len(r.get('delivered', []))} digests"
        if k == "T1":
            notes = f"open {r.get('open_s')} s; " + notes
        if "error" in r:
            notes = "error: " + r["error"].splitlines()[-1]
        cells = [r.get(x, "–") for x in ("cold_s", "p50_s", "p95_s", "max_s")]
        lines.append(
            f"| {names[k]} | {'pass' if r['pass'] else 'FAIL'} | {r.get('rss_mb', '–')} | {' | '.join(str(c) for c in cells)} | {notes} |"
        )
    lines += ["", f"Overall: **{'pass' if rep['pass'] else 'FAIL'}**.", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "eval" / "smoke-profile-s.md")
    args = ap.parse_args(argv)
    rep = run(args.out)
    print(render(rep))
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
