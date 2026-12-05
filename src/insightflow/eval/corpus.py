"""Golden cases (EV-02) and the expected-IR builder.

Cases come from ``packs/<id>/golden.yaml`` (extracted from Part XVII). The spec names time
windows with tokens; :data:`TIME_TOKENS` fixes their meaning once (ADR-027) so the reference
IR is unambiguous. ``{value:dim#k}`` placeholders are resolved per principal at run time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

from insightflow.ir.document import IRDocument, parse_document

#: token -> (unit, offset, count, to_date). "last N <unit>s" includes the current partial
#: period, which is why GC-*-0005 expects "last partial period flagged" (ADR-027).
TIME_TOKENS: dict[str, tuple[str, int, int, bool]] = {
    "today": ("day", 0, 1, False),
    "yesterday": ("day", -1, 1, False),
    "last_week": ("week", -1, 1, False),
    "last_month": ("month", -1, 1, False),
    "month_before_last": ("month", -2, 1, False),
    "last_30_days": ("day", 0, 30, False),
    "last_12_weeks": ("week", 0, 12, False),
    "last_12_months": ("month", 0, 12, False),
    "this_week_to_date": ("week", 0, 1, True),
    "week_to_date": ("week", 0, 1, True),
    "month_to_date": ("month", 0, 1, True),
    "quarter_to_date": ("quarter", 0, 1, True),
    "fiscal_year_to_date": ("fiscal_year", 0, 1, True),
    "previous_week_same_elapsed_days": ("week", -1, 1, True),
    "previous_month_same_elapsed_days": ("month", -1, 1, True),
    "same_quarter_last_year_aligned": ("quarter", -4, 1, True),
    # Point-in-time metrics "as of now": today's window; the state is read at its end,
    # capped at now (compile/compiler.py _snapshot_conds).
    "as_of_now": ("day", 0, 1, False),
}
PLACEHOLDER = re.compile(r"\{value:([a-z_]+)#(\d+)\}")


@dataclass(frozen=True, slots=True)
class Phrasing:
    language: str
    text: str
    placeholder: bool = False
    turns: tuple[str, ...] = ()
    #: "spec" (Part XVII) or "repo" (paraphrases.yaml, ACC-M25: written for this repo).
    origin: str = "spec"


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    domain: str
    level: str
    persona: str
    route: str
    accept_routes: tuple[str, ...]
    statuses: tuple[str, ...]
    expected: dict[str, Any]
    chart: tuple[str, ...]
    phrasings: tuple[Phrasing, ...]
    certified_expected: bool = False
    follow_up: bool = False
    template: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    #: Spec corrections applied to this case (errata.yaml, ADR-064), as readable notes.
    errata: tuple[str, ...] = ()

    @classmethod
    def from_yaml(cls, d: dict[str, Any]) -> Case:
        return cls(
            id=d["id"],
            domain=d["domain"],
            level=d["level"],
            persona=d["persona"],
            route=d["route"],
            accept_routes=tuple(d["accept"]),
            statuses=tuple(d["status"]),
            expected=d["expected"],
            chart=tuple(d.get("chart", ())),
            phrasings=tuple(
                Phrasing(
                    p["language"], p["text"], bool(p.get("placeholder")), tuple(p.get("turns", ()))
                )
                for p in d["phrasings"]
            ),
            certified_expected=bool(d.get("certified_expected")),
            follow_up=bool(d.get("follow_up")),
            template=d.get("template"),
            raw=d,
        )

    @property
    def placeholders(self) -> list[tuple[str, int]]:
        found = []
        for p in self.phrasings:
            found += [(m.group(1), int(m.group(2))) for m in PLACEHOLDER.finditer(p.text)]
        return sorted(set(found))


class ErratumError(ValueError):
    """An erratum that no longer matches the spec case it corrects."""


def apply_errata(cases: list[Case], errata: list[dict[str, Any]]) -> list[Case]:
    """Correct spec cases that contradict themselves (ADR-064), e.g. a phrasing that says
    "yesterday" with an expected time of "as of now". Each erratum names the spec value it
    replaces; if the spec case no longer has it (re-extracted, fixed upstream), loading fails
    instead of silently overriding the new spec."""
    by_id = {c.id: c for c in cases}
    fixed: dict[str, Case] = {}
    for e in errata:
        cid, fld = e["case"], e["field"]
        c = fixed.get(cid) or by_id.get(cid)
        if c is None:
            raise ErratumError(f"erratum for unknown case {cid}")
        if c.expected.get(fld) != e["spec"]:
            raise ErratumError(
                f"erratum for {cid}.{fld} expects spec value {e['spec']!r}, "
                f"found {c.expected.get(fld)!r}"
            )
        if not str(e.get("reason", "")).strip():
            raise ErratumError(f"erratum for {cid}.{fld} gives no reason")
        note = f"spec erratum: {fld} {e['spec']} -> {e['corrected']} (ADR-064)"
        fixed[cid] = replace(
            c, expected={**c.expected, fld: e["corrected"]}, errata=(*c.errata, note)
        )
    return [fixed.get(c.id, c) for c in cases]


def load_cases(
    raw_cases: list[dict[str, Any]],
    paraphrases: dict[str, dict[str, str]] | None = None,
    errata: list[dict[str, Any]] | None = None,
) -> list[Case]:
    """``paraphrases`` (case id -> language -> text) replaces placeholder phrasings only; a
    concrete spec phrasing is never overridden. ``errata`` correct self-contradictory spec
    cases (``apply_errata``)."""
    cases = [Case.from_yaml(c) for c in raw_cases]
    if errata:
        cases = apply_errata(cases, errata)
    if not paraphrases:
        return cases
    out = []
    for c in cases:
        extra = paraphrases.get(c.id, {})
        if extra:
            c = replace(
                c,
                phrasings=tuple(
                    Phrasing(p.language, extra[p.language], False, (), "repo")
                    if p.placeholder and p.language in extra
                    else p
                    for p in c.phrasings
                ),
            )
        out.append(c)
    return out


def fill(text: str, values: dict[tuple[str, int], str]) -> str:
    return PLACEHOLDER.sub(lambda m: values[(m.group(1), int(m.group(2)))], text)


def time_range(token: str | None) -> dict[str, Any] | None:
    if token is None:
        return None
    unit, offset, count, to_date = TIME_TOKENS[token]
    return {"kind": "relative", "unit": unit, "offset": offset, "count": count, "to_date": to_date}


def _metric_query(e: dict[str, Any], params: dict[str, str]) -> dict[str, Any]:
    q: dict[str, Any] = {"node": "MetricQuery", "metrics": list(e["metrics"])}
    if e.get("dimensions"):
        q["dimensions"] = list(e["dimensions"])
    filters = []
    for f in e.get("filters", []):
        filters.append(
            {
                "field": {"kind": "dimension", "id": f["dimension"]},
                "op": f["op"],
                "values": [{"type": "string", "value": params[f["param"]]}],
            }
        )
    if filters:
        q["filters"] = filters
    rng = time_range(e.get("time"))
    if rng is not None or e.get("grain", "none") != "none":
        q["time"] = {"range": rng, "grain": e.get("grain", "none")}
    order = []
    for o in e.get("order", []):
        fid = o["field"]
        if fid.startswith("time."):
            order.append({"field": {"kind": "dimension", "id": "period"}, "dir": o["dir"]})
        elif fid.endswith("_key"):
            continue  # key tie-breaks are compiled in (ACC-M21), not part of the IR
        elif fid in e["metrics"]:
            order.append({"field": {"kind": "metric", "id": fid}, "dir": o["dir"]})
        else:
            order.append({"field": {"kind": "dimension", "id": fid}, "dir": o["dir"]})
    if order:
        q["order"] = order
    if e.get("limit"):
        q["limit"] = e["limit"]
    return q


def expected_document(case: Case, params: dict[str, str]) -> IRDocument | None:
    """The reference IR for an executable case (MetricQuery / Compare), else ``None``."""
    e = case.expected
    if e["node"] == "MetricQuery":
        return parse_document({"root": "n1", "nodes": {"n1": _metric_query(e, params)}})
    if e["node"] == "Compare":
        mode = (
            "pct"
            if "pct" in e.get("mode", [])
            else ("share_point" if "share_point" in e.get("mode", []) else "abs")
        )
        return parse_document(
            {
                "root": "n1",
                "nodes": {
                    "n2": _metric_query(e["base"], params),
                    "n3": _metric_query(e["other"], params),
                    "n1": {"node": "Compare", "base": "n2", "other": "n3", "mode": mode},
                },
            }
        )
    return None
