"""Cross-language contract test (IF-SYS-114-V03, VIII.4 "T2 = T1"): the TypeScript SDK talks to
the real Python sidecar; tokens are signed in TypeScript and verified in Python; every answer
equals the embedded library's answer for the same principal and question.

Needs Node >= 20 and a built SDK (``make ts-build``). Skips with the reason when either is
missing so the Python suite still runs on machines without Node; ``make ts-test`` runs it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from insightflow import UserContext
from insightflow.integrations.sidecar import create_app
from tests.integration.sidecar.server import running
from tests.integration.sidecar.test_sidecar import CASES, normalize

ROOT = Path(__file__).resolve().parents[3]
DRIVER = ROOT / "packages" / "sdk-ts" / "dist" / "test" / "e2e" / "real-sidecar.js"
SECRET = "n" * 40

pytest.importorskip("uvicorn")


def _user(ctx: UserContext) -> dict[str, Any]:
    return {
        "tenantId": ctx.tenant_id,
        "userId": ctx.user_id,
        "roles": list(ctx.roles),
        "timezone": ctx.timezone,
        "locale": ctx.locale,
    }


@pytest.fixture(scope="module")
def node() -> str:
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not installed (needed for the TypeScript SDK contract test)")
    if not DRIVER.exists():
        pytest.skip(f"SDK not built: {DRIVER.relative_to(ROOT)} missing (run `make ts-build`)")
    return exe


def test_typescript_sdk_against_real_sidecar(kit_env: Any, node: str) -> None:
    env = kit_env
    for persona, question in CASES:  # warm the answer cache so both sides agree on routes
        env.client.ask(question, env.principal(persona), now=env.now)
    app = create_app(env.client, secrets=[SECRET.encode()], now=lambda: env.now)
    vp = env.principal("vp")
    with running(app) as base:
        plan = {
            "base": base,
            "secret": SECRET,
            "cases": [{"user": _user(env.principal(p)), "question": q} for p, q in CASES]
            + [
                {"user": _user(vp), "question": "net sales last month", "conversationId": "ts-1"},
                {"user": _user(vp), "question": "and by outlet?", "conversationId": "ts-1"},
            ],
            "stream": {
                "user": _user(env.principal("manager")),
                "question": "orders by outlet last month",
            },
            "suggestions": {"user": _user(env.principal("manager")), "prefix": "net"},
            "foreign": _user(vp),
        }
        proc = subprocess.run(
            [node, str(DRIVER)],
            input=json.dumps(plan),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    for (persona, question), got in zip(CASES, out["answers"], strict=False):
        local = env.client.ask(question, env.principal(persona), now=env.now)
        assert normalize(got) == normalize(local.model_dump(mode="json")), (persona, question)
    follow = out["answers"][-1]
    assert follow["status"] == "answered" and follow["data"]["columns"][0] == "outlet"
    names = [e["event"] for e in out["events"]]
    assert names[0] == "accepted" and names[-1] == "done"
    assert out["events"][-1]["response"]["status"] == "answered"
    assert out["suggestions"] == env.client.suggestions(
        env.principal("manager"), prefix="net", limit=5, now=env.now
    )
    assert out["how"]["steps"] and out["foreignHow"] == "IF-REQUEST-UNKNOWN"
    assert out["health"] == {"status": "ok", "contract_version": "2.0"}
    rid = out["answers"][0]["request_id"]
    rows = [f for f in env.client.feedback(env.certifier()) if f["request_id"] == rid]
    assert rows and rows[0]["comment"] == "from node"
