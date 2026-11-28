"""Example FastAPI host (T1, embedded). Demo login only: see examples/shared/README.md."""

from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse

from insightflow import InsightFlow, UserContext
from insightflow.integrations.fastapi import router

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent / "shared"
BUNDLE = HERE.parents[1] / "packages" / "ui" / "dist" / "insight-ask.js"
USERS = {
    k: UserContext(**v) for k, v in json.loads(Path(os.environ["IF_USERS"]).read_text()).items()
}

client = InsightFlow.from_config(os.environ["IF_CONFIG"]).open()
app = FastAPI()


def session_user(request: Request) -> UserContext | None:
    return USERS.get(request.cookies.get("demo_user", ""))  # a real host: its own session


app.include_router(router(client, session_user), prefix="/insights")


@app.get("/login")
def login(request: Request) -> RedirectResponse:
    who = request.query_params.get("as", "")
    resp = RedirectResponse("/", status_code=303)
    if who in USERS:
        resp.set_cookie("demo_user", who, httponly=False, samesite="lax")
    return resp


@app.get("/")
def index() -> FileResponse:
    return FileResponse(SHARED / "index.html")


@app.get("/static/insight-ask.js")
def bundle() -> FileResponse:
    return FileResponse(BUNDLE, media_type="text/javascript")


@app.get("/static/who.js")
def who() -> FileResponse:
    return FileResponse(SHARED / "who.js", media_type="text/javascript")
