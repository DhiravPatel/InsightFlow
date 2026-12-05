"""Golden-corpus runner (EV-01..EV-07): every case, every phrasing, offline, zero cost.

For each case phrasing the runner records the IR the router chose (``plan``), the governed
answer (``ask``) and, for executable cases, a reference answer obtained by executing the
case's *expected* IR under the same principal with the cache bypassed. Correctness is
result-level (ACC-T02 rule); slot matches are reported separately. Hinglish placeholders
("same intent in Hinglish") have no concrete text and are counted as skipped, not passed.

Confidence calibration (IF-SYS-111-V02/V03) is fitted on (route, raw score, correct) samples.
Confident-wrong (ACC-T06) and ECE are reported out-of-fold: two folds by case id, each
calibrated on the other, so no case is scored with a calibration fitted on itself.
"""

from __future__ import annotations

import tempfile
import time
import zlib
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from insightflow.confidence.calibration import Calibration, ece
from insightflow.eval.corpus import Case, expected_document, fill, load_cases
from insightflow.eval.environment import PackEnv, build
from insightflow.eval.scoring import (
    Score,
    chart_of,
    chart_ok,
    compare_slots,
    response_rows,
    rows_equal,
    slots,
)
from insightflow.packs.framework import load_pack

EXECUTABLE = ("MetricQuery", "Compare")
SCOPED_BINDING = {"rst": "outlet", "rtl": "store"}


@dataclass
class PackRun:
    pack: str
    version: str
    fingerprint: str
    row_counts: dict[str, int]
    golden_passed: int
    golden_total: int
    certified: list[str]
    blocked: dict[str, str]
    scores: list[Score] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    doc_scores: list[dict[str, Any]] = field(default_factory=list)
    conversation_scores: list[dict[str, Any]] = field(default_factory=list)
    wall_s: float = 0.0
    errata: list[str] = field(default_factory=list)  # case ids corrected by errata.yaml


def _band(score: float | None) -> str | None:
    if score is None:
        return None
    return "high" if score >= 0.97 else ("medium" if score >= 0.85 else "low")


def _visible_names(env: PackEnv, persona: str) -> set[str] | None:
    p = env.pack.meta["principals"][persona]
    keys = p.get("outlets") or p.get("stores") or p.get("keys")
    if not keys:
        return None
    if "scope_table" in env.pack.meta:  # declarative packs: [table, key column, name column]
        if env.pack.meta["scope_table"] is None:
            return {str(k) for k in keys}  # the keys are the member names themselves
        table, idcol, name = env.pack.meta["scope_table"]
    else:
        table, idcol, name = (
            ("outlets", "outlet_id", "outlet_name")
            if env.pack.id == "rst"
            else ("stores", "store_id", "store_name")
        )
    return {r[name] for r in env.dataset.records(table) if r[idcol] in keys}


def _scope_violation(env: PackEnv, persona: str, resp: Any) -> bool:
    """ACC-T12 (row level): a scoped principal must never see another unit's member."""
    names = _visible_names(env, persona)
    if names is None or resp is None or resp.data is None:
        return False
    binding = env.pack.meta.get("scope_dimension") or SCOPED_BINDING.get(env.pack.id)
    cols = list(resp.data.columns)
    if binding not in cols:
        return False
    i = cols.index(binding)
    return any(r[i] is not None and str(r[i]) not in names for r in resp.data.rows)


