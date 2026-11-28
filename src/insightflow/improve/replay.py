"""Corpus replay in a sandbox (IF-SYS-118-V04, ACC-M19).

A replay never touches live state. The metadata store (approvals, verified queries, value
index, fixes, corpus) is copied with SQLite's online backup, and a second engine is opened on
the copy with the answer cache **off**, so every case is computed afresh. Candidate fixes are
activated only inside the copy, and the copy is deleted afterwards.

A case passes when every expectation it states holds:

* ``status``: allowed statuses (default ``["answered", "partial"]``);
* ``route``: allowed routes;
* ``metric_ids``: the exact set of metrics the answer's IR used;
* ``dimensions``: the result's leading columns, in order;
* ``answer_contains``: a substring of the answer text;
* ``certified``: whether the answer must (or must not) be certified.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from insightflow.api.client import InsightFlow
from insightflow.api.response import AskResponse
from insightflow.context.user_context import UserContext


class Principal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: str
    user_id: str
    roles: tuple[str, ...] = ()
    org_unit_ids: tuple[str, ...] = ()
    persona: str | None = None
    locale: str = "en-IN"
    timezone: str = "UTC"

    def context(self) -> UserContext:
        return UserContext(**self.model_dump(), auth_source="cli")


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    status: tuple[str, ...] = ("answered", "partial")
    route: tuple[str, ...] = ()
    metric_ids: tuple[str, ...] | None = None
    dimensions: tuple[str, ...] | None = None
    answer_contains: str | None = Field(default=None, max_length=200)
    certified: bool | None = None


class GoldenCase(BaseModel):
    """IF-SYS-118-V03: every fix is judged by one of these."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    question: str = Field(min_length=1, max_length=2000)
    principal: Principal
    expect: Expect = Field(default_factory=Expect)


@dataclass(frozen=True, slots=True)
class Outcome:
    case_id: str
    passed: bool
    confident: bool
    score: float
    route: str
    status: str
    detail: str

    @property
    def confident_wrong(self) -> bool:
        return self.confident and not self.passed


def check(expect: Expect, resp: AskResponse, metric_ids: Sequence[str]) -> str:
    """'' when every expectation holds, else the first failed one."""
    if resp.status not in expect.status:
        return f"status {resp.status} not in {list(expect.status)}"
    if expect.route and resp.route not in expect.route:
        return f"route {resp.route} not in {list(expect.route)}"
    if expect.metric_ids is not None and sorted(metric_ids) != sorted(expect.metric_ids):
        return f"metrics {sorted(metric_ids)} != {sorted(expect.metric_ids)}"
    if expect.dimensions is not None:
        cols = list(resp.data.columns) if resp.data else []
        if cols[: len(expect.dimensions)] != list(expect.dimensions):
            return f"columns {cols} do not start with {list(expect.dimensions)}"
    if expect.answer_contains is not None and expect.answer_contains not in resp.answer:
        return f"answer does not contain {expect.answer_contains!r}"
    if expect.certified is not None and resp.certified != expect.certified:
        return f"certified is {resp.certified}"
    return ""


def evaluate(
    engine: InsightFlow, cases: Sequence[dict[str, Any]], *, now: datetime | None = None
) -> list[Outcome]:
    out = []
    for c in cases:
        case = GoldenCase.model_validate(
            {"question": c["question"], "principal": c["principal"], "expect": c["expect"]}
        )
        ctx = case.principal.context()
        resp = engine.ask(case.question, ctx, now=now)
        meta = engine.answer_meta(ctx, resp.request_id)
        detail = check(case.expect, resp, (meta or {}).get("metric_ids", []))
        band = resp.confidence.band if resp.confidence else "low"
        out.append(
            Outcome(
                c["case_id"],
                not detail,
                band == "high",
                resp.confidence.score if resp.confidence else 0.0,
                resp.route,
                resp.status,
                detail,
            )
        )
    return out


@contextmanager
def sandbox(engine: InsightFlow) -> Iterator[InsightFlow]:
    """A throwaway engine on a copy of ``engine``'s metadata store, answer cache off."""
    tmp = Path(tempfile.mkdtemp(prefix="insightflow-replay-"))
    try:
        copy = engine.backup(tmp / "catalog.db")
        doc = engine.config.config.model_dump(mode="json")
        doc["metadata"]["path"] = str(copy)
        doc["cache"]["max_mb"] = 0
        sb = InsightFlow.from_mapping({"insightflow": doc}, base_dir=engine.config.base_dir)
        sb.open()
        try:
            yield sb
        finally:
            sb.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def summarize(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    n = len(outcomes)
    passed = sum(o.passed for o in outcomes)
    return {
        "cases": n,
        "passed": passed,
        "accuracy": (passed / n) if n else None,
        "confident_wrong": sorted(o.case_id for o in outcomes if o.confident_wrong),
        "outcomes": [asdict(o) for o in outcomes],
    }
