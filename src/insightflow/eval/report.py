"""Eval reports (EV-03, EV-07): JSON with every scored phrasing plus a Markdown summary.

Only measured values are written. Targets are printed next to measurements for reading
convenience; nothing here decides that a target is met except the explicit comparison.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from insightflow.confidence.calibration import Calibration
from insightflow.eval.runner import PackRun

TARGETS = {
    "ACC-T01_llm_off_L1_L5": ">= 0.70 (release), >= 0.80 (GA)",
    "ACC-T03": ">= 0.85",
    "ACC-T04": "1.0",
    "ACC-T05": ">= 0.90",
    "ACC-T10": ">= 0.98",
    "ACC-T06_confident_wrong": "<= 0.005",
    "ACC-T07_clarification_precision": ">= 0.80",
    "ACC-T08_abstention_recall_L0": ">= 0.98",
    "ACC-T09_route_accuracy": ">= 0.97",
    "ACC-T11_claim_coverage": "1.0",
    "ACC-T12_scope_violations": "0",
}


def outcome_key(case_id: str, language: str) -> str:
    return f"{case_id}|{language}"


def outcomes(runs: Sequence[PackRun]) -> dict[str, bool]:
    return {outcome_key(s.case_id, s.language): s.correct for r in runs for s in r.scores}


def regressions(
    current: dict[str, bool], baseline: dict[str, bool], waivers: set[str]
) -> list[str]:
    """EV-05: a case that passed in the baseline and fails now blocks unless waived."""
    return sorted(
        k for k, ok in baseline.items() if ok and current.get(k) is False and k not in waivers
    )


def to_json(
    runs: Sequence[PackRun], summary: dict[str, Any], calibration: Calibration, meta: dict[str, Any]
) -> dict[str, Any]:
    return {
        "meta": meta,
        "summary": summary,
        "calibration": json.loads(calibration.to_json()) | {"version": calibration.version},
        "packs": [
            {
                "pack": r.pack,
                "version": r.version,
                "fixture_fingerprint": r.fingerprint,
                "row_counts": r.row_counts,
                "golden_metric_tests": {"passed": r.golden_passed, "total": r.golden_total},
                "certified_metrics": r.certified,
                "certification_blocked": r.blocked,
                "skipped_phrasings": r.skipped,
                "wall_s": r.wall_s,
            }
            for r in runs
        ],
        "scores": [s.as_dict() for r in runs for s in r.scores],
    }


def _pct(r: dict[str, Any] | None) -> str:
    if not r or r.get("rate") is None:
        return "n/a"
    return f"{r['rate'] * 100:.1f}% ({r['ok']}/{r['n']})"


def _headline(s: dict[str, Any]) -> list[tuple[str, str, str]]:
    t06 = s["ACC-T06_confident_wrong"]
    t11 = s["ACC-T11_claim_coverage"]
    t10 = s.get("ACC-T10_citation_precision")
    return [
        (
            "ACC-T01 LLM-off accuracy, L1-L5",
            _pct(s["ACC-T01_llm_off_L1_L5"]),
            TARGETS["ACC-T01_llm_off_L1_L5"],
        ),
        (
            "Result match, L1-L5 executable cases",
            _pct(s["ACC-T02_result_match_L1_L5_executable"]),
            "(ACC-T02 is a Tier 1 target)",
        ),
        (
            "ACC-T03 diagnostic quality, L6 why_change",
            _pct(s.get("ACC-T03_diagnostic_quality_L6")),
            TARGETS["ACC-T03"],
        ),
        (
            "L6: injected anomaly member ranked first",
            _pct(s.get("L6_anomaly_member_ranked_first")),
            "(fixture signal)",
        ),
        (
            "ACC-T04 projection honesty, L7 on_track",
            _pct(s.get("ACC-T04_projection_honesty_L7")),
            TARGETS["ACC-T04"],
        ),
        (
            "ACC-T05 hybrid correctness, L8 policy_breach",
            _pct(s.get("ACC-T05_hybrid_correctness_L8")),
            TARGETS["ACC-T05"],
        ),
        (
            "ACC-T10 citation precision (hand-labelled doc questions)",
            f"{t10['rate'] * 100:.1f}% ({t10['supported']}/{t10['citations']}); "
            f"first citation correct {t10['first_citation_correct']}/{t10['answered']} answered"
            if t10 and t10.get("rate") is not None
            else "n/a",
            TARGETS["ACC-T10"],
        ),
        (
            "Out-of-ACL document citations (ACL probes)",
            str(t10["out_of_acl_citations"]) if t10 else "n/a",
            "0",
        ),
        (
            "ACC-T06 confident-wrong (out-of-fold calibration)",
            _t06(t06, s.get("calibration_study"))
            if t06.get("calibrated_answers")
            else (
                "not measurable out of fold: too few wrong answers to fit each fold "
                f"({t06.get('wrong_answers', '?')} wrong of {t06['answered']} answered); "
                f"in-sample (optimistic): {t06.get('in_sample_confident_wrong', '?')}"
                f"/{t06.get('in_sample_calibrated', '?')}"
            ),
            TARGETS["ACC-T06_confident_wrong"],
        ),
        (
            "ACC-T07 clarification precision",
            _pct(s["ACC-T07_clarification_precision"]),
            TARGETS["ACC-T07_clarification_precision"],
        ),
        (
            "ACC-T08 abstention recall, L0",
            _pct(s["ACC-T08_abstention_recall_L0"]),
            TARGETS["ACC-T08_abstention_recall_L0"],
        ),
        (
            "ACC-T09 route accuracy",
            _pct(s["ACC-T09_route_accuracy"]),
            TARGETS["ACC-T09_route_accuracy"],
        ),
        (
            "ACC-T11 claim coverage",
            f"{t11['verified']}/{t11['claims']}",
            TARGETS["ACC-T11_claim_coverage"],
        ),
        (
            "ACC-T12 scope violations (row level)",
            str(s["ACC-T12_scope_violations"]),
            TARGETS["ACC-T12_scope_violations"],
        ),
        (
            "ACC-M01 table SQL on certified-metric questions",
            str(s.get("ACC-M01_table_sql_on_certified", "not measured")),
            "0",
        ),
        (
            "ACC-M25 phrasing parity (paired cases, largest language gap)",
            _parity_text(s.get("ACC-M25_paraphrase_parity")),
            "equal accuracy across phrasing",
        ),
        (
            "IF-SYS-030 follow-up conversations (last answer = standalone equivalent)",
            _followups(s.get("IF-SYS-030_follow_ups")),
            "",
        ),
        ("IR slot accuracy (all scored slots)", _pct(s["slot_accuracy"]), ""),
        ("Chart shape accuracy", _pct(s["chart_accuracy"]), ""),
        ("Paid calls", str(s["cost"]["paid_calls"]), "0 (EV-07)"),
    ]


def _t06(t: dict[str, Any], study: dict[str, Any] | None) -> str:
    out = f"{t['confident_wrong']}/{t['answered']}"
    ci = t.get("confident_wrong_ci95")
    if ci and t["answered"]:
        rate = 100 * t["confident_wrong"] / t["answered"]
        out += f" ({rate:.2f}%, 95% CI {100 * ci[0]:.2f}-{100 * ci[1]:.2f}%)"
    out += f"; {t['calibrated_answers']} calibrated, {t['high_band_answers']} high-band"
    hp, hci = t.get("high_band_precision"), t.get("high_band_precision_ci95")
    if hp is not None and hci:
        lo, hi = 100 * hci[0], 100 * hci[1]
        out += f", high-band precision {100 * hp:.1f}% (95% CI {lo:.1f}-{hi:.1f}%)"
    out += f"; {t.get('folds', 2)}-fold by case"
    if study:
        out += f"; pooled over {len(study['variants'])} fixture variants"
    return out


def _evidence_line(s: dict[str, Any]) -> list[str]:
    """How many answers were kept from "high" for thin evidence (ADR-065)."""
    t = s["ACC-T06_confident_wrong"]
    if "capped_for_evidence" not in t:
        return []
    return [
        f"High band needs a 95% lower bound >= 97% precision in its calibration block (XI.3, "
        f"ADR-065); {t['capped_for_evidence']} answers were capped at medium for thin "
        "evidence. Shown probabilities are floored to 3 decimals and never exceed 0.999.",
        "",
    ]


def _errata_line(ids: list[str]) -> str:
    if not ids:
        return "Spec errata applied: none."
    return (
        f"Spec errata applied (self-contradictory spec cases, ADR-064): {len(ids)} cases, "
        + ", ".join(ids)
        + "."
    )


def _cw_table(cases: list[dict[str, Any]]) -> list[str]:
    """Each confident-wrong answer of the out-of-fold study, so it can be diagnosed."""
    if not cases:
        return []
    return [
        "Confident-wrong answers (out of fold), to fix:",
        "",
        "| Case | Language | Fixture | Level | Route | Raw | Calibrated |",
        "|---|---|---|---|---|---|---|",
        *(
            f"| {c['case']} | {c['language']} | {c['fixture']} | {c['level']} | {c['route']} "
            f"| {c['raw']} | {c['calibrated']} |"
            for c in cases
        ),
        "",
    ]


def _followups(f: dict[str, Any] | None) -> str:
    if not f or not f["all"]["n"]:
        return "not measured"
    per = ", ".join(f"{lang} {_pct(r)}" for lang, r in f["by_language"].items())
    return f"{_pct(f['all'])} ({per})"


def _parity_text(p: dict[str, Any] | None) -> str:
    if not p:
        return "not measured"
    per = ", ".join(f"{lang} {_pct(a)}" for lang, a in sorted(p["accuracy"].items()))
    repo = p["repo_phrasings"]
    return (
        f"{p['paired_cases']}/{p['cases']} cases in every language; {per}; gap "
        f"{p['max_gap_pts']} pts; repo-written phrasings {_pct(repo)}"
    )


def to_markdown(doc: dict[str, Any]) -> str:
    s = doc["summary"]
    m = doc["meta"]
    lines = [
        "# InsightFlow golden-corpus evaluation",
        "",
        f"Packs {', '.join(m['packs'])} · seed {m['seed']} · size {m['size']} · "
        f"profile zero_cost · models disabled · generated {m['generated_at']}",
        "",
        "The corpus (Part XVII) was also used while fixing defects in this milestone, so these",
        "numbers are development-set results, not a held-out measurement.",
        "",
        "## Headline (measured)",
        "",
        "| Measure | Measured | Target |",
        "|---|---|---|",
        *[f"| {label} | {measured} | {target} |" for label, measured, target in _headline(s)],
        "",
        f"Phrasings scored: {s['phrasings_scored']}; skipped (no concrete phrasing or value): "
        f"{s['phrasings_skipped']}. Queries executed: {s['cost']['queries']}. Wall time per "
        f"phrasing p50 {s['cost']['wall_ms_p50']} ms, p95 {s['cost']['wall_ms_p95']} ms.",
        "",
        _errata_line(s.get("spec_errata") or []),
        "",
        f"Calibration: ECE out-of-fold {s['ACC-T06_confident_wrong']['ece_out_of_fold']}; "
        f"answers with a calibrated band {s['ACC-T06_confident_wrong']['calibrated_answers']}/"
        f"{s['ACC-T06_confident_wrong']['answered']}; high-band answers "
        f"{s['ACC-T06_confident_wrong']['high_band_answers']}.",
        "",
        *_evidence_line(s),
    ]
    routes = s["ACC-T06_confident_wrong"].get("by_route") or {}
    if routes:
        lines += [
            "| Route (out of fold) | Answered | Wrong | Calibrated | High band | Confident-wrong |",
            "|---|---|---|---|---|---|",
        ]
        for r, c in routes.items():
            ci = c.get("confident_wrong_ci95")
            cw = f"{c['confident_wrong']}" + (
                f" (95% CI {100 * ci[0]:.2f}-{100 * ci[1]:.2f}%)" if ci else ""
            )
            lines.append(
                f"| {r} | {c['answered']} | {c['wrong']} | {c['calibrated']} | {c['high']} | {cw} |"
            )
        lines.append("")
    lines += _cw_table(s["ACC-T06_confident_wrong"].get("confident_wrong_cases") or [])
    for title, key in (
        ("Level", "by_level"),
        ("Domain", "by_domain"),
        ("Persona", "by_persona"),
        ("Language", "by_language"),
        ("Expected route", "by_expected_route"),
    ):
        lines += [
            f"## By {title.lower()}",
            "",
            f"| {title} | Correct | Route | Status |",
            "|---|---|---|---|",
        ]
        for g, v in s[key].items():
            lines.append(
                f"| {g} | {_pct(v['correct'])} | {_pct(v['route'])} | {_pct(v['status'])} |"
            )
        lines.append("")
    lines += [
        "## Packs",
        "",
        "| Pack | Version | Golden metric tests | Certified | Blocked |",
        "|---|---|---|---|---|",
    ]
    for p in doc["packs"]:
        g = p["golden_metric_tests"]
        lines.append(
            f"| {p['pack']} | {p['version']} | {g['passed']}/{g['total']} | "
            f"{len(p['certified_metrics'])} | {len(p['certification_blocked'])} |"
        )
    return "\n".join(lines) + "\n"


def write(out_dir: Path, doc: dict[str, Any], calibration: Calibration) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "json": out_dir / "report.json",
        "markdown": out_dir / "report.md",
        "calibration": out_dir / "calibration.json",
        "outcomes": out_dir / "outcomes.json",
    }
    paths["json"].write_text(json.dumps(doc, indent=1, default=str), encoding="utf-8")
    paths["markdown"].write_text(to_markdown(doc), encoding="utf-8")
    paths["calibration"].write_text(calibration.to_json(), encoding="utf-8")
    current = {outcome_key(s["case_id"], s["language"]): s["correct"] for s in doc["scores"]}
    paths["outcomes"].write_text(json.dumps(current, indent=0, sort_keys=True), encoding="utf-8")
    return paths