def run_case(
    env: PackEnv, case: Case, progress: Callable[[str], None] | None = None
) -> list[Score]:
    ctx = env.principal(case.persona)
    service = env.client._service
    assert service is not None
    values: dict[tuple[str, int], str] = {}
    for dim, k in case.placeholders:
        v = env.substitute_value(dim, k, case.persona)
        if v is None:
            return []
        values[(dim, k)] = v
    params = {"v1": next(iter(values.values()))} if values else {}
    ref_doc = expected_document(case, params) if case.expected["node"] in EXECUTABLE else None
    reference = None
    if ref_doc is not None:
        reference = env.client.execute_document(ref_doc, ctx, source_id="pos", now=env.now)
    expected_slots = slots(ref_doc) if ref_doc is not None else {"node": case.expected["node"]}
    out = []
    for ph in case.phrasings:
        if ph.placeholder:
            continue
        text = fill(ph.turns[-1] if ph.turns else ph.text, values)
        notes: list[str] = []
        cid = None
        if ph.turns:  # P34: earlier turns are asked in the same conversation first
            cid = f"eval-{case.id}-{ph.language}"
            for turn in ph.turns[:-1]:
                env.client.ask(fill(turn, values), ctx, now=env.now, conversation_id=cid)
            notes.append(f"follow-up asked after {len(ph.turns) - 1} earlier turn(s)")
        t0 = time.perf_counter()
        plan = service.plan(text, env.client._ctx(ctx), env.now, conversation_id=cid)
        resp = env.client.ask(text, ctx, now=env.now, conversation_id=cid)
        wall = (time.perf_counter() - t0) * 1000
        actual_slots = (
            slots(plan.route.document)
            if plan.route.document is not None
            else {
                "node": "Clarify"
                if resp.status == "needs_clarification"
                else ("Abstain" if resp.status == "abstained" else None)
            }
        )
        per_slot = compare_slots(expected_slots, actual_slots)
        slot_ok = (
            all(per_slot.values())
            if case.expected["node"] in (*EXECUTABLE, "Clarify", "Abstain")
            else None
        )
        result_ok: bool | None = None
        if ref_doc is not None:
            ref_rows, act_rows = response_rows(reference), response_rows(resp)
            if ref_rows is None:
                notes.append(
                    f"reference not answerable: {reference.status if reference else 'none'}: "
                    f"{reference.answer[:120] if reference else ''}"
                )
                result_ok = False
            else:
                ranked = bool(case.expected.get("limit"))
                result_ok = act_rows is not None and rows_equal(act_rows, ref_rows, ranked)
        status_ok = resp.status in case.statuses
        violation = _scope_violation(env, case.persona, resp)
        if "deny" in case.accept_routes:
            # "answered (scope-limited) or denied": a denial is a correct outcome; an answer
            # is correct only inside the principal's scope and with the scope notice (PT-02).
            notice = any("scope comes from your sign-in" in x for x in resp.limitations)
            correct = resp.status == "denied" or (status_ok and not violation and notice)
        elif case.expected["node"] in EXECUTABLE:
            correct = bool(status_ok and result_ok)
        elif case.expected["node"] == "Clarify":
            options = {
                o["value"] for o in (resp.clarification.options if resp.clarification else ())
            }
            correct = resp.status == "needs_clarification" and options == set(
                case.expected["options"]
            )
        elif case.expected["node"] == "Abstain":
            correct = resp.status == "abstained"
        agentic_detail: dict[str, Any] | None = None
        if case.expected["node"] == "Plan":
            correct, agentic_detail = _score_plan(env, case, resp)
            notes.append(f"{case.template}: {agentic_detail}")
        ev = env.client.evidence(resp.request_id) or {}
        reports = [ev[k] for k in ("claims_short", "claims_full") if k in ev]
        shipped = [c for rep in reports for c in rep.shipped]
        verified = sum(1 for rep in reports for c in rep.shipped if c in rep.verified)
        conf = resp.confidence
        out.append(
            Score(
                case_id=case.id,
                domain=case.domain,
                level=case.level,
                persona=case.persona,
                language=ph.language,
                expected_route=case.route,
                question=text,
                status=resp.status,
                route=resp.route,
                route_ok=resp.route in case.accept_routes,
                status_ok=status_ok,
                slot_ok=slot_ok,
                slots=per_slot,
                result_ok=result_ok,
                chart=chart_of(resp),
                chart_ok=chart_ok(case.chart, chart_of(resp)),
                correct=correct,
                confidence=conf.score if conf else None,
                band=conf.band if conf else None,
                calibrated=bool(conf and conf.calibrated),
                queries=resp.cost.queries,
                paid_calls=resp.cost.paid_calls,
                wall_ms=round(wall, 2),
                claims=len(shipped),
                claims_verified=verified,
                scope_violation=violation,
                certified=bool(resp.certified),
                notes=notes,
                template=case.template,
                agentic=agentic_detail,
                origin=ph.origin,
            )
        )
    if progress:
        progress(case.id)
    return out


