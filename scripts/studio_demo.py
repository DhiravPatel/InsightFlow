"""Runs Studio on a seeded RST fixture for the Playwright UI tests (and for trying Studio out).

    .venv/bin/python scripts/studio_demo.py --port 4318 [--token TOKEN]

Seeds negative feedback in two clusters and one fix proposed by another owner, then serves
Studio on loopback as operator "owner_b" (governance). Demo data only.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    import uvicorn

    from insightflow import UserContext
    from insightflow.eval.environment import build
    from insightflow.improve import fixes
    from insightflow.integrations.studio import create_studio
    from insightflow.packs import load_pack

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=4318)
    default_token = os.environ.get("STUDIO_DEMO_TOKEN") or secrets.token_urlsafe(32)
    ap.add_argument("--token", default=default_token)
    args = ap.parse_args()
    env = build(load_pack("rst"), Path(tempfile.mkdtemp(prefix="studio-demo-")))
    t = env.certifier().tenant_id
    for persona, q, reason, corrected in (
        ("vp", "takings last month", "wrong_metric", "net sales"),
        ("founder", "takings last month", "wrong_metric", "net sales"),
        ("manager", "orders by outlet last month", "wrong_period", ""),
    ):
        ctx = env.principal(persona)
        r = env.client.ask(q, ctx, now=env.now)
        env.client.record_feedback(ctx, r.request_id, "down", reason=reason, corrected=corrected)
    p = env.pack.meta["principals"]["vp"]
    principal = {
        "tenant_id": t,
        "user_id": p["user"],
        "roles": p["roles"],
        "timezone": "Asia/Kolkata",
    }
    fixes.propose(
        env.client,
        UserContext(tenant_id=t, user_id="owner_a", roles=("governance",)),
        "synonym",
        {"target_kind": "metric", "target_id": "net_sales", "term": "turnover"},
        {
            "question": "turnover last month",
            "principal": principal,
            "expect": {"metric_ids": ["net_sales"]},
        },
    )
    operator = UserContext(tenant_id=t, user_id="owner_b", roles=("governance",))
    bundle = ROOT / "packages" / "ui" / "dist" / "insight-ask.js"
    app = create_studio(
        env.client,
        operator,
        token=args.token,
        ui_bundle=bundle if bundle.is_file() else None,
        now=lambda: env.now,
    )
    print(f"http://127.0.0.1:{args.port}/login?token={args.token}", flush=True)
    uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")).run()
    env.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
