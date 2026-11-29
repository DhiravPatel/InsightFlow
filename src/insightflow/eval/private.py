"""Private adopter cases (EV-06): ``./insightflow/eval/*.yaml``, run on the adopter's own host.

Adopters keep golden cases about *their* data next to their config; they never leave the host:
they are read from local files, run against the adopter's own sources in a sandbox (a copy of
the metadata store, answer cache off, see :func:`insightflow.improve.replay.sandbox`), and the
report is written to a local directory with owner-only permissions. Nothing is uploaded and
the release artefacts and bug reports never include them.

A case file::

    cases:
      - id: south_sales                      # optional; derived from the question otherwise
        question: net sales for the south region last month
        principal: {tenant_id: acme, user_id: area.south, roles: [area_manager],
                    timezone: Asia/Kolkata}
        expect: {metric_ids: [net_sales], dimensions: [], certified: true}
        now: 2026-11-01T09:00:00+05:30       # optional: pin relative periods for repeatability

Expectations are the corpus ones (status, route, metric_ids, dimensions, answer_contains,
certified). With ``baseline`` (a previous ``outcomes.json``), a case that passed before and
fails now is a regression.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from insightflow.api.client import InsightFlow
from insightflow.errors import InsightFlowError
from insightflow.improve.replay import Expect, Principal, evaluate, sandbox, summarize


class PrivateCaseError(InsightFlowError):
    code = "IF-EVAL-CASES"


class PrivateCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:-]{1,80}$")
    question: str = Field(min_length=1, max_length=2000)
    principal: Principal
    expect: Expect = Field(default_factory=Expect)
    now: datetime | None = None


class CaseFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    cases: tuple[PrivateCase, ...] = Field(min_length=1, max_length=5000)


def load_cases(directory: Path) -> list[dict[str, Any]]:
    if not directory.is_dir():
        raise PrivateCaseError(f"no private case directory {directory.name!r}")
    out: list[dict[str, Any]] = []
    for f in sorted(directory.glob("*.yaml")):
        try:
            doc = CaseFile.model_validate(yaml.safe_load(f.read_text(encoding="utf-8")) or {})
        except (yaml.YAMLError, ValidationError) as exc:
            first = (
                exc.errors()[0]
                if isinstance(exc, ValidationError)
                else {"loc": (), "msg": "invalid YAML"}
            )
            raise PrivateCaseError(
                f"{f.name}: {'.'.join(map(str, first['loc']))}: {first['msg']}"
            ) from None
        for c in doc.cases:
            cid = (
                c.id
                or "p_"
                + hashlib.sha256(f"{c.question}|{c.principal.user_id}".encode()).hexdigest()[:12]
            )
            out.append(
                {
                    "case_id": cid,
                    "question": c.question,
                    "principal": c.principal.model_dump(mode="json"),
                    "expect": c.expect.model_dump(mode="json"),
                    "now": c.now,
                    "file": f.name,
                }
            )
    ids = [c["case_id"] for c in out]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise PrivateCaseError(f"duplicate private case ids: {dup}")
    if not out:
        raise PrivateCaseError(f"{directory.name!r} has no *.yaml case files")
    return out


def run(
    client: InsightFlow,
    directory: Path,
    out_dir: Path,
    *,
    baseline: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    cases = load_cases(directory)
    outcomes = []
    with sandbox(client) as sb:
        for c in cases:  # one at a time so each case can pin its own "now"
            outcomes += evaluate(sb, [c], now=c["now"] or now)
    report = summarize(outcomes)
    regressions: list[str] = []
    if baseline is not None and baseline.is_file():
        before = {o["case_id"]: o["passed"] for o in json.loads(baseline.read_text())["outcomes"]}
        regressions = sorted(o.case_id for o in outcomes if before.get(o.case_id) and not o.passed)
    report["regressions"] = regressions
    report["files"] = sorted({c["file"] for c in cases})
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)
    for name, text in (
        ("outcomes.json", json.dumps(report, indent=2, sort_keys=True, default=str) + "\n"),
        ("report.md", render(report, cases)),
    ):
        path = out_dir / name
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o600)
    return report


def render(report: dict[str, Any], cases: list[dict[str, Any]]) -> str:
    q = {c["case_id"]: c["question"] for c in cases}
    acc = report["accuracy"]
    lines = [
        "# Private adopter cases (EV-06)",
        "",
        "Local report. These cases and this file stay on this host.",
        "",
        f"Cases: {report['cases']}, passed: {report['passed']}"
        + (f" ({100 * acc:.1f}%)" if acc is not None else "")
        + f", confident-wrong: {len(report['confident_wrong'])}"
        + f", regressions: {len(report['regressions'])}.",
        "",
        "| Case | Question | Result | Route | Detail |",
        "|---|---|---|---|---|",
    ]
    for o in report["outcomes"]:
        mark = (
            "pass"
            if o["passed"]
            else ("REGRESSION" if o["case_id"] in report["regressions"] else "fail")
        )
        lines.append(
            f"| {o['case_id']} | {q[o['case_id']].replace('|', '/')} | {mark} | {o['route']} "
            f"| {o['detail'].replace('|', '/')} |"
        )
    return "\n".join(lines) + "\n"