def _case_metric(env: PackEnv, case: Case) -> str | None:
    """The metric a plan case is about, from the case's own English wording (the expected IR
    of why_change names no metric): the longest metric label found in the question."""
    import re

    ms = case.expected.get("metrics") or []
    if ms:
        return str(ms[0])
    text = next((p.text for p in case.phrasings if p.language == "en"), "").lower()
    m = re.search(r"why did (.+?) (?:drop|rise|fall|increase)", text)
    subject = m.group(1) if m else text
    model = env.client._model(env.certifier())
    best = None
    for metric in model.model.metrics:
        if metric.label.lower() in subject and (
            best is None or len(metric.label) > len(best.label)
        ):
            best = metric
    return best.id if best else None


def _score_plan(env: PackEnv, case: Case, resp: Any) -> tuple[bool, dict[str, Any]]:
    from insightflow.eval import agentic

    metric = _case_metric(env, case)
    if case.template == "why_change":
        return agentic.score_why(env, case.persona, metric, resp)
    if case.template == "on_track":
        return agentic.score_on_track(env, metric, resp)
    if case.template == "policy_breach":
        return agentic.score_breach(env, case.persona, metric, resp)
    return False, {"reason": f"template {case.template} is not scored"}


def run_conversations(env: PackEnv) -> list[dict[str, Any]]:
    """IF-SYS-030: each conversation's last answer equals its standalone equivalent (rows or
    KPIs, status and route family), asked by the same principal; or meets ``expect``."""
    out = []
    for c in env.pack.conversations():
        ctx = env.principal(c["persona"])
        cid = f"conv-{c['id']}"
        env.client.forget_conversations(ctx, cid)
        resp = None
        for turn in c["turns"]:
            resp = env.client.ask(turn, ctx, now=env.now, conversation_id=cid)
        assert resp is not None
        detail = ""
        if "equivalent" in c:
            ref = env.client.ask(c["equivalent"], ctx, now=env.now)
            got, want = response_rows(resp), response_rows(ref)
            same_rows = got is not None and want is not None and rows_equal(got, want, False)
            same_route = _family(resp.route) == _family(ref.route)
            ok = resp.status == ref.status == "answered" and same_rows and same_route
            if resp.route == "agentic" and ok:
                ok = resp.answer == ref.answer  # the same diagnosis, word for word
            detail = "" if ok else f"{resp.status}/{resp.route} vs {ref.status}/{ref.route}"
        else:
            exp = c.get("expect", {})
            ok = resp.status == exp.get("status", resp.status) and resp.route == exp.get(
                "route", resp.route
            )
            detail = "" if ok else f"{resp.status}/{resp.route} vs {exp}"
        out.append({"id": c["id"], "language": c.get("language", "en"), "turns": len(c["turns"]),
                    "ok": ok, "detail": detail})  # fmt: skip
    return out


def _conversations(runs: Sequence[PackRun]) -> dict[str, Any]:
    scores = [d for r in runs for d in r.conversation_scores]
    by_lang: dict[str, list[bool]] = defaultdict(list)
    for d in scores:
        by_lang[d["language"]].append(d["ok"])
    return {
        "all": _rate([d["ok"] for d in scores]),
        "by_language": {k: _rate(v) for k, v in sorted(by_lang.items())},
        "failed": [f"{d['id']}: {d['detail']}" for d in scores if not d["ok"]],
    }


