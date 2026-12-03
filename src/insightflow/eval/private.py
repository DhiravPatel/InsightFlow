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
certified). A ``now`` without an offset (``2026-11-01``) is read in the principal's timezone.

With ``baseline`` (a previous ``outcomes.json``), a case that passed before and fails now is a
regression. A regression stays one until the case passes again, so the baseline may be the
report's own ``outcomes.json`` (each run rewrites it) without hiding a failure after one run.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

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
    now: datetime | date | None = None


def _localize(now: datetime | date | None, tz: str) -> datetime | None:
    """A pinned ``now`` without an offset is wall-clock time in the principal's timezone."""
    if now is None:
        return None
    if not isinstance(now, datetime):
        now = datetime(now.year, now.month, now.day)
    return now if now.tzinfo is not None else now.replace(tzinfo=ZoneInfo(tz))


def _case_id(c: PrivateCase) -> str:
    p = c.principal
    key = json.dumps(
        [c.question, p.tenant_id, p.user_id, sorted(p.roles), sorted(p.org_unit_ids),
         p.persona, p.locale, p.timezone, str(c.now)],
    )  # fmt: skip
    return "p_" + hashlib.sha256(key.encode()).hexdigest()[:12]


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
        for i, c in enumerate(doc.cases):
            where = f"{f.name}: cases.{i}" + (f" ({c.id})" if c.id else "")
            try:  # the whole principal is checked now, not mid-run
                c.principal.context()
                now = _localize(c.now, c.principal.timezone)
            except (ValidationError, InsightFlowError, ValueError, KeyError) as exc:
                msg = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
                raise PrivateCaseError(f"{where}: principal: {msg}") from None
            out.append(
                {
                    "case_id": c.id or _case_id(c),
                    "question": c.question,
                    "principal": c.principal.model_dump(mode="json"),
                    "expect": c.expect.model_dump(mode="json"),
                    "now": now,
                    "file": f.name,
                    "where": where,
                }
            )
    seen: dict[str, str] = {}
    for item in out:
        cid = str(item["case_id"])
        if cid in seen:
            raise PrivateCaseError(
                f"duplicate private case id {cid!r}: {seen[cid]} and {item['where']}"
            )
        seen[cid] = str(item["where"])
    if not out:
        raise PrivateCaseError(f"{directory.name!r} has no *.yaml case files")
    return out


def _read_baseline(path: Path) -> tuple[dict[str, bool], set[str]]:
    if not path.is_file():
        raise PrivateCaseError(f"baseline {path.name!r} not found")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        before = {str(o["case_id"]): bool(o["passed"]) for o in doc["outcomes"]}
        still = {str(x) for x in doc.get("regressions", [])}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PrivateCaseError(
            f"baseline {path.name!r} is not an eval-private outcomes.json ({type(exc).__name__})"
        ) from None
    return before, still


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o600)


def run(
    client: InsightFlow,
    directory: Path,
    out_dir: Path,
    *,
    baseline: Path | None = None,
    now: datetime | date | None = None,
    fit_calibration: Path | None = None,
) -> dict[str, Any]:
    """``fit_calibration``: also fit a confidence calibration on these cases (ACC-M16) and
    write it there for ``insightflow calibration install``. The cases then run with no
    calibration, so their scores are the raw ones a calibration maps."""
    cases = load_cases(directory)
    prior = _read_baseline(baseline) if baseline is not None else None  # before any write
    outcomes = []
    with sandbox(client) as sb:
        if fit_calibration is not None and sb._service is not None:
            sb._service.calibration = None
        for c in cases:  # one at a time so each case can pin its own "now"
            when = c["now"] or _localize(now, c["principal"]["timezone"])
            outcomes += evaluate(sb, [c], now=when)
    report = summarize(outcomes)
    if fit_calibration is not None:
        report["calibration"] = _fit(outcomes, fit_calibration)
    regressions: list[str] = []
    if prior is not None:
        before, still = prior
        regressions = sorted(
            o.case_id
            for o in outcomes
            if not o.passed and (before.get(o.case_id) or o.case_id in still)
        )
    report["regressions"] = regressions
    report["files"] = sorted({c["file"] for c in cases})
    if not out_dir.exists():  # only a directory we create is made owner-only
        out_dir.mkdir(parents=True)
        os.chmod(out_dir, 0o700)
    elif not out_dir.is_dir():
        raise PrivateCaseError(f"--out {out_dir.name!r} is not a directory")
    for name, text in (
        ("outcomes.json", json.dumps(report, indent=2, sort_keys=True, default=str) + "\n"),
        ("report.md", render(report, cases)),
    ):
        try:
            _write_private(out_dir / name, text)
        except OSError as exc:
            raise PrivateCaseError(f"cannot write {name}: {exc.strerror}") from None
    return report


def _fit(outcomes: list[Any], path: Path) -> dict[str, Any]:
    from insightflow.confidence.calibration import MIN_FAILURES, MIN_SUPPORT, Calibration

    def family(route: str) -> str:
        return "semantic" if route in ("semantic", "verified_query", "cache") else route

    samples = [
        (family(o.route), float(o.score), int(o.passed))
        for o in outcomes
        if o.status in ("answered", "partial") and o.score is not None
    ]
    cal = Calibration.fit(samples)
    cal.source = f"private cases ({len(samples)} answers)"
    fitted = sorted(cal.blocks)
    if fitted:
        try:
            _write_private(path, cal.to_json(cases=len(outcomes)) + "\n")
        except OSError as exc:
            raise PrivateCaseError(f"cannot write {path.name}: {exc.strerror}") from None
    return {
        "routes_fitted": fitted,
        "support": cal.support,
        "ece": cal.ece_by_route,
        "written": str(path) if fitted else None,
        "needs": f">= {MIN_SUPPORT} answers and >= {MIN_FAILURES} wrong ones per route",
    }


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
