"""PHP client against the real sidecar (IF-SYS-114-V03): tokens signed in PHP verify in Python and
every answer equals the embedded library's. Skips with the reason when php is not installed."""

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

DRIVER = Path(__file__).resolve().parents[3] / "packages" / "php" / "tests" / "contract.php"
SECRET = "h" * 40

pytest.importorskip("uvicorn")


def _php(a: Any, b: Any) -> Any:
    """PHP decodes JSON objects into arrays, so an empty object comes back as []. Map exactly
    that case back (where the reference has {}); every other difference still fails."""
    if a == [] and b == {}:
        return {}
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: _php(v, b.get(k)) for k, v in a.items()}
    if isinstance(a, list) and isinstance(b, list):
        return [_php(x, y) for x, y in zip(a, b, strict=False)] + a[len(b) :]
    return a


def _user(ctx: UserContext) -> dict[str, Any]:
    return {"tenantId": ctx.tenant_id, "userId": ctx.user_id, "roles": list(ctx.roles), "timezone": ctx.timezone, "locale": ctx.locale}  # fmt: skip


def test_php_client_against_real_sidecar(kit_env: Any) -> None:
    php = shutil.which("php")
    if php is None:
        pytest.skip("php is not installed")
    env = kit_env
    for persona, question in CASES:
        env.client.ask(question, env.principal(persona), now=env.now)
    vp = env.principal("vp")
    app = create_app(env.client, secrets=[SECRET.encode()], now=lambda: env.now)
    with running(app) as base:
        plan = {
            "base": base,
            "secret": SECRET,
            "cases": [{"user": _user(env.principal(p)), "question": q} for p, q in CASES]
            + [
                {"user": _user(vp), "question": "net sales last month", "conversationId": "php-1"},
                {"user": _user(vp), "question": "and by outlet?", "conversationId": "php-1"},
            ],
            "stream": {
                "user": _user(env.principal("manager")),
                "question": "orders by outlet last month",
            },
            "suggestions": {"user": _user(env.principal("manager")), "prefix": "net"},
            "foreign": _user(vp),
        }
        proc = subprocess.run(
            [php, str(DRIVER)],
            input=json.dumps(plan),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = json.loads(proc.stdout)
    for (persona, question), got in zip(CASES, out["answers"], strict=False):
        local = env.client.ask(question, env.principal(persona), now=env.now).model_dump(
            mode="json"
        )
        assert normalize(_php(got, local)) == normalize(local), (persona, question)
    assert out["answers"][-1]["data"]["columns"][0] == "outlet"
    assert out["events"][0] == "accepted" and out["events"][-1] == "done"
    assert out["final"]["status"] == "answered"
    assert out["suggestions"] == env.client.suggestions(
        env.principal("manager"), prefix="net", limit=5, now=env.now
    )
    assert out["how"]["steps"] and out["foreign"] == "IF-REQUEST-UNKNOWN:404"
    assert out["health"] == {"status": "ok", "contract_version": "2.0"}
    rid = out["answers"][0]["request_id"]
    rows = [f for f in env.client.feedback(env.certifier()) if f["request_id"] == rid]
    assert rows and rows[0]["comment"] == "from php" and rows[0]["reason"] == "wrong_scope"
