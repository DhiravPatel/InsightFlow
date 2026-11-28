"""Host apps for the adapter matrix: FastAPI, Flask, Django (Python adapters, in-process
engine) and Node (`createAskHandler` in front of the real Python sidecar). Each one maps the
test "session" header `x-test-session` to a principal, the way a host maps its cookie."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from insightflow import UserContext

ROOT = Path(__file__).resolve().parents[3]
NODE_SERVER = ROOT / "packages" / "sdk-ts" / "dist" / "test" / "e2e" / "proxy-server.js"


def _session(headers: Any, users: dict[str, UserContext]) -> UserContext | None:
    key = headers.get("x-test-session")
    return users.get(key) if key else None


@contextmanager
def _wsgi(app: Any) -> Iterator[str]:
    from werkzeug.serving import make_server

    server = make_server("127.0.0.1", 0, app, threaded=True)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        t.join(10)


@contextmanager
def fastapi_host(
    client: Any, users: dict[str, UserContext], now: Callable[[], Any]
) -> Iterator[str]:
    from fastapi import FastAPI

    from insightflow.integrations.fastapi import router
    from tests.integration.sidecar.server import running

    app = FastAPI()
    app.include_router(
        router(client, lambda r: _session(r.headers, users), now=now), prefix="/insights"
    )
    with running(app) as base:
        yield base


@contextmanager
def flask_host(client: Any, users: dict[str, UserContext], now: Callable[[], Any]) -> Iterator[str]:
    from flask import Flask

    from insightflow.integrations.flask import blueprint

    app = Flask("adapter_test")
    app.register_blueprint(
        blueprint(client, lambda r: _session(r.headers, users), now=now), url_prefix="/insights"
    )
    with _wsgi(app) as base:
        yield base


@contextmanager
def django_host(
    client: Any, users: dict[str, UserContext], now: Callable[[], Any]
) -> Iterator[str]:
    import django
    from django.conf import settings
    from django.core.wsgi import get_wsgi_application
    from django.urls import clear_url_caches, include, path

    from insightflow.integrations.django import urlpatterns
    from tests.integration.adapters import django_urls

    if not settings.configured:
        settings.configure(
            DEBUG=False,
            SECRET_KEY="adapter-test-only",
            ALLOWED_HOSTS=["127.0.0.1", "localhost"],
            ROOT_URLCONF="tests.integration.adapters.django_urls",
            MIDDLEWARE=[
                "django.middleware.security.SecurityMiddleware",
                "django.middleware.csrf.CsrfViewMiddleware",
                "insightflow.integrations.django.UserContextMiddleware",
            ],
            INSTALLED_APPS=[],
            USE_TZ=True,
        )
        django.setup()
    settings.INSIGHTFLOW_USER_CONTEXT = lambda request: _session(request.headers, users)
    django_urls.urlpatterns[:] = [path("insights/", include(urlpatterns(client, now=now)))]
    clear_url_caches()
    with _wsgi(get_wsgi_application()) as base:
        yield base


@contextmanager
def node_host(client: Any, users: dict[str, UserContext], now: Callable[[], Any]) -> Iterator[str]:
    from insightflow.integrations.sidecar import create_app
    from tests.integration.sidecar.server import running

    node = shutil.which("node")
    if node is None or not NODE_SERVER.exists():
        raise FileNotFoundError("node or the built SDK (make ts-build) is missing")
    secret = "m" * 40
    app = create_app(client, secrets=[secret.encode()], now=now)
    with running(app) as sidecar:
        plan = {
            "sidecar": sidecar,
            "secret": secret,
            "users": {
                k: {"tenantId": u.tenant_id, "userId": u.user_id, "roles": list(u.roles),
                    "timezone": u.timezone, "locale": u.locale}
                for k, u in users.items()
            },
        }  # fmt: skip
        proc = subprocess.Popen(
            [node, str(NODE_SERVER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(plan) + "\n")
            proc.stdin.flush()
            port = int(proc.stdout.readline().strip())
            yield f"http://127.0.0.1:{port}"
        finally:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(10)


PHP_HOST = ROOT / "packages" / "php" / "tests" / "host.php"


@contextmanager
def php_host(client: Any, users: dict[str, UserContext], now: Callable[[], Any]) -> Iterator[str]:
    import os
    import socket
    import time

    from insightflow.integrations.sidecar import create_app
    from tests.integration.sidecar.server import running

    php = shutil.which("php")
    if php is None:
        raise FileNotFoundError("php is not installed")
    secret = "q" * 40
    app = create_app(client, secrets=[secret.encode()], now=now)
    with running(app) as sidecar:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = dict(os.environ)
        env.update(
            {
                "IF_SIDECAR_URL": sidecar,
                "IF_SIDECAR_SECRET": secret,
                "IF_TEST_USERS": json.dumps(
                    {
                        k: {
                            "tenantId": u.tenant_id,
                            "userId": u.user_id,
                            "roles": list(u.roles),
                            "timezone": u.timezone,
                            "locale": u.locale,
                        }
                        for k, u in users.items()
                    }
                ),
                "PHP_CLI_SERVER_WORKERS": "4",
            }
        )
        proc = subprocess.Popen(
            [php, "-S", f"127.0.0.1:{port}", str(PHP_HOST)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # php -S forks workers: stop the whole group
        )
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise RuntimeError("php -S did not start") from None
                    time.sleep(0.05)
            yield f"http://127.0.0.1:{port}"
        finally:
            import signal

            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(10)


HOSTS = {
    "fastapi": fastapi_host,
    "flask": flask_host,
    "django": django_host,
    "node": node_host,
    "php": php_host,
}