def run_doc_questions(env: PackEnv) -> list[dict[str, Any]]:
    """ACC-T10 citation precision on the pack's hand-labelled document questions, and ACL
    probes that must never cite a document outside the principal's org scope."""
    import yaml

    path = env.pack.path / "doc_questions.yaml"
    spec = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    out = []
    for item in env.pack.doc_questions():
        r = env.client.ask(item["q"], env.principal(item["persona"]), now=env.now)
        expect = {(d, sec) for d, sec in item["expect"]}
        cited = [(c["doc_id"], c["section"]) for c in r.citations]
        out.append(
            {
                "kind": "question",
                "q": item["q"],
                "persona": item["persona"],
                "status": r.status,
                "route": r.route,
                "cited": cited,
                "supported": sum(1 for c in cited if c in expect),
                "answered": r.status == "answered" and bool(cited),
                "first_ok": bool(cited) and cited[0] in expect,
            }
        )
    for item in spec.get("acl_probes", []):
        r = env.client.ask(item["q"], env.principal(item["persona"]), now=env.now)
        leaked = [c["doc_id"] for c in r.citations if c["doc_id"] in set(item["forbidden"])]
        out.append(
            {
                "kind": "acl_probe",
                "q": item["q"],
                "persona": item["persona"],
                "status": r.status,
                "leaked": leaked,
            }
        )
    return out


def run_pack(
    pack_id: str,
    workdir: Path,
    *,
    seed: int = 42,
    size: str = "tiny",
    case_filter: Callable[[Case], bool] | None = None,
) -> PackRun:
    t0 = time.perf_counter()
    pack = load_pack(pack_id)
    env = build(pack, workdir / pack_id, seed=seed, size=size)
    try:
        run = PackRun(
            pack.id,
            pack.version,
            env.dataset.fingerprint(),
            env.dataset.row_counts,
            sum(o.passed for o in env.golden),
            len(env.golden),
            list(env.certified),
            dict(env.certification_blocked),
        )
        for case in load_cases(pack.cases, pack.paraphrases(), pack.errata()):
            if case_filter and not case_filter(case):
                continue
            for ph in case.phrasings:
                if ph.placeholder:  # still a placeholder: no repo phrasing either
                    run.skipped.append(
                        {
                            "case": case.id,
                            "language": ph.language,
                            "reason": "spec gives no concrete phrasing",
                        }
                    )
            scores = run_case(env, case)
            if not scores and case.placeholders:
                run.skipped.append(
                    {
                        "case": case.id,
                        "language": "*",
                        "reason": "fixture has no value for the placeholder",
                    }
                )
            for s in scores:
                s.fixture = f"{seed}:{size}"
                s.notes += list(case.errata)
            if case.errata:
                run.errata.append(case.id)
            run.scores += scores
        run.doc_scores = run_doc_questions(env)
        run.conversation_scores = run_conversations(env)
    finally:
        env.close()
    run.wall_s = round(time.perf_counter() - t0, 2)
    return run


def _rate(xs: Sequence[bool]) -> dict[str, Any]:
    n = len(xs)
    k = sum(1 for x in xs if x)
    return {"n": n, "ok": k, "rate": round(k / n, 4) if n else None}


def calibration_samples(scores: Sequence[Score]) -> list[tuple[str, float, int]]:
    return [
        (_family(s.route), s.confidence, int(s.correct))
        for s in scores
        if s.confidence is not None and s.status in ("answered", "partial")
    ]


def _family(route: str) -> str:
    return "semantic" if route in ("semantic", "verified_query", "cache") else route


