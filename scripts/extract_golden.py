#!/usr/bin/env python3
"""Extract Part XVII golden cases for a pack into ``src/insightflow/packs/<id>/golden.yaml``.

Usage: ``python scripts/extract_golden.py rst rtl [--spec docs/spec/...md] [--check]``

The spec writes cases in a markdown pseudo-notation. This script keeps every field verbatim
(``*_text``) and adds a structured ``expected`` block the harness scores against. Nothing is
invented: unparseable parts stay text and are scored as such. ``--check`` fails when the
committed file differs from a fresh extraction (spec drift).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs" / "spec" / "InsightFlow_v2_Master_Specification.md"
HEAD = re.compile(r"^#### (GC-([A-Z]{3})-\d{4}) — (L\d) · ([a-z_]+) · route: (.+)$")
FIELD = re.compile(r"^- \*\*(.+?):\*\* ?(.*)$")
VERSION = 1


def section(text: str, code: str) -> str:
    start = text.index(f"\n## XVII.{code} ")
    nxt = text.find("\n## XVII.", start + 10)
    end = nxt if nxt != -1 else text.index("\n# Part XVIII", start)
    return text[start:end]


def _status(raw: str) -> list[str]:
    raw = raw.lower()
    out = [
        s for s in ("answered", "partial", "denied", "needs_clarification", "abstained") if s in raw
    ]
    return out or [raw.strip()]


def _route(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    m = re.match(r"agentic \((\w+)\)", raw)
    if m:
        return {"route": "agentic", "template": m.group(1), "accept": ["agentic"]}
    if raw.startswith("semantic (follow-up)"):
        return {
            "route": "semantic",
            "follow_up": True,
            "accept": ["semantic", "verified_query", "cache"],
        }
    if raw.startswith("semantic (scope-limited) or deny"):
        return {"route": "semantic", "accept": ["semantic", "verified_query", "cache", "deny"]}
    if raw == "semantic":
        return {"route": "semantic", "accept": ["semantic", "verified_query", "cache"]}  # ACC-T09
    return {"route": raw, "accept": [raw]}


def _flow(text: str) -> Any:
    """Parse the `{node: MetricQuery, metrics:[x], ...}` notation as YAML flow."""
    t = text.strip().strip("`")
    t = re.sub(r"\b(MetricQuery)\{", r"{node: \1, ", t)
    t = re.sub(r"\b([a-z_]+):(?=[^\s])", r"\1: ", t)
    t = re.sub(r"\bas_of: (\w+)", r"as_of_\1", t)  # point-in-time metrics: "time: as_of: now"
    return yaml.safe_load(t)


def _time(v: Any) -> str | None:
    return None if v in (None, "none") else str(v)


def _metric_query(d: dict[str, Any]) -> dict[str, Any]:
    dims = [str(x) for x in d.get("dims", []) or []]
    grain = d.get("grain")
    time_dims = [x for x in dims if x.startswith("time.")]
    if time_dims and not grain:
        grain = time_dims[0].split(".", 1)[1]
    order = []
    for o in d.get("order", []) or []:
        f, _, direction = str(o).partition(" ")
        order.append({"field": f, "dir": direction or "desc"})
    filters = []
    for f in d.get("filters", []) or []:
        m = re.match(r"([a-z_]+)\s*(=|!=)\s*:(\w+)", str(f))
        if m:
            filters.append(
                {
                    "dimension": m.group(1),
                    "op": "eq" if m.group(2) == "=" else "ne",
                    "param": m.group(3),
                }
            )
    limit = d.get("limit")
    return {
        "node": "MetricQuery",
        "metrics": [str(x) for x in d.get("metrics", []) or []],
        "dimensions": [x for x in dims if not x.startswith("time.")],
        "filters": filters,
        "time": _time(d.get("time")),
        "grain": str(grain) if grain and grain != "none" else "none",
        "order": order,
        "limit": int(limit) if isinstance(limit, int) else None,
        **({"scope": str(d["scope"])} if d.get("scope") else {}),
    }


def _expected(ir_text: str) -> dict[str, Any]:
    t = ir_text.strip().strip("`")
    node = re.match(r"\{node: (\w+)", t)
    kind = node.group(1) if node else "unknown"
    if kind == "Plan":
        m = re.search(r"template: (\w+)", t)
        return {
            "node": "Plan",
            "template": m.group(1) if m else None,
            "metrics": re.findall(r"MetricQuery\((\w+)", t),
        }
    if kind == "Clarify":
        slot = re.search(r"slot: (\w+)", t)
        opts = re.search(r"options: \[([^\]]*)\]", t)
        return {
            "node": "Clarify",
            "slot": slot.group(1) if slot else None,
            "options": [o.strip() for o in opts.group(1).split(",")] if opts else [],
        }
    if kind == "Abstain":
        rc = re.search(r"reason_code: (\w+)", t)
        return {"node": "Abstain", "reason_code": rc.group(1) if rc else None}
    try:
        d = _flow(t)
    except yaml.YAMLError:  # unparseable notation stays text and is not scored as IR
        return {"node": kind, "parse_error": True}
    if kind == "MetricQuery":
        return _metric_query(d)
    if kind == "Compare":
        mode = d.get("mode", "abs")
        return {
            "node": "Compare",
            "base": _metric_query(d["base"]),
            "other": _metric_query(d["other"]),
            "mode": [str(m) for m in mode] if isinstance(mode, list) else [str(mode)],
            "align_by": str(d.get("align_by", "period")),
        }
    return {"node": kind}


def _phrasings(fields: dict[str, str]) -> list[dict[str, Any]]:
    out = []
    for lang in ("en", "hinglish"):
        text = fields.get(f"Q ({lang})", "").strip()
        entry: dict[str, Any] = {"language": lang, "text": text}
        if text.startswith("(same intent in Hinglish"):
            entry["placeholder"] = True  # the spec gives no concrete Hinglish phrasing
        turns = re.findall(r"Turn \d+: (.+?)(?= Turn \d+:|$)", text)
        if turns:
            entry["turns"] = [x.strip() for x in turns]
        out.append(entry)
    return out


def _chart(raw: str) -> list[str]:
    return re.findall(r"\bS\d{1,2}\b", raw)


def parse(section_text: str) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    fields: dict[str, str] = {}

    def flush() -> None:
        if cur is None:
            return
        ir_text = fields.get("Expected IR", "")
        cur.update(
            {
                "phrasings": _phrasings(fields),
                "expected_ir_text": ir_text.strip("`"),
                "expected": _expected(ir_text),
                "defaults_echoed_text": fields.get("Defaults echoed", ""),
                "scope_text": fields.get("Scope", ""),
                "chart_text": fields.get("Chart", ""),
                "chart": _chart(fields.get("Chart", "")),
                "checks_text": fields.get("Checks", ""),
                "status_text": fields.get("Expected status", ""),
                "status": _status(fields.get("Expected status", "")),
                "certified_expected": "certified" in fields.get("Expected status", ""),
            }
        )
        cases.append(cur)

    for line in section_text.splitlines():
        h = HEAD.match(line)
        if h:
            flush()
            cid, domain, level, persona, route = h.groups()
            cur = {
                "id": cid,
                "domain": domain.lower(),
                "level": level,
                "persona": persona,
                "route_text": route,
                **_route(route),
            }
            fields = {}
            continue
        f = FIELD.match(line)
        if f and cur is not None:
            fields[f.group(1)] = f.group(2)
    flush()
    return cases


def render(code: str, spec_text: str) -> str:
    body = section(spec_text, code.upper())
    cases = parse(body)
    doc = {
        "source": {
            "spec": "docs/spec/InsightFlow_v2_Master_Specification.md",
            "section": f"XVII.{code.upper()}",
            "sha256": hashlib.sha256(body.encode()).hexdigest(),
            "extractor_version": VERSION,
            "cases": len(cases),
        },
        "cases": cases,
    }
    header = "# Generated by scripts/extract_golden.py from Part XVII. Do not edit by hand.\n"
    return header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120)


def _cell(row: str) -> list[str]:
    return [c.strip().strip("`") for c in row.strip().strip("|").split("|")]


def render_cards(code: str, spec_text: str) -> str:
    """Metric cards and dimensions of Part XVI.<code>: labels, synonyms and card fields, for
    pack lint (labels and synonyms in the model must cover the cards')."""
    start = spec_text.index(f"\n## XVI.{code} ")
    nxt = spec_text.find("\n## XVI.", start + 10)
    end = nxt if nxt != -1 else spec_text.index("\n## XVII.", start)
    sec = spec_text[start:end]
    metrics: dict[str, Any] = {}
    for m in re.finditer(rf"#### `{code}\.(\w+)` — (.+?)\n(.*?)(?=\n#### |\n### )", sec, re.S):
        fields = {}
        for row in m.group(3).splitlines():
            cells = _cell(row)
            if len(cells) == 2 and cells[0] not in ("Field", "---"):
                fields[cells[0]] = cells[1]
        syn = fields.get("Synonyms", "")
        metrics[m.group(1)] = {
            "label": m.group(2).strip(),
            "synonyms": [x.strip() for x in syn.split(",") if x.strip()],
            "aggregation": fields.get("Aggregation type"),
            "expression": fields.get("Expression template"),
            "default_filters": fields.get("Default filters"),
            "unit": fields.get("Unit"),
            "direction": fields.get("Direction"),
            "additive": fields.get("Additive across dimensions"),
        }
    dims: dict[str, Any] = {}
    dsec = re.search(r"### Dimensions\n(.*?)\n### ", sec, re.S)
    for row in dsec.group(1).splitlines() if dsec else []:
        cells = _cell(row)
        if len(cells) >= 4 and cells[0] not in ("ID",) and not cells[0].startswith("-"):
            dims[cells[0]] = {
                "label": cells[1],
                "column": cells[2],
                "synonyms": [x.strip() for x in cells[3].split(",") if x.strip()],
            }
    doc = {
        "source": {"section": f"XVI.{code}", "sha256": hashlib.sha256(sec.encode()).hexdigest()},
        "metrics": metrics,
        "dimensions": dims,
    }
    header = "# Generated by scripts/extract_golden.py from Part XVI. Do not edit by hand.\n"
    return header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("packs", nargs="+")
    ap.add_argument("--spec", type=Path, default=SPEC)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    spec_text = args.spec.read_text(encoding="utf-8")
    status = 0
    for code in args.packs:
        base = ROOT / "src" / "insightflow" / "packs" / code
        outputs = {
            base / "golden.yaml": render(code, spec_text),
            base / "cards.yaml": render_cards(code.upper(), spec_text),
        }
        for out, text in outputs.items():
            if args.check:
                if not out.is_file() or out.read_text(encoding="utf-8") != text:
                    print(f"{out}: differs from a fresh extraction", file=sys.stderr)
                    status = 1
            else:
                out.write_text(text, encoding="utf-8")
                print(f"wrote {out}")
    return status


if __name__ == "__main__":
    sys.exit(main())
