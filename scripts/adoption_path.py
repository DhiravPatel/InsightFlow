"""XIII.2 one-day adoption path, run end to end and timed (M18 exit criterion).

Starts from an empty directory and an existing database (the RST pack fixture plays "the
adopter's database"). Runs steps 2 to 8 through the real CLI, then puts `<insight-ask>` live in
three host apps (examples/): Python/FastAPI embedded (T1), Node with the sidecar (T2), and PHP
with the sidecar (T2). Each host is driven like a browser: log in, load the page and the local
bundle, ask a question through the host's /insights route.

Timings are machine execution times on this host. They are not the human time the XIII.2
targets describe (reading, reviewing and approving metrics); that cannot be measured by a
script and is not claimed.

    .venv/bin/python scripts/adoption_path.py [--out docs/eval/adoption-path.md]
"""

from __future__ import annotations

import argparse
import contextlib
import http.cookiejar
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
SECRET = "adoption-path-demo-secret-0123456789abcdef"  # noqa: S105 - throwaway demo run
GOV = ["--user", "gov", "--role", "governance"]


def cli(*args: str, cwd: Path, env: dict[str, str] | None = None) -> str:
    p = subprocess.run(  # noqa: S603 - fixed argv
        [PY, "-m", "insightflow.cli.main", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if p.returncode != 0:
        raise RuntimeError(f"insightflow {' '.join(args)} failed:\n{p.stdout}\n{p.stderr}")
    return p.stdout


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_port(port: int, proc: subprocess.Popen[Any], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"process exited early with {proc.returncode}")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"port {port} did not open")


def browse(base: str, question: str) -> dict[str, Any]:
    """Do what a browser does: log in, load the page and the bundle, ask one question."""
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.open(f"{base}/login?as=manager", timeout=30).read()
    page = op.open(f"{base}/", timeout=30).read().decode()
    assert '<insight-ask endpoint="/insights"' in page, "page does not embed the component"
    bundle = op.open(f"{base}/static/insight-ask.js", timeout=30).read()
    t0 = time.monotonic()
    req = urllib.request.Request(  # noqa: S310 - loopback example host
        f"{base}/insights/ask",
        data=json.dumps({"question": question}).encode(),
        method="POST",
        headers={"content-type": "application/json", "origin": base},
    )
    answer = json.loads(op.open(req, timeout=60).read())
    latency = time.monotonic() - t0
    sugg = json.loads(op.open(f"{base}/insights/suggestions?limit=3", timeout=30).read())
    return {
        "bundle_bytes": len(bundle),
        "answer": answer,
        "latency_s": latency,
        "suggestions": sugg["suggestions"],
    }


def run(out_md: Path) -> dict[str, Any]:
    from insightflow.packs import load_pack

    pack = load_pack("rst")
    steps: list[dict[str, Any]] = []
    work = Path(tempfile.mkdtemp(prefix="insightflow-adoption-"))
    try:

        def step(n: str, title: str, fn: Any) -> Any:
            t0 = time.monotonic()
            result = fn()
            steps.append({"step": n, "title": title, "seconds": round(time.monotonic() - t0, 2)})
            return result

        db = work / "existing" / "pos.sqlite"
        db.parent.mkdir()
        pack.generate(seed=42, size="tiny").write_sqlite(db)  # "the adopter's existing database"
        proj = work / "app"
        proj.mkdir()
        cfg = str(proj / "insightflow.yaml")
        steps.append(
            {
                "step": "1",
                "title": "pip install insightflow (already installed here)",
                "seconds": "not timed",
            }
        )
        step(
            "2",
            "insightflow init",
            lambda: cli("init", "--dsn", str(db), "--source-id", "pos", cwd=proj),
        )
        step(
            "3",
            "insightflow connect --read-only-check",
            lambda: cli(
                "connect", "--config", cfg, "--source", "pos", "--read-only-check", *GOV, cwd=proj
            ),
        )
        step(
            "4",
            "insightflow discover",
            lambda: cli("discover", "--config", cfg, "--source", "pos", *GOV, cwd=proj),
        )
        suggest_out = step(
            "5",
            "insightflow suggest --pack rst",
            lambda: cli(
                "suggest",
                "--config",
                cfg,
                "--source",
                "pos",
                "--pack",
                "rst",
                "--force",
                "--golden-from-fixture",
                "42",
                *GOV,
                cwd=proj,
            ),
        )

        def certify_all() -> dict[str, int]:
            cli("metric-test", "--config", cfg, "--source", "pos", *GOV, cwd=proj)
            model = yaml.safe_load((proj / "semantic" / "model.yaml").read_text())
            pending = [m["id"] for m in model["metrics"]]
            done: list[str] = []
            for _round in range(len(pending)):  # components before the metrics built on them
                progress = False
                for mid in list(pending):
                    try:
                        cli("certify", "--config", cfg, "--metric", mid, *GOV, cwd=proj)
                    except RuntimeError:
                        continue
                    pending.remove(mid)
                    done.append(mid)
                    progress = True
                if not progress:
                    break
            return {"certified": len(done), "not_certified": len(pending)}

        cert = step("6", "metric-test + certify (owner approval, scripted here)", certify_all)

        def identity() -> None:
            shutil.copy(pack.path / "policy.yaml", proj / "policy.yaml")
            doc = yaml.safe_load((proj / "insightflow.yaml").read_text())
            doc["insightflow"]["personas"]["role_map"] = pack.meta["role_map"]
            (proj / "insightflow.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
            p = pack.meta["principals"]
            users = {
                k: {
                    "tenant_id": "default",
                    "user_id": v["user"],
                    "roles": v["roles"],
                    "timezone": "Asia/Kolkata",
                }
                for k, v in p.items()
            }
            (proj / "users.json").write_text(json.dumps(users, indent=1))
            cli("index-values", "--config", cfg, "--source", "pos", *GOV, cwd=proj)

        step("7", "wire identity: policy, role map, org hierarchy", identity)
        question = "net sales from 2026-09-01 to 2026-09-30"
        hosts: list[dict[str, Any]] = []
        env = dict(
            os.environ, IF_CONFIG=cfg, IF_USERS=str(proj / "users.json"), IF_SIDECAR_SECRET=SECRET
        )

        def host_python() -> dict[str, Any]:
            port = free_port()
            proc = subprocess.Popen(  # noqa: S603
                [
                    PY,
                    "-m",
                    "uvicorn",
                    "app:app",
                    "--app-dir",
                    str(ROOT / "examples" / "python-fastapi"),
                    "--port",
                    str(port),
                    "--log-level",
                    "warning",
                ],
                env=env,
                cwd=proj,
            )
            try:
                wait_port(port, proc)
                return browse(f"http://127.0.0.1:{port}", question)
            finally:
                proc.terminate()
                proc.wait(15)

        def with_sidecar(start_host: Any) -> dict[str, Any]:
            sport = free_port()
            sidecar = subprocess.Popen(  # noqa: S603
                [
                    PY,
                    "-m",
                    "insightflow.cli.main",
                    "sidecar",
                    "--config",
                    cfg,
                    "--port",
                    str(sport),
                ],
                env=env,
                cwd=proj,
                stderr=subprocess.DEVNULL,
            )
            try:
                wait_port(sport, sidecar)
                port = free_port()
                host = start_host(port, f"http://127.0.0.1:{sport}")
                try:
                    wait_port(port, host)
                    return browse(f"http://127.0.0.1:{port}", question)
                finally:
                    with contextlib.suppress(ProcessLookupError):  # own session: php -S workers
                        os.killpg(host.pid, signal.SIGTERM)
                    host.wait(15)
            finally:
                sidecar.terminate()
                sidecar.wait(15)

        def node(port: int, sidecar: str) -> subprocess.Popen[Any]:
            return subprocess.Popen(  # noqa: S603
                [shutil.which("node") or "node", str(ROOT / "examples" / "node" / "server.mjs")],
                env=dict(env, PORT=str(port), IF_SIDECAR_URL=sidecar),
                start_new_session=True,
                stdout=subprocess.DEVNULL,
            )

        def php(port: int, sidecar: str) -> subprocess.Popen[Any]:
            return subprocess.Popen(  # noqa: S603
                [
                    shutil.which("php") or "php",
                    "-S",
                    f"127.0.0.1:{port}",
                    str(ROOT / "examples" / "php" / "router.php"),
                ],
                env=dict(env, IF_SIDECAR_URL=sidecar, PHP_CLI_SERVER_WORKERS="2"),
                start_new_session=True,  # php -S forks workers: stop the whole group
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=ROOT / "examples" / "php",
            )

        for name, fn in [
            ("Python / FastAPI (T1 embedded)", host_python),
            ("Node / node:http + @insightflow/sdk (T2 sidecar)", lambda: with_sidecar(node)),
            ("PHP / php -S + InsightFlow\\Client (T2 sidecar)", lambda: with_sidecar(php)),
        ]:
            t0 = time.monotonic()
            res = fn()
            a = res["answer"]
            hosts.append(
                {
                    "host": name,
                    "seconds": round(time.monotonic() - t0, 2),
                    "status": a["status"],
                    "route": a["route"],
                    "certified": a["certified"],
                    "answer": a["answer"],
                    "ask_latency_ms": round(res["latency_s"] * 1000, 1),
                    "bundle_bytes": res["bundle_bytes"],
                    "suggestions": len(res["suggestions"]),
                }
            )
        steps.append(
            {
                "step": "8",
                "title": "drop in <insight-ask> (three hosts)",
                "seconds": round(sum(h["seconds"] for h in hosts), 2),
            }
        )
        report = {
            "steps": steps,
            "hosts": hosts,
            "certification": cert,
            "suggest": suggest_out.strip().splitlines()[-6:],
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)

    def version(argv: list[str]) -> str:
        return subprocess.run(argv, capture_output=True, text=True, check=False).stdout.strip()  # noqa: S603

    env_line = (
        f"Generated by `scripts/adoption_path.py` on {time.strftime('%Y-%m-%d')} "
        f"(macOS, Python {sys.version.split()[0]}, Node {version(['node', '--version'])}, "
        f"PHP {version(['php', '-r', 'echo PHP_VERSION;'])})."
    )
    host_header = (
        "| Host app | Status | Route | Certified | Ask latency (ms) | Bundle bytes "
        "| Suggestions | Seconds (start to answer) |"
    )
    host_rows = [
        f"| {h['host']} | {h['status']} | {h['route']} | {h['certified']} "
        f"| {h['ask_latency_ms']} | {h['bundle_bytes']} | {h['suggestions']} | {h['seconds']} |"
        for h in hosts
    ]
    lines = [
        "# One-day adoption path (XIII.2), measured",
        "",
        env_line,
        "",
        "**Machine time only.** These are the seconds the commands took on this host. The "
        "XIII.2 time targets are human time (reading the draft, reviewing definitions, approving "
        "metrics) and are not measured here. Step 6 certifies by script with golden tests that "
        "come from the pack fixture; a real adopter's metric owners write and approve their own.",
        "",
        "| Step | Command / action | Seconds |",
        "|---|---|---|",
        *[f"| {s['step']} | {s['title']} | {s['seconds']} |" for s in steps],
        "",
        f"Certification: {cert['certified']} metrics certified, {cert['not_certified']} not.",
        "",
        host_header,
        "|---|---|---|---|---|---|---|---|",
        *host_rows,
        "",
        "The hosts run one after another against the same project, so the first (Python) "
        "computes the answer and the next two are served from the answer cache (route `cache`); "
        "their latency is not a cold-query latency.",
        "",
        "Answer seen by the manager principal in every host (same text, same scope):",
        "",
        *sorted({f"> {h['answer']}" for h in hosts}),
        "",
    ]
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(lines), encoding="utf-8")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "eval" / "adoption-path.md")
    args = ap.parse_args()
    report = run(args.out)
    print(json.dumps(report, indent=1))
    ok = (
        all(h["status"] == "answered" for h in report["hosts"])
        and len({h["answer"] for h in report["hosts"]}) == 1
    )
    print("adoption path:", "OK" if ok else "FAILED", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