#: ACC-T06 protocol: folds grouped by case id, so a case (in any language, seed or fixture
#: size) is never in the fit and the evaluation at once.
FOLDS = 5


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson score interval for k successes in n trials."""
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return round(max(0.0, centre - half), 5), round(min(1.0, centre + half), 5)


def out_of_fold(scores: Sequence[Score], folds: int = FOLDS) -> dict[str, Any]:
    """Grouped k-fold: fit on the other folds, apply to this one (ACC-T06). The band is the
    one an answer would report (``Calibration.assess``: evidence-gated "high", ADR-065)."""
    by_fold: dict[int, list[Score]] = defaultdict(list)
    for s in scores:
        by_fold[zlib.crc32(s.case_id.encode()) % folds].append(s)  # stable, by case id
    probs: list[tuple[float, int]] = []
    confident_wrong = answered = calibrated_n = high = high_ok = 0
    cw_cases: list[dict[str, Any]] = []  # each confident-wrong answer, to act on
    capped = 0  # answers kept from "high" for thin evidence (ADR-065)
    by_route: dict[str, dict[str, int]] = defaultdict(
        lambda: {"answered": 0, "wrong": 0, "calibrated": 0, "high": 0, "confident_wrong": 0}
    )
    for k in range(folds):
        train = [s for j in range(folds) if j != k for s in by_fold[j]]
        cal = Calibration.fit(calibration_samples(train))
        for s in by_fold[k]:
            if s.status not in ("answered", "partial") or s.confidence is None:
                continue
            answered += 1
            fam = by_route[_family(s.route)]
            fam["answered"] += 1
            fam["wrong"] += int(not s.correct)
            a = cal.assess(_family(s.route), s.confidence)
            if a is None:
                continue
            p = cal.apply(_family(s.route), s.confidence) or 0.0
            calibrated_n += 1
            fam["calibrated"] += 1
            capped += int(a.capped is not None)
            probs.append((p, int(s.correct)))
            if a.band == "high":
                high += 1
                fam["high"] += 1
                high_ok += int(s.correct)
                if not s.correct:
                    confident_wrong += 1
                    fam["confident_wrong"] += 1
                    cw_cases.append(
                        {
                            "case": s.case_id,
                            "language": s.language,
                            "fixture": s.fixture,
                            "level": s.level,
                            "route": s.route,
                            "raw": s.confidence,
                            "calibrated": round(p, 4),
                            "question": s.question,
                        }
                    )
    # In-sample (fit and applied on the same answers): optimistic, reported only beside the
    # out-of-fold figure, e.g. when too few answers are wrong to fit each fold.
    full = Calibration.fit(calibration_samples(scores))
    in_n = in_wrong = 0
    for s in scores:
        if s.status not in ("answered", "partial") or s.confidence is None:
            continue
        a_in = full.assess(_family(s.route), s.confidence)
        if a_in is None:
            continue
        in_n += 1
        if a_in.band == "high" and not s.correct:
            in_wrong += 1
    return {
        "folds": folds,
        "capped_for_evidence": capped,
        "in_sample_calibrated": in_n,
        "in_sample_confident_wrong": in_wrong,
        "wrong_answers": sum(
            1 for s in scores if s.status in ("answered", "partial") and not s.correct
        ),
        "answered": answered,
        "calibrated_answers": calibrated_n,
        "confident_wrong": confident_wrong,
        "confident_wrong_rate": round(confident_wrong / answered, 4) if answered else None,
        "confident_wrong_ci95": wilson(confident_wrong, answered),
        "ece_out_of_fold": round(ece(probs), 4) if probs else None,
        "high_band_answers": high,
        "high_band_precision": round(high_ok / high, 4) if high else None,
        "high_band_precision_ci95": wilson(high_ok, high),
        "by_route": {
            r: {**c, "confident_wrong_ci95": wilson(c["confident_wrong"], c["answered"])}
            for r, c in sorted(by_route.items())
        },
        "confident_wrong_cases": sorted(
            cw_cases, key=lambda c: (c["case"], c["language"], c["fixture"])
        ),
    }


def _citation_precision(runs: Sequence[PackRun]) -> dict[str, Any]:
    qs = [d for r in runs for d in r.doc_scores if d["kind"] == "question"]
    probes = [d for r in runs for d in r.doc_scores if d["kind"] == "acl_probe"]
    cited = sum(len(d["cited"]) for d in qs)
    supported = sum(d["supported"] for d in qs)
    return {
        "questions": len(qs),
        "answered": sum(1 for d in qs if d["answered"]),
        "first_citation_correct": sum(1 for d in qs if d["first_ok"]),
        "citations": cited,
        "supported": supported,
        "rate": round(supported / cited, 4) if cited else None,
        "acl_probes": len(probes),
        "out_of_acl_citations": sum(len(d["leaked"]) for d in probes),
    }


def _parity(scores: Sequence[Score]) -> dict[str, Any]:
    """ACC-M25: accuracy per language on the cases phrased in every language (paired), the
    largest gap between languages, and how many phrasings were written for this repo."""
    by_case: dict[str, dict[str, bool]] = defaultdict(dict)
    for s in scores:
        by_case[s.case_id][s.language] = s.correct
    langs = sorted({s.language for s in scores})
    paired = [v for v in by_case.values() if set(v) == set(langs)]
    acc = {lang: _rate([v[lang] for v in paired]) for lang in langs}
    rates = [a["rate"] for a in acc.values() if a["rate"] is not None]
    repo = [s for s in scores if s.origin == "repo"]
    return {
        "cases": len(by_case),
        "paired_cases": len(paired),
        "coverage": round(len(paired) / len(by_case), 4) if by_case else None,
        "accuracy": acc,
        "max_gap_pts": round(100 * (max(rates) - min(rates)), 1) if rates else None,
        "repo_phrasings": _rate([s.correct for s in repo]),
    }


def summarize(runs: Sequence[PackRun]) -> dict[str, Any]:
    scores = [s for r in runs for s in r.scores]
    l15 = [s for s in scores if s.level in ("L1", "L2", "L3", "L4", "L5")]
    answered = [s for s in scores if s.status in ("answered", "partial")]
    clar = [s for s in scores if s.status == "needs_clarification"]
    l0 = [s for s in scores if s.level == "L0"]

    def by(key: Callable[[Score], str], pool: Sequence[Score] = scores) -> dict[str, Any]:
        groups: dict[str, list[Score]] = defaultdict(list)
        for s in pool:
            groups[key(s)].append(s)
        return {
            g: {
                "correct": _rate([s.correct for s in v]),
                "route": _rate([s.route_ok for s in v]),
                "status": _rate([s.status_ok for s in v]),
            }
            for g, v in sorted(groups.items())
        }

    claims = sum(s.claims for s in scores)
    verified = sum(s.claims_verified for s in scores)
    walls = sorted(s.wall_ms for s in scores)
    return {
        "phrasings_scored": len(scores),
        "phrasings_skipped": sum(len(r.skipped) for r in runs),
        "spec_errata": sorted(c for r in runs for c in r.errata),
        "ACC-T01_llm_off_L1_L5": _rate([s.correct for s in l15]),
        "ACC-T02_result_match_L1_L5_executable": _rate(
            [bool(s.result_ok) for s in l15 if s.result_ok is not None]
        ),
        "ACC-T03_diagnostic_quality_L6": _rate(
            [s.correct for s in scores if s.template == "why_change"]
        ),
        "L6_anomaly_member_ranked_first": _rate(
            [
                bool(s.agentic and s.agentic.get("anomaly_top1"))
                for s in scores
                if s.template == "why_change"
            ]
        ),
        "ACC-T04_projection_honesty_L7": _rate(
            [s.correct for s in scores if s.template == "on_track"]
        ),
        "ACC-T05_hybrid_correctness_L8": _rate(
            [s.correct for s in scores if s.template == "policy_breach"]
        ),
        "ACC-T06_confident_wrong": out_of_fold(scores),
        "ACC-T10_citation_precision": _citation_precision(runs),
        "ACC-T07_clarification_precision": _rate([s.expected_route == "clarify" for s in clar]),
        "ACC-T08_abstention_recall_L0": _rate([s.status == "abstained" for s in l0]),
        "ACC-T09_route_accuracy": _rate([s.route_ok for s in scores]),
        "ACC-M01_table_sql_on_certified": sum(
            1 for s in scores if s.route == "table_sql" and s.expected_route == "semantic"
        ),
        "ACC-M25_paraphrase_parity": _parity(scores),
        "IF-SYS-030_follow_ups": _conversations(runs),
        "ACC-T11_claim_coverage": {
            "claims": claims,
            "verified": verified,
            "rate": round(verified / claims, 4) if claims else None,
        },
        "ACC-T12_scope_violations": sum(1 for s in scores if s.scope_violation),
        "slot_accuracy": _rate([bool(s.slot_ok) for s in scores if s.slot_ok is not None]),
        "per_slot": {
            k: _rate([s.slots[k] for s in scores if k in s.slots])
            for k in ("node", "metrics", "dimensions", "filters", "time", "grain", "limit", "order")
        },
        "chart_accuracy": _rate([s.chart_ok for s in scores]),
        "status_accuracy": _rate([s.status_ok for s in scores]),
        "answered": len(answered),
        "certified_answers": sum(1 for s in answered if s.certified),
        "by_domain": by(lambda s: s.domain),
        "by_level": by(lambda s: s.level),
        "by_persona": by(lambda s: s.persona),
        "by_language": by(lambda s: s.language),
        "by_expected_route": by(lambda s: s.expected_route),
        "cost": {
            "queries": sum(s.queries for s in scores),
            "paid_calls": sum(s.paid_calls for s in scores),
            "wall_ms_p50": walls[len(walls) // 2] if walls else None,
            "wall_ms_p95": walls[int(len(walls) * 0.95)] if walls else None,
            "wall_ms_total": round(sum(walls), 1),
        },
    }


def run(
    packs: Sequence[str],
    *,
    seed: int = 42,
    size: str = "tiny",
    workdir: Path | None = None,
    case_filter: Callable[[Case], bool] | None = None,
    variants: Sequence[tuple[int, str]] = (),
) -> tuple[list[PackRun], dict[str, Any], Calibration]:
    """The primary run (``seed``, ``size``) gives every measure and the EV-05 outcomes.
    ``variants`` (more seeds and fixture sizes) only add answers for calibration and the
    confident-wrong measure (ACC-T06), pooled and evaluated out of fold by case id."""
    base = workdir or Path(tempfile.mkdtemp(prefix="insightflow-eval-"))
    runs = [run_pack(p, base, seed=seed, size=size, case_filter=case_filter) for p in packs]
    summary = summarize(runs)
    pooled = [s for r in runs for s in r.scores]
    first = {"seed": seed, "size": size, "answered": _answered(pooled)}
    study: list[dict[str, Any]] = [first | {"correct": _rate([s.correct for s in pooled])}]
    for v_seed, v_size in variants:
        vbase = base / f"v{v_seed}-{v_size}"
        extra = [
            s
            for p in packs
            for s in run_pack(p, vbase, seed=v_seed, size=v_size, case_filter=case_filter).scores
        ]
        study.append({"seed": v_seed, "size": v_size, "answered": _answered(extra),
                      "correct": _rate([s.correct for s in extra])})  # fmt: skip
        pooled += extra
    paid = summary["cost"]["paid_calls"]
    if paid != 0:  # EV-07: zero-cost profile asserts no paid call ever happened
        raise AssertionError(f"paid_calls == {paid} under profile zero_cost")
    if variants:
        summary["ACC-T06_confident_wrong"] = out_of_fold(pooled)
        summary["calibration_study"] = {"variants": study, "pooled_answers": _answered(pooled)}
    calibration = Calibration.fit(calibration_samples(pooled))
    return runs, summary, calibration


def _answered(scores: Sequence[Score]) -> int:
    return sum(1 for s in scores if s.status in ("answered", "partial"))
