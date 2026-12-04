"""Agentic plan templates (IX.8.5, IF-SYS-104-V01): fixed step lists filled from the question.

Each template measures through typed tools only (every query and retrieval re-authorized),
records each step in the trace, and returns an :class:`Outcome` whose narrative states only
registered numbers (verified afterwards by the claim checker). Narratives separate observed
facts, drivers and labelled hypotheses (LV-02, IF-SYS-104-V05), state method, assumptions and
interval for projections (LV-03), and cite the clause and the query for hybrid answers (LV-04).
"""

from __future__ import annotations

import itertools
import re
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from insightflow.agent import decompose as dec
from insightflow.agent.core import BudgetExhaustedError, Outcome, Tools, num
from insightflow.agent.forecast import forecast_remaining, likelihood
from insightflow.agent.threshold import (
    Threshold,
    extract_target,
    extract_thresholds,
    units_compatible,
)
from insightflow.compile.timeres import Window, resolve_range
from insightflow.errors import InsightFlowError
from insightflow.execute.coordinator import TabularResult
from insightflow.ir.document import IRDocument, check_invariants
from insightflow.ir.nodes import (
    AbsoluteRange,
    Compare,
    Decompose,
    ExtractThreshold,
    FieldRef,
    FieldSchema,
    Filter,
    Forecast,
    Horizon,
    JoinEvidence,
    MetricQuery,
    RelativeRange,
    Retrieve,
    TimeSpec,
    TypedLiteral,
)
from insightflow.normalize.numbers import display as fmt
from insightflow.rag.answer import Quote, best_quote, citation, describe
from insightflow.rag.retrieve import _stem
from insightflow.semantic.lint import ResolvedModel
from insightflow.semantic.model import Calendar

GRAINS = {"day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year"}
DOC_CONTEXT = ["sop", "meeting_notes", "board_pack", "policy"]
#: record key set by `measure` for metric values small-cell suppression withheld (OH-07)
HIDDEN = "__hidden__"
#: Backtest MAPE (%) above which an on-track answer is marked less certain.
MAPE_HIGH = 50.0
GENERIC_TERMS = frozenset(
    {
        "rate",
        "value",
        "amount",
        "items",
        "item",
        "sales",
        "percent",
        "percentage",
        "pct",
        "total",
        "count",
        "number",
        "share",
        "limit",
    }
)


@dataclass
class Request:
    question: str
    persona: str
    model: ResolvedModel
    metrics: list[str]
    dimensions: list[str]
    times: list[Any]
    cues: set[str]
    tz: str
    now: datetime
    locale: str
    level: str
    visible_dimensions: frozenset[str] = frozenset()
    notes: list[str] = field(default_factory=list)

    def label(self, any_id: str) -> str:
        m = self.model.model.metric(any_id)
        if m is not None:
            return m.label
        d = self.model.model.dimension(any_id)
        return (d.label or d.id) if d is not None else any_id

    def unit(self, mid: str) -> tuple[str | None, str | None]:
        m = self.model.model.metric(mid)
        return (m.unit, m.currency) if m else (None, None)

    def show(self, mid: str, v: Any) -> str:
        u, c = self.unit(mid)
        return fmt(v, u, c, self.locale)

    def signed(self, mid: str, v: float) -> str:
        sign = "+" if v > 0 else ("\u2212" if v < 0 else "")
        return sign + self.show(mid, abs(v))

    def calendar(self, mid: str | None = None) -> Calendar:
        """The calendar of ``mid`` (default: the first metric), as the compiler resolves it,
        so template windows and query buckets agree on retail periods (NF-04)."""
        mid = mid or (self.metrics[0] if self.metrics else None)
        m = self.model.model.metric(mid) if mid else None
        return self.model.model.calendar(m.calendar if m else None)

    def window(self, rng: Any, mid: str | None = None) -> Window:
        return resolve_range(rng, now=self.now, tz=self.tz, cal=self.calendar(mid))

    @property
    def local_now(self) -> datetime:
        return self.now.astimezone(ZoneInfo(self.tz)).replace(tzinfo=None)


def span(w: Window) -> str:
    """'2026-09-01 to 2026-10-01' from a window label (end exclusive, as everywhere)."""
    return w.label.split(": ")[-1].split(" (end exclusive")[0]


def cite(ev: Any, c: dict[str, Any]) -> dict[str, Any]:
    """Register the numbers of a citation descriptor (index, version, section, page) and the
    quote, so the claim checker treats them as references rather than untraced claims."""
    refs = f"{c['n']} {c['version']} {c['section']} {c['page']} {c['title']} {c['quote']}"
    for n in re.findall(r"\d+(?:\.\d+)?", refs):
        ev.add("citation", "ref", Decimal(n), None, "literal")
    ev.dates.add(str(c["effective_from"]))
    for n in re.findall(r"\d[\d,]*(?:\.\d+)?", c["quote"]):
        ev.add("citation", "quote", Decimal(n.replace(",", "")), None, "literal")
    return c


def _chart(kind: str, *args: Any) -> tuple[str, tuple[Any, ...]]:
    """A chart for the API layer to render (charts sit above the agent in ADR-001 layers)."""
    return kind, args


def _plan(nodes: dict[str, Any]) -> IRDocument:
    doc = IRDocument(root="n1", nodes=nodes)
    check_invariants(doc)
    return doc


def metric_terms(req: Request, mid: str) -> list[str]:
    m = req.model.model.metric(mid)
    # A synonym the model declares ambiguous ("growth", "sales") names no metric in particular.
    ambiguous = {a.lower() for a in req.model.model.ambiguous_terms}
    words = [req.label(mid), *(x for x in (m.synonyms if m else ()) if x.lower() not in ambiguous)]
    out: list[str] = []
    for w in words:
        out += re.findall(r"[a-z][a-z0-9]+", w.lower())
    return list(dict.fromkeys(t for t in out if t not in ("of", "the", "and", "per")))


def ratio_parts(
    req: Request, mid: str, *, offset_ok: bool = False
) -> tuple[str, str, float] | None:
    """(numerator, denominator, scale) for ratio metrics and derived ``a / b [* k]``.

    With ``offset_ok`` also growth rates ``(a / b - 1) * k``: the constant does not change a
    difference, so a decomposition of the change is exact; a level (forecast) is not."""
    m = req.model.model.metric(mid)
    if m is None:
        return None
    if m.type == "ratio" and m.numerator and m.denominator:
        return m.numerator, m.denominator, 1.0
    if m.type == "derived" and m.expression:
        x = re.fullmatch(r"\s*(\w+)\s*/\s*(\w+)\s*(?:\*\s*(\d+(?:\.\d+)?))?\s*", m.expression)
        if x:
            return x.group(1), x.group(2), float(x.group(3) or 1)
        g = re.fullmatch(
            r"\s*\(\s*(\w+)\s*/\s*(\w+)\s*-\s*1\s*\)\s*\*\s*(\d+(?:\.\d+)?)\s*", m.expression
        )
        if g and offset_ok:
            return g.group(1), g.group(2), float(g.group(3))
    return None


def growth_parts(req: Request, mid: str) -> tuple[list[str], list[str], list[str]] | None:
    """Projection components of a metric that is not a plain flow: (forecast atoms, fixed
    atoms, stock atoms). Fixed atoms are known for the whole period already (last year's
    time-shifted values, state at the period start); stock atoms are point-in-time levels
    (MRR as of a date); the rest are flows. ``None`` when every atom is a plain flow."""
    rm = req.model.metrics.get(mid)
    if rm is None:
        return None
    atoms: list[str] = []

    def walk(m: str) -> None:
        r = req.model.metrics[m]
        if r.atomic:
            atoms.append(m) if m not in atoms else None
        else:
            for c in r.components:
                walk(c)

    walk(mid)

    def snap(a: str) -> str | None:
        s_ = req.model.metrics[a].metric.snapshot
        return None if s_ is None else s_.at

    fixed = [a for a in atoms if req.model.metrics[a].metric.time_shift_days or snap(a) == "start"]
    stocks = [a for a in atoms if snap(a) == "end"]
    current = [a for a in atoms if a not in fixed]
    # A formula of several flows that is neither a total nor one ratio (OEE = A x P x Q)
    # is also projected from its components.
    compound = (
        rm.metric.type == "derived"
        and not rm.metric.additive
        and ratio_parts(req, mid) is None
        and decomposition_method(req, mid) != "additive"
    )
    if not (fixed or stocks or compound) or not current:
        return None
    return current, fixed, stocks


def evaluate_formula(req: Request, mid: str, values: dict[str, float]) -> float | None:
    """The metric's own formula over component totals (+ - * / and numbers only); ``None``
    on division by zero, like NULLIF in the compiled SQL."""
    from sqlglot import exp

    def ev(node: exp.Expr) -> float | None:
        if isinstance(node, exp.Paren):
            return ev(node.this)
        if isinstance(node, exp.Neg):
            v = ev(node.this)
            return None if v is None else -v
        if isinstance(node, exp.Literal) and not node.is_string:
            return float(node.this)
        if isinstance(node, exp.Column) and not node.table:
            r = req.model.metrics[node.name]
            return (
                values.get(node.name, 0.0) if r.atomic else evaluate_formula(req, node.name, values)
            )
        if isinstance(node, exp.Add | exp.Sub | exp.Mul | exp.Div):
            a, b = ev(node.this), ev(node.expression)
            if a is None or b is None:
                return None
            if isinstance(node, exp.Add):
                return a + b
            if isinstance(node, exp.Sub):
                return a - b
            if isinstance(node, exp.Mul):
                return a * b
            return None if b == 0 else a / b
        raise ValueError(f"unsupported formula node {type(node).__name__}")

    r = req.model.metrics[mid]
    if r.atomic:
        return values.get(mid)
    assert r.formula is not None
    return ev(r.formula.ast)


def growth_offset(req: Request, mid: str) -> float:
    """``k`` for growth rates ``(a / b - 1) * k`` (shown as ``k * a / b - k``), else 0."""
    exact = ratio_parts(req, mid)
    loose = ratio_parts(req, mid, offset_ok=True)
    return loose[2] if loose is not None and exact is None else 0.0


def decomposition_method(req: Request, mid: str) -> str:
    m = req.model.model.metric(mid)
    if m is None:
        return "none"
    if ratio_parts(req, mid, offset_ok=True):
        return "mix_rate"
    if m.additive or (
        m.type == "derived" and m.expression and re.fullmatch(r"[\w\s+-]+", m.expression)
    ):
        return "additive"
    return "none"


def _reaches(req: Request, mid: str, dim_id: str) -> bool:
    """Every atomic component of ``mid`` reaches the dimension without fan-out. A COUNT
    DISTINCT over a one-to-many path never double counts, but its parts no longer add up to
    the total (sessions "by ship state" drop sessions without orders and repeat the rest), so
    such a dimension cannot explain a change."""
    from insightflow.semantic.expressions import parse_column_ref

    d = req.model.model.dimension(dim_id)
    if d is None:
        return False
    target = parse_column_ref(d.column, where=d.id).entity
    todo, atoms = [mid], []
    while todo:
        r = req.model.metrics.get(todo.pop())
        if r is None:
            return False
        if r.atomic:
            atoms.append(r)
        else:
            todo.extend(r.components)
    for r in atoms:
        if r.base_entity is None:
            return False
        path = req.model.graph.path(r.base_entity, target)
        if path is None or path.fanout:
            return False
    return True


def candidate_dims(req: Request, limit: int = 4) -> list[str]:
    dims = [
        d
        for d in req.model.model.dimensions
        if not d.pii
        and d.id in req.visible_dimensions
        and all(_reaches(req, m, d.id) for m in req.metrics[:1])
    ]
    bound = [d.id for d in dims if d.org_binding]
    rest = [d.id for d in dims if not d.org_binding]
    return (bound + rest)[: limit + 2]


# --- measurement helpers -------------------------------------------------------------


def _prev(rng: RelativeRange) -> RelativeRange:
    return RelativeRange(
        unit=rng.unit,
        offset=rng.offset - rng.count,
        count=rng.count,
        to_date=rng.to_date,
        phrase="previous period",
    )


def _periods(req: Request) -> tuple[RelativeRange, RelativeRange]:
    rng = next((t for t in req.times if isinstance(t, RelativeRange)), None)
    if rng is None:
        rng = RelativeRange(unit="month", offset=-1, phrase="last month (template default)")
        req.notes.append("period: last month (template default)")
    if rng.offset == 0 and not rng.to_date and rng.unit not in ("hour", "day"):
        rng = rng.model_copy(update={"to_date": True})  # ACC-M12 / IF-SYS-105-V05
        req.notes.append("periods compared on equal elapsed time (to date)")
    return _prev(rng), rng


def _key_of(v: Any) -> str:
    return v.isoformat()[:10] if isinstance(v, date | datetime) else str(v)[:10]


def measure(
    req: Request,
    tools: Tools,
    metrics: tuple[str, ...],
    dims: tuple[str, ...],
    a: RelativeRange,
    b: RelativeRange,
    filters: tuple[Filter, ...] = (),
    purpose: str = "",
) -> tuple[dict[tuple[Any, ...], dict[str, Any]], dict[tuple[Any, ...], dict[str, Any]]]:
    """Values per member for periods a and b: one query with a period grain when the two
    windows are consecutive full periods, otherwise one query per period."""

    def rows(res: TabularResult) -> list[dict[str, Any]]:
        recs = res.records()
        for i, metric in res.hidden:  # OH-07: withheld, not NULL
            recs[i].setdefault(HIDDEN, set()).add(metric)
        return recs

    out_a: dict[tuple[Any, ...], dict[str, Any]] = {}
    out_b: dict[tuple[Any, ...], dict[str, Any]] = {}
    single = (
        not a.to_date
        and not b.to_date
        and a.count == b.count == 1
        and a.unit == b.unit
        and a.unit in GRAINS
        and b.offset - a.offset == 1
    )
    if single:
        rng = RelativeRange(unit=a.unit, offset=b.offset, count=2, phrase="both periods")
        q = MetricQuery(
            metrics=metrics,
            dimensions=dims,
            filters=filters,
            time=TimeSpec(range=rng, grain=a.unit),
        )
        start_a = _key_of(req.window(a, metrics[0]).start)
        for r in rows(tools.metric_query(q, purpose)):
            target = out_a if _key_of(r["period"]) == start_a else out_b
            target[tuple(r[d] for d in dims)] = r
        return out_a, out_b
    for rng, target in ((a, out_a), (b, out_b)):
        q = MetricQuery(metrics=metrics, dimensions=dims, filters=filters, time=TimeSpec(range=rng))
        for r in rows(tools.metric_query(q, purpose)):
            target[tuple(r[d] for d in dims)] = r
    return out_a, out_b


def _metric_set(req: Request, mid: str) -> tuple[str, ...]:
    parts = ratio_parts(req, mid, offset_ok=True)
    return (mid, parts[0], parts[1]) if parts else (mid,)


def _hidden(rows: list[dict[Any, Any]], metrics: tuple[str, ...]) -> set[Any]:
    """Members with a value withheld by small-cell suppression in any of ``metrics``."""
    return {m[0] for side in rows for m, r in side.items() if set(metrics) & r.get(HIDDEN, set())}


def _decompose(
    req: Request,
    mid: str,
    dim: str,
    ra: dict[Any, Any],
    rb: dict[Any, Any],
    ta: Any,
    tb: Any,
) -> dec.Decomposition:
    method = decomposition_method(req, mid)
    if method == "mix_rate":
        parts = ratio_parts(req, mid, offset_ok=True)
        assert parts is not None
        n, d, k = parts
        out = dec.mix_rate(
            dim,
            {m[0]: (r.get(n), r.get(d)) for m, r in ra.items()},
            {m[0]: (r.get(n), r.get(d)) for m, r in rb.items()},
            scale=k,
            hidden=_hidden([ra, rb], (n, d, mid)),
        )
    else:
        out = dec.additive(
            dim,
            {m[0]: r.get(mid) for m, r in ra.items()},
            {m[0]: r.get(mid) for m, r in rb.items()},
            ta,
            tb,
            hidden=_hidden([ra, rb], (mid,)),
        )
    # ACC-M09: members must add up to the independently measured change. For mix-rate the
    # members define their own totals, so the measured change is the reference here too.
    ta_f, tb_f = float(ta or 0), float(tb or 0)
    total = sum(c.contribution for c in out.contributions)
    out.remainder = (tb_f - ta_f) - total
    out.unreconciled = dec.unreconciled(total, tb_f - ta_f, ta_f, tb_f)
    return out


# --- why_change (L6) ---------------------------------------------------------------------


def why_change(req: Request, tools: Tools, out: Outcome) -> None:
    mid = req.metrics[0]
    ev = out.evidence
    a, b = _periods(req)
    wa, wb = req.window(a), req.window(b)
    for w in (wa, wb):
        ev.dates |= {w.start.date().isoformat(), w.end.date().isoformat()}
    method = decomposition_method(req, mid)
    if method == "none":
        out.status, out.reason = (
            "unsupported",
            (f"{req.label(mid)} cannot be decomposed: it is neither additive nor a ratio"),
        )
        return
    dims = candidate_dims(req)
    out.plan = (
        _plan(
            {
                "n1": Decompose(
                    metric=mid,
                    period_a=TimeSpec(range=a),
                    period_b=TimeSpec(range=b),
                    candidate_dims=tuple(dims[:6]) or ("_",),
                    method="mix_rate" if method == "mix_rate" else "additive",
                ),
            }
        )
        if dims
        else None
    )
    tools.trace.state("PLAN", template="why_change", metric=mid, dims=dims, method=method)
    metrics = _metric_set(req, mid)
    ta_rows, tb_rows = measure(req, tools, metrics, (), a, b, purpose="observed change")
    ta = (ta_rows.get(()) or {}).get(mid)
    tb = (tb_rows.get(()) or {}).get(mid)
    if ta is None or tb is None:
        out.status, out.reason = "partial", "one of the two periods has no value for this metric"
    ta_f, tb_f = float(ta or 0), float(tb or 0)
    delta = tb_f - ta_f
    num(ev, ta, "before", req.unit(mid)[0])
    num(ev, tb, "after", req.unit(mid)[0])
    num(ev, delta, "delta", req.unit(mid)[0])
    pct = (delta / abs(ta_f) * 100) if ta_f else None
    num(ev, pct, "delta_pct", "percent")
    tools.trace.checkpoint("observed", before=ta_f, after=tb_f)
    direction = "rose" if delta > 0 else ("fell" if delta < 0 else "did not change")
    unit_mid = req.unit(mid)[0]
    pct_text = f" ({pct:+.1f}%)" if pct is not None and unit_mid != "percent" else ""
    change_text = f"{delta:+.1f} pts" if unit_mid == "percent" else req.signed(mid, delta)
    observed = (
        f"{req.label(mid)} {direction} from {req.show(mid, ta)} ({span(wa)}) "
        f"to {req.show(mid, tb)} ({span(wb)}), a change of {change_text}"
        f"{pct_text}."
    )
    out.short = out.full = observed  # checkpoint: a stopped run still reports what it saw
    tools.budget.spend("decompositions")
    found: list[dec.Decomposition] = []
    skipped: list[str] = []
    skipped_ids: set[str] = set()
    for dim in dims:
        if len(found) >= 4:
            break
        try:
            ra, rb = measure(req, tools, metrics, (dim,), a, b, purpose=f"decompose by {dim}")
        except BudgetExhaustedError:
            raise  # budgets always stop the plan (IF-SYS-104-V02)
        except InsightFlowError as exc:
            why = (
                "would count rows more than once"
                if "FANOUT" in exc.code or "more than once" in exc.detail
                else "is not available"
            )
            skipped.append(f"{req.label(dim)} ({why})")
            skipped_ids.add(dim)
            tools.trace.state("OBSERVE", skipped=dim, reason=exc.code)
            continue
        d = _decompose(req, mid, dim, ra, rb, ta_f, tb_f)
        found.append(d)
        tools.trace.checkpoint(
            f"decompose:{dim}", explained=round(d.explained_share(), 4), gini=round(d.gini, 4)
        )
        if d.explained_share() >= dec.EXPLAINED_STOP and d.reconciles:  # IF-SYS-104-V04
            tools.trace.state("OBSERVE", stop="explained share reached", dim=dim)
            break
    ranked = dec.rank(found)
    if not ranked:
        out.status, out.short = "partial", observed
        out.full = observed + "\n\nNo dimension could be used to decompose the change."
        out.limitations.append("no decomposition: " + ", ".join(skipped))
        return
    best = ranked[0]
    dim_name = req.label(best.dimension).lower()
    caveats: list[str] = []
    out.checked_hidden = True
    if best.hidden:  # OH-07: withheld values are not zeros and are not attributed
        num(ev, len(best.hidden), "hidden", "count")
        caveats.append(
            f"{len(best.hidden)} {dim_name} value(s) are hidden because they describe too few "
            "people; their change is part of the unexplained remainder."
        )
        out.limitations.append(f"some {dim_name} values are hidden for privacy (small cells)")
        out.quality.append((f"{dim_name} values hidden for privacy", 0.8))
    if not best.reconciles:  # ACC-M09: the parts do not add up to the measured change
        caveats.append(
            f"The breakdown by {dim_name} does not add up to the measured change; read the "
            "drivers as partial."
        )
        out.limitations.append(f"the breakdown by {dim_name} does not reconcile with the total")
        out.quality.append((f"the breakdown by {dim_name} does not reconcile with the total", 0.6))
    tops = best.top(dec.TOP_K)
    moving = [c.contribution for c in tops[:3] if c.contribution * delta > 0]
    explained = sum(moving) / delta if delta else 0.0  # uncapped: offsets make it exceed 100%
    num(ev, explained * 100, "explained", "percent")
    num(ev, 3, "top_n", "count")
    # A growth rate "(a / b - 1) * k" is decomposed as k * a / b; members are shown as the
    # growth itself (minus k). Differences of percent metrics are percentage points (CHF-03).
    offset = growth_offset(req, mid)
    points = method == "mix_rate" and unit_mid == "percent"

    def dtxt(v: float) -> str:
        return f"{v:+.1f} pts" if points else req.signed(mid, v)

    def lvl(v: float | None) -> float | None:
        return None if v is None else v - offset

    lines_d = []
    for i, c in enumerate(tops):
        ev.entities.add(str(c.member))
        num(ev, lvl(c.before), f"m{i}.before"), num(ev, lvl(c.after), f"m{i}.after")
        num(ev, c.contribution, f"m{i}.c")
        if c.share is not None:
            num(ev, c.share * 100, f"m{i}.share", "percent")
        share = f", {c.share * 100:.1f}% of the change" if c.share is not None else ""
        flag = " (small base: no % change shown)" if c.small_base else ""
        csign = dtxt(c.contribution)
        lines_d.append(
            f"- {c.member}: {req.show(mid, lvl(c.before))} to {req.show(mid, lvl(c.after))} "
            f"({csign}{share}){flag}"
        )
        out.drivers.append(
            {
                "dimension": best.dimension,
                "member": c.member,
                "before": lvl(c.before),
                "after": lvl(c.after),
                "contribution": c.contribution,
                "share": c.share,
                "pct_change": c.pct_change,
                "small_base": c.small_base,
                "mix": c.mix,
                "rate": c.rate,
                "level": 1,
            }
        )
    rest = sum(c.contribution for c in best.contributions) - sum(c.contribution for c in tops)
    num(ev, rest, "rest", unit_mid)
    num(ev, best.remainder, "remainder", unit_mid)
    # Step 3: drill into the top contributor moving with the change.
    drill_lines: list[str] = []
    lead = next((c for c in tops if c.contribution * delta > 0), tops[0])
    tried = {best.dimension, *skipped_ids}
    others = [d.dimension for d in ranked[1:]] + [x for x in dims if x not in tried]
    others = list(dict.fromkeys(o for o in others if o != best.dimension))
    drill_dim: str | None = None
    if lead.member is not None and others:
        tools.budget.spend("decompositions")
        f = Filter(
            field=FieldRef(kind="dimension", id=best.dimension),
            op="eq",
            values=(TypedLiteral(type="string", value=str(lead.member)),),
        )
        for nxt in others[:3]:
            try:
                ra, rb = measure(
                    req, tools, metrics, (nxt,), a, b, (f,), purpose=f"drill {lead.member} by {nxt}"
                )
            except BudgetExhaustedError:
                raise  # budgets always stop the plan (IF-SYS-104-V02)
            except InsightFlowError as exc:
                tools.trace.state("OBSERVE", drill_failed=exc.code, dim=nxt)
                continue
            sub = _decompose(req, mid, nxt, ra, rb, lead.before or 0, lead.after or 0)
            for j, c in enumerate(sub.top(3)):
                ev.entities.add(str(c.member))
                num(ev, c.contribution, f"d{j}.c")
                drill_lines.append(f"- {c.member}: {dtxt(c.contribution)}")
                out.drivers.append(
                    {
                        "dimension": nxt,
                        "member": c.member,
                        "within": lead.member,
                        "before": c.before,
                        "after": c.after,
                        "contribution": c.contribution,
                        "share": c.share,
                        "level": 2,
                    }
                )
            tools.trace.checkpoint("drill", member=str(lead.member), dim=nxt)
            drill_dim = nxt
            break
    # Step 4: completeness of both periods.
    complete_lines = []
    try:
        na = tools.coverage_rows(
            MetricQuery(metrics=(mid,), time=TimeSpec(range=a)), "coverage before"
        )
        nb = tools.coverage_rows(
            MetricQuery(metrics=(mid,), time=TimeSpec(range=b)), "coverage after"
        )
        if na is not None and nb is not None:
            num(ev, na, "rows_a", "count"), num(ev, nb, "rows_b", "count")
            complete_lines.append(
                f"Data completeness: {fmt(na, 'count', None, req.locale)} and "
                f"{fmt(nb, 'count', None, req.locale)} source rows in the earlier and the "
                "later period."
            )
            if 0 in (na, nb):
                out.status = "partial"
                out.limitations.append(
                    "one period has no source rows: the change may be a data gap"
                )
    except BudgetExhaustedError:
        raise  # budgets always stop the plan (IF-SYS-104-V02)
    except InsightFlowError as exc:
        tools.trace.state("OBSERVE", freshness_failed=exc.code)
    # Step 5: labelled hypotheses, with related documents as context only.
    hyp = [
        f"Hypothesis (not verified): the change is concentrated in {lead.member} "
        f"({req.label(best.dimension)}); a local event, a staffing change or a data-capture "
        "gap there is worth checking."
    ]
    try:
        month = wb.start.strftime("%B")
        r = tools.search(f"{lead.member} {month}", "related documents", collections=DOC_CONTEXT)
        top = r.top
        if top and not r.abstain_reason and str(lead.member).lower() in top.hit.text.lower():
            quote = best_quote(top.hit.text, r.query_terms)
            doc_ref = cite(ev, citation(len(out.citations) + 1, top.hit, quote))
            out.citations.append(doc_ref)
            hyp.append(
                f"Related document (context, not a verified cause): {describe(doc_ref)}: "
                f"“{quote.text}” [{doc_ref['n']}]"
            )
    except BudgetExhaustedError:
        raise  # budgets always stop the plan (IF-SYS-104-V02)
    except InsightFlowError as exc:
        tools.trace.state("OBSERVE", retrieval_failed=exc.code)
    dim_label = req.label(best.dimension)
    short_driver = (
        f" Largest contributor by {dim_label}: {lead.member} "
        + (
            req.signed(mid, lead.contribution)
            if unit_mid != "percent"
            else f"{lead.contribution:+.1f} pts"
        )
        + "."
    )
    out.short = observed + short_driver
    sections = [
        "Observed\n" + observed,
        f"Drivers by {dim_label} (the largest members moving with the change account for "
        f"{explained * 100:.1f}% of it; the others offset part of it)\n"
        + "\n".join(lines_d)
        + (f"\n- All other members: {dtxt(rest)}" if len(best.contributions) > len(tops) else ""),
    ]
    if drill_lines:
        sections.append(
            f"Within {lead.member}, by {req.label(drill_dim or '')}\n" + "\n".join(drill_lines)
        )
    sections.append(
        "Unexplained remainder: "
        + (dtxt(best.remainder) if best.remainder else ("+0.0 pts" if points else req.show(mid, 0)))
        + "."
    )
    sections += caveats
    if skipped:
        sections.append("Not decomposed: " + "; ".join(skipped) + ".")
    sections += complete_lines
    sections.append("Hypotheses (not verified)\n" + "\n".join(hyp))
    out.full = "\n\n".join(sections)
    out.columns = ("dimension", "member", "before", "after", "contribution", "share_of_change")
    out.rows = tuple(
        (best.dimension, c.member, c.before, c.after, c.contribution, c.share)
        for c in best.top(len(best.contributions))
    )
    u, cur = req.unit(mid)
    steps = [(str(c.member), c.contribution) for c in tops]
    if len(best.contributions) > len(tops):
        steps.append(("All other members", rest))
    out.chart_requests.append(
        _chart(
            "waterfall",
            f"{req.label(mid)}: change by {dim_label.lower()}, {span(wa)} to {span(wb)}",
            "Before",
            "After",
            ta_f,
            tb_f,
            steps,
            best.remainder,
            {"metric_ids": [mid], "period": wb.label, "method": best.method},
            u,
            cur,
            req.locale,
        )
    )
    out.kpis.append(
        {
            "label": req.label(mid),
            "value": tb,
            "unit": u,
            "currency": cur,
            "delta": delta,
            "delta_pct": pct,
            "period": wb.label,
            "metric_id": mid,
        }
    )
    out.status = out.status if out.status == "partial" else "answered"


# --- on_track (L7) ------------------------------------------------------------------------


def _period_text(req: Request, w: Window, unit: str) -> list[str]:
    if unit == "month":
        return [w.start.strftime("%B %Y")]
    if unit in ("quarter", "fiscal_quarter"):
        return ["quarter", w.start.strftime("%B")]
    if unit in ("fiscal_year", "year"):
        y = w.start.year
        return [f"FY {y}-{(y + 1) % 100:02d}", f"FY {y}-{y + 1}"]
    return []


def on_track(req: Request, tools: Tools, out: Outcome) -> None:
    mid = req.metrics[0]
    ev = out.evidence
    rng = next((t for t in req.times if isinstance(t, RelativeRange)), None) or RelativeRange(
        unit="month", phrase="this month (template default)"
    )
    if rng.offset != 0:
        out.status, out.reason = "unsupported", "on-track questions need the current period"
        return
    full = rng.model_copy(update={"to_date": False, "count": 1})
    w = req.window(full)
    today = req.local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    hist_start = min(w.start, today - timedelta(days=56))
    growth = growth_parts(req, mid)
    parts = None if growth else ratio_parts(req, mid)
    m = req.model.model.metric(mid)
    if (
        parts is None
        and growth is None
        and not (m and (m.additive or decomposition_method(req, mid) == "additive"))
    ):
        out.status, out.reason = (
            "unsupported",
            f"{req.label(mid)} cannot be forecast as a total or a ratio",
        )
        return
    metrics = (parts[0], parts[1]) if parts else tuple(growth[0]) if growth else (mid,)
    # The frozen IR v2 cannot make a Forecast reference a target (ADR-032): the plan records
    # the actual-to-date query joined with the extracted target; the Forecast node is
    # validated on its own and kept in the trace.
    to_date = rng.model_copy(update={"to_date": True, "count": 1})
    out.plan = _plan(
        {
            "n1": JoinEvidence(data_ref="n4", doc_ref="n3", relation="mentions"),
            "n2": Retrieve(query_text=f"{req.label(mid)} target", collections=("targets",)),
            "n3": ExtractThreshold(
                retrieve_ref="n2", field_schema=FieldSchema(name=mid, type=_ftype(req, mid))
            ),
            "n4": MetricQuery(metrics=(mid,), time=TimeSpec(range=to_date)),
        }
    )
    fc_node = _plan(
        {
            "n1": Forecast(
                metric=mid,
                history_window=TimeSpec(range=AbsoluteRange(start=hist_start, end=today)),
                horizon=_horizon((w.end - today).days),
            )
        }
    )
    tools.trace.state("PLAN", forecast_ir=fc_node.nodes["n1"].model_dump(mode="json"))
    tools.trace.state("PLAN", template="on_track", metric=mid, period=w.label)
    # Steps 1-2: target from the targets collection, with citation (IF-SYS-106-V04).
    target: Threshold | None = None
    terms = metric_terms(req, mid)
    period_words = _period_text(req, w, full.unit)
    r = tools.search(
        f"{req.label(mid)} target {' '.join(period_words)}",
        "find target",
        collections=["targets"],
        extra_terms=terms,
    )
    for s in r.hits:
        if s.hit.suspicious:
            continue
        for sent in re.split(r"(?<=[.!?])\s+|\n+", s.hit.text):
            low = sent.lower()
            if "target" not in low or not any(_stem(t) in low for t in terms[:3]):
                continue
            if not all(p.lower() in low for p in period_words[:1]) and not any(
                p.lower() in low for p in period_words
            ):
                continue
            t = extract_target(sent)
            if t and units_compatible(t.unit, req.unit(mid)[0]):
                target = t
                q = best_quote(s.hit.text, r.query_terms)
                qq = q if t.quote in q.text else Quote(t.quote, 0, len(t.quote))
                out.citations.append(cite(ev, citation(len(out.citations) + 1, s.hit, qq)))
                break
        if target:
            break
    # Step 3: actual to date and daily history (one query).
    hq = MetricQuery(
        metrics=metrics,
        time=TimeSpec(range=AbsoluteRange(start=hist_start, end=today), grain="day"),
    )
    res = tools.metric_query(hq, "daily history and actual to date")
    daily: dict[str, dict[str, float]] = {}
    for rec in res.records():
        daily[_key_of(rec["period"])] = {x: float(rec.get(x) or 0) for x in metrics}
    days = [(hist_start + timedelta(days=i)) for i in range((today - hist_start).days)]
    req.notes.append("days without rows are counted as zero in the forecast history")
    req.notes.append("today's partial data is replaced by a forecast for the whole day")
    future = [today + timedelta(days=i) for i in range((w.end - today).days)]
    fcs = {}
    stocks = set(growth[2]) if growth else set()
    for x in metrics:
        hist = [
            daily.get(d.date().isoformat(), {}).get(x, 0.0)
            for d in days
            if d >= today - timedelta(days=56)
        ]
        if x in stocks:  # a level: forecast its daily changes, not its daily values
            hist = [0.0] + [b - a for a, b in itertools.pairwise(hist)]
        hwd = [d.weekday() for d in days if d >= today - timedelta(days=56)]
        fcs[x] = forecast_remaining(
            hist, hwd, [d.weekday() for d in future], nonnegative=x not in stocks
        )
    actual = {
        x: sum(daily.get(d.date().isoformat(), {}).get(x, 0.0) for d in days if d >= w.start)
        for x in metrics
    }
    for x in stocks:  # the level now (end of yesterday), carried forward by the forecast
        last = next((daily[k][x] for k in sorted(daily, reverse=True) if x in daily[k]), 0.0)
        actual[x] = last
    if growth:
        # Flows: actual to date + forecast; stocks: level now + forecast change; fixed atoms
        # (last year's values, state at the period start) are observed for the whole period.
        ly_vals: dict[str, float] = {}
        if growth[1]:
            ly = tools.metric_query(
                MetricQuery(metrics=tuple(growth[1]), time=TimeSpec(range=full)),
                "components known for the whole period",
            )
            ly_vals = {x: float(next(iter(ly.records()), {}).get(x) or 0) for x in growth[1]}
        corners = []
        for pick in itertools.product(("lo", "hi"), repeat=len(growth[0])):
            vals = dict(ly_vals)
            for x, side in zip(growth[0], pick, strict=True):
                vals[x] = actual[x] + getattr(fcs[x], side)
            corners.append(evaluate_formula(req, mid, vals))
        pvals = {**ly_vals, **{x: actual[x] + fcs[x].point for x in growth[0]}}
        p_point = evaluate_formula(req, mid, pvals)
        if p_point is None or any(c is None for c in corners):
            out.status = "abstained"
            out.reason = f"there is no base to project {req.label(mid)} for {span(w)}"
            return
        point = p_point
        lo = min(c for c in corners if c is not None)
        hi = max(c for c in corners if c is not None)
        so_far: float | None = None  # growth "so far" would compare part of a period with a whole
        for x, ly_v in ly_vals.items():
            num(ev, ly_v, f"ly_{x}")
        method = (
            (
                "growth over last year's actuals"
                if any(req.model.metrics[x].metric.time_shift_days for x in growth[1])
                else "projection"
            )
            + " from forecast components ("
            + ", ".join(f"{req.label(x)}: {fcs[x].method}" for x in growth[0])
            + ")"
        )
        mape = fcs[growth[0][0]].backtest_mape
        req.notes.append(
            "the interval combines each component's 80% interval at its extremes (conservative)"
        )
    elif parts:
        n, dd, k = parts
        fa, fb = fcs[n], fcs[dd]
        den = actual[dd] + fb.point
        point = k * (actual[n] + fa.point) / den if den else 0.0
        lo = k * (actual[n] + fa.lo) / (actual[dd] + fb.hi) if actual[dd] + fb.hi else 0.0
        hi = k * (actual[n] + fa.hi) / (actual[dd] + fb.lo) if actual[dd] + fb.lo else 0.0
        so_far = k * actual[n] / actual[dd] if actual[dd] else None
        method = f"ratio of forecast components ({fa.method} / {fb.method})"
        mape = fa.backtest_mape
    else:
        f = fcs[mid]
        point, lo, hi = actual[mid] + f.point, actual[mid] + f.lo, actual[mid] + f.hi
        so_far = actual[mid]
        method, mape = f.method, f.backtest_mape
    lo, hi = min(lo, hi), max(lo, hi)
    for name, v in (
        ("point", point),
        ("lo", lo),
        ("hi", hi),
        ("so_far", so_far),
        ("mape", mape),
        ("elapsed", len([d for d in days if d >= w.start])),
        ("remaining", len(future)),
        ("interval", 80),
        ("holdout", 7),
    ):
        num(ev, v, name)
    ev.dates |= {w.start.date().isoformat(), w.end.date().isoformat()}
    tools.trace.checkpoint("forecast", method=method, point=point, lo=lo, hi=hi)
    lab = req.label(mid)
    period = span(w)
    sents = [
        f"Forecast for {lab}, {period}: {req.show(mid, point)} (80% interval "
        f"{req.show(mid, lo)} to {req.show(mid, hi)}), method {method}."
    ]
    if mape is not None:
        sents.append(f"Backtest error (MAPE) on the last 7 days of history: {mape:.1f}%.")
        if mape > MAPE_HIGH:  # ACC-M16: a forecast that missed its own holdout is less certain
            out.quality.append(("the forecast's backtest error is high", 0.85))
    elapsed = len([d for d in days if d >= w.start])
    sents.append(
        (f"So far: {req.show(mid, so_far)} over {elapsed} days; " if so_far is not None else
         f"{elapsed} days have passed; ")
        + f"{len(future)} days remain."
    )  # fmt: skip
    verdict = None
    if target is not None:
        tv = float(target.value)
        num(ev, tv, "target")
        verdict = likelihood(lo, hi, tv, target.comparator)
        rel = "at most" if target.comparator == "lte" else "at least"
        c = out.citations[-1]
        sents.insert(
            0,
            f"Reaching the {lab} target ({rel} {req.show(mid, tv)}, {describe(c)} [{c['n']}]) "
            f"is {verdict}: the target is "
            + ("inside" if lo <= tv <= hi else ("below" if tv < lo else "above"))
            + " the forecast interval.",
        )
        out.status = "answered"
    else:
        out.status = "partial"
        out.limitations.append(
            f"no {lab} target for {period} was found in the targets documents you can read"
        )
    out.short = sents[0]
    out.full = "\n\n".join(sents)
    out.forecast = {
        "metric_id": mid,
        "period": w.label,
        "method": method,
        "point": point,
        "interval": [lo, hi],
        "level": 0.8,
        "horizon_days": len(future),
        "backtest_mape": mape,
        "actual_to_date": so_far,
        "target": float(target.value) if target else None,
        "target_comparator": target.comparator if target else None,
        "likelihood": verdict,
        "candidates": {x: fcs[x].candidates for x in fcs},
    }
    u, cur = req.unit(mid)
    if not parts and not growth:
        cum, acc = [], 0.0
        for d in days:
            if d >= w.start:
                acc += daily.get(d.date().isoformat(), {}).get(mid, 0.0)
                cum.append({"date": d.date().isoformat(), "cumulative": acc})
        f = fcs[mid]
        band, base = [], acc
        per_day = f.point / max(1, len(future))
        for i, d in enumerate(future, start=1):
            frac = (i / len(future)) ** 0.5
            band.append(
                {
                    "date": d.date().isoformat(),
                    "point": base + per_day * i,
                    "lo": base + per_day * i - (f.point - f.lo) * frac,
                    "hi": base + per_day * i + (f.hi - f.point) * frac,
                }
            )
        out.chart_requests.append(
            _chart(
                "target_tracking",
                f"{lab}: cumulative actual and forecast, {period}",
                cum,
                band,
                float(target.value) if target else None,
                {"metric_ids": [mid], "period": w.label, "method": method},
                u,
                cur,
                req.locale,
            )
        )
    out.kpis.append(
        {
            "label": lab,
            "value": so_far,
            "unit": u,
            "currency": cur,
            "period": w.label,
            "metric_id": mid,
        }
    )


def _horizon(days: int) -> Horizon:
    """IR horizons are capped at 120 units: long horizons are stated in weeks."""
    days = max(1, days)
    return (
        Horizon(unit="day", count=days)
        if days <= 120
        else Horizon(unit="week", count=-(-days // 7))
    )


def _ftype(req: Request, mid: str) -> str:
    u = req.unit(mid)[0]
    return {"percent": "percent", "currency": "currency", "count": "count"}.get(u or "", "number")


# --- policy_breach (L8) -------------------------------------------------------------------


def _scope_dim(req: Request, words: str) -> str | None:
    for d in req.model.model.dimensions:
        names = [d.id, (d.label or "").lower(), *d.synonyms]
        if any(re.search(rf"\b{re.escape(n.lower())}", words) for n in names if n):
            return d.id
    return None


def policy_breach(req: Request, tools: Tools, out: Outcome) -> None:
    mid = req.metrics[0]
    ev = out.evidence
    terms = metric_terms(req, mid)
    r = tools.search(
        f"{req.label(mid)} {' '.join(terms)} limit",
        "find policy clause",
        collections=["policy", "sop"],
        extra_terms=["exceed", "maximum", "limit", "least", "minimum"],
    )
    distinctive = [t for t in terms if t not in GENERIC_TERMS] or terms
    scored: list[tuple[int, int, Threshold, Any]] = []
    for rank_i, s in enumerate(r.hits):
        if s.hit.suspicious:
            continue  # SEC2-02: instructions inside documents are never used
        hay_sec = s.hit.section.lower()
        for sent in re.split(r"(?<=[.!?])\s+(?=[A-Z])|\n+", s.hit.text):
            low = f"{sent.lower()} {hay_sec}"
            hits_n = sum(1 for t in distinctive if _stem(t) in low)
            if hits_n == 0:
                continue  # the clause must name this metric, not merely share a generic word
            for th in extract_thresholds(sent):
                if units_compatible(th.unit, req.unit(mid)[0]):
                    scored.append((hits_n, -rank_i, th, s.hit))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    best_n = scored[0][0] if scored else 0
    found: list[tuple[Threshold, Any]] = [(t, h) for n, _r, t, h in scored if n == best_n]
    if not found:
        out.status, out.reason = (
            "abstained",
            (
                "no clause in the policies and SOPs you can read states a limit for "
                + req.label(mid)
            ),
        )
        return
    th, hit = found[0]
    conflicts = [(t, h) for t, h in found if h.doc_id != hit.doc_id and t.value != th.value]
    c = cite(ev, citation(1, hit, Quote(th.quote, 0, len(th.quote))))
    out.citations.append(c)
    # superseded versions of the cited document (IF-SYS-107-V02)
    older = tools.search(
        f"{hit.section.split(' > ')[-1]} {' '.join(terms)}",
        "superseded versions",
        collections=["policy", "sop"],
        include_superseded=True,
        doc_ids=[hit.doc_id],
        top_k=10,
        max_per_doc=10,
        min_coverage=0.0,
    )
    superseded = []
    for s in older.hits:
        if s.hit.status != "superseded":
            continue
        for t in extract_thresholds(s.hit.text):
            if t.unit == th.unit and t.value != th.value:
                sc = cite(
                    ev, citation(len(out.citations) + 1, s.hit, Quote(t.quote, 0, len(t.quote)))
                )
                out.citations.append(sc)
                superseded.append((t, sc))
                break
    # scope and window
    dim = next((d for d in req.dimensions if req.model.model.dimension(d)), None) or _scope_dim(
        req, th.scope_words
    )
    if dim is None:
        out.status, out.reason = (
            "abstained",
            "the clause does not name an entity the data can be broken down by",
        )
        return
    base = next((t for t in req.times if isinstance(t, RelativeRange)), None) or RelativeRange(
        unit="month", offset=-1, phrase="last month (template default)"
    )
    wq = req.window(base)
    grain = "none"
    rng: Any = base
    if th.period in ("day", "week"):
        grain = th.period
        req.notes.append(
            f"the limit applies per {th.period}, so each {th.period} in the window is checked"
        )
    elif th.period == "quarter" and base.unit == "month":
        qs = date(wq.start.year, 3 * ((wq.start.month - 1) // 3) + 1, 1)
        qe = date(qs.year + (qs.month == 10), (qs.month + 2) % 12 + 1, 1)
        rng = AbsoluteRange(start=qs, end=qe)
        req.notes.append(
            f"the limit applies per quarter, so the quarter {qs} to {qe} containing the window "
            "is checked"
        )
    q = MetricQuery(metrics=(mid,), dimensions=(dim,), time=TimeSpec(range=rng, grain=grain))
    out.plan = _plan(
        {
            "n1": JoinEvidence(
                data_ref="n4",
                doc_ref="n3",
                relation="exceeds" if th.comparator == "lte" else "below",
            ),
            "n2": Retrieve(query_text=f"{req.label(mid)} limit", collections=("policy", "sop")),
            "n3": ExtractThreshold(
                retrieve_ref="n2", field_schema=FieldSchema(name=mid, type=_ftype(req, mid))
            ),
            "n4": q,
        }
    )
    tools.trace.state(
        "PLAN", template="policy_breach", metric=mid, dim=dim, threshold=str(th.value)
    )
    res = tools.metric_query(q, "measure per entity")
    tv = float(th.value)
    num(ev, tv, "threshold", req.unit(mid)[0])
    rows: list[tuple[Any, str | None, float, float, bool | None]] = []
    breaching: dict[Any, list[tuple[str | None, float]]] = {}
    unattributed: list[float] = []  # rows with no member recorded: not an entity to name
    for rec in res.records():
        v = rec.get(mid)
        if v is None:
            continue
        fv = float(v)
        bad = fv > tv if th.comparator == "lte" else fv < tv
        per = _key_of(rec["period"]) if grain != "none" else None
        if rec[dim] is None:  # kept in the table; breach is null: there is no one to name
            rows.append((None, per, fv, tv, None))
            if bad:
                unattributed.append(fv)
            continue
        rows.append((rec[dim], per, fv, tv, bad))
        if bad:
            breaching.setdefault(rec[dim], []).append((per, fv))
            num(ev, fv, f"v.{rec[dim]}.{per}", req.unit(mid)[0])
            ev.entities.add(str(rec[dim]))
            if per:
                ev.dates.add(per)
    rel = "exceeded" if th.comparator == "lte" else "fell below"
    lab, dlab = req.label(mid), req.label(dim)
    clause = f"“{th.quote}” ({describe(c)}) [1]"
    period_txt = span(wq) if not isinstance(rng, AbsoluteRange) else f"{rng.start} to {rng.end}"
    ev.dates |= {wq.start.date().isoformat(), wq.end.date().isoformat()}
    if isinstance(rng, AbsoluteRange):
        ev.dates |= {str(rng.start), str(rng.end)}
    if breaching:
        names = ", ".join(str(k) for k in sorted(breaching, key=str))
        num(ev, len(breaching), "n_breach", "count")
        out.short = (
            f"{len(breaching)} {dlab.lower()} value(s) {rel} the {lab} limit of "
            f"{req.show(mid, tv)} in {period_txt}: {names}."
        )
    else:
        out.short = (
            f"No {dlab.lower()} {rel} the {lab} limit of {req.show(mid, tv)} in {period_txt}."
        )
    detail = []
    for k in sorted(breaching, key=str):
        vals = "; ".join((f"{p}: " if p else "") + req.show(mid, v) for p, v in breaching[k])
        detail.append(f"- {k}: {vals}")
    sections = [
        out.short,
        "Threshold\n" + clause,
        f"Measured with: {lab} by {dlab}"
        + (f" per {grain}" if grain != "none" else "")
        + f", {period_txt} (plan node n4; the query is listed in provenance).",
    ]
    if detail:
        sections.insert(1, "Breaches\n" + "\n".join(detail))
    if unattributed:  # say it, do not report "None" as a breaching entity
        worst = max(unattributed) if th.comparator == "lte" else min(unattributed)
        num(ev, len(unattributed), "n_unattributed", "count")
        num(ev, worst, "unattributed.worst", req.unit(mid)[0])
        sections.append(
            f"Not attributed: {len(unattributed)} value(s) {rel} the limit on rows with no "
            f"{dlab.lower()} recorded (worst {req.show(mid, worst)}); they are not counted "
            "as anyone's breach."
        )
        out.limitations.append(f"some rows have no {dlab.lower()} recorded")
    for t, sc in superseded:
        num(ev, float(t.value), "superseded", req.unit(mid)[0])
        sections.append(
            f"Not used: the superseded version ({describe(sc)}) [{sc['n']}] set "
            f"{req.show(mid, float(t.value))}."
        )
    if conflicts:  # two active documents disagree: show both, do not pick (IF-SYS-107-V02)
        t2, h2 = conflicts[0]
        c2 = cite(ev, citation(len(out.citations) + 1, h2, Quote(t2.quote, 0, len(t2.quote))))
        out.citations.append(c2)
        num(ev, float(t2.value), "conflict", req.unit(mid)[0])
        sections.append(
            f"Conflict: {describe(c2)} [{c2['n']}] sets {req.show(mid, float(t2.value))}; "
            "both documents are active, so the result above uses the first and needs review."
        )
        out.status = "partial"
        out.limitations.append("two active documents give different limits; review before acting")
    else:
        out.status = "answered"
    out.full = "\n\n".join(sections)
    out.columns = (dim, *(("period",) if grain != "none" else ()), mid, "threshold", "breach")
    out.rows = tuple((r[0], *((r[1],) if grain != "none" else ()), r[2], r[3], r[4]) for r in rows)
    per_entity: dict[Any, float] = {}
    for r0 in rows:
        if r0[0] is None:  # unattributed rows are not a bar of their own
            continue
        per_entity[r0[0]] = (
            max(per_entity.get(r0[0], r0[2]), r0[2])
            if th.comparator == "lte"
            else min(per_entity.get(r0[0], r0[2]), r0[2])
        )
    bars = [
        {dim: k, mid: v, "breach": (v > tv if th.comparator == "lte" else v < tv)}
        for k, v in per_entity.items()
    ]
    u, cur = req.unit(mid)
    out.chart_requests.append(
        _chart(
            "threshold_bar",
            f"{lab} by {dlab.lower()} against the policy limit, {period_txt}",
            dim,
            dlab,
            mid,
            bars,
            tv,
            {"metric_ids": [mid], "period": period_txt},
            u,
            cur,
            req.locale,
        )
    )


# --- anomaly_scan (L6) and exec_brief (L5) ---------------------------------------------


def anomaly_scan(req: Request, tools: Tools, out: Outcome) -> None:
    mid = req.metrics[0]
    ev = out.evidence
    rng = next((t for t in req.times if isinstance(t, RelativeRange)), None) or RelativeRange(
        unit="day", offset=0, count=30, phrase="last 30 days (template default)"
    )
    dims = candidate_dims(req, 1)
    dim = dims[0] if dims else None
    q = MetricQuery(
        metrics=(mid,), dimensions=(dim,) if dim else (), time=TimeSpec(range=rng, grain="day")
    )
    out.plan = _plan({"n1": q})
    tools.trace.state("PLAN", template="anomaly_scan", metric=mid, dim=dim)
    res = tools.metric_query(q, "daily values by member")
    series: dict[Any, list[tuple[str, float]]] = {}
    for rec in res.records():
        if rec.get(mid) is not None:
            series.setdefault(rec[dim] if dim else "total", []).append(
                (_key_of(rec["period"]), float(rec[mid]))
            )
    flagged = []
    for member, pts in series.items():
        vals = [v for _, v in pts]
        if len(vals) < 7:
            continue
        med = statistics.median(vals)
        mad = statistics.median(abs(v - med) for v in vals) or 0.0
        for day, v in pts:
            z = 0.6745 * (v - med) / mad if mad else 0.0
            if abs(z) > 3.5:
                flagged.append((abs(z), member, day, v, med))
    flagged.sort(key=lambda t: (-t[0], str(t[1]), t[2]))
    lab = req.label(mid)
    lines = []
    for _z, member, day, v, med in flagged[:5]:
        num(ev, v, f"a.{member}.{day}"), num(ev, med, f"m.{member}")
        ev.entities.add(str(member))
        ev.dates.add(day)
        lines.append(
            f"- Possible anomaly: {member} on {day}: {req.show(mid, v)} against a typical "
            f"{req.show(mid, med)}."
        )
    out.short = (
        f"{len(flagged)} possible anomalies in daily {lab}."
        if flagged
        else f"No unusual day in {lab} was found (robust z-score above 3.5)."
    )
    num(ev, len(flagged), "n_flagged", "count")
    num(ev, 3.5, "z_cut")
    out.full = "\n\n".join(
        [
            out.short,
            *(["\n".join(lines)] if lines else []),
            "Method: robust z-score (median and MAD) per member; days with fewer "
            "than 7 points are not scored. These are possible anomalies, not causes.",
        ]
    )
    out.status = "answered"


def exec_brief(req: Request, tools: Tools, out: Outcome) -> None:
    kpis = [m.id for m in req.model.model.metrics if req.persona in m.persona_default] or list(
        req.metrics
    )
    kpis = [k for k in kpis if k in req.metrics or not req.metrics][:3] or kpis[:3]
    a, b = (
        _prev(RelativeRange(unit="month", to_date=True)),
        RelativeRange(unit="month", to_date=True),
    )
    req.notes.append("brief compares month to date with the same elapsed days last month")
    lines = []
    out.plan = _plan(
        {
            "n1": Compare(base="n2", other="n3"),
            "n2": MetricQuery(metrics=tuple(kpis), time=TimeSpec(range=b)),
            "n3": MetricQuery(metrics=tuple(kpis), time=TimeSpec(range=a)),
        }
    )
    tools.trace.state("PLAN", template="exec_brief", kpis=kpis)
    ra, rb = measure(req, tools, tuple(kpis), (), a, b, purpose="kpi set")
    va, vb = ra.get((), {}), rb.get((), {})
    for k in kpis:
        x, y = vb.get(k), va.get(k)
        if x is None:
            continue
        num(out.evidence, x, f"{k}.now"), num(out.evidence, y, f"{k}.before")
        d = float(x) - float(y or 0)
        num(out.evidence, d, f"{k}.delta")
        lines.append(
            f"- {req.label(k)}: {req.show(k, x)} ({req.signed(k, d)} against the same days "
            "last month)"
        )
        out.kpis.append(
            {
                "label": req.label(k),
                "value": x,
                "unit": req.unit(k)[0],
                "currency": req.unit(k)[1],
                "delta": d,
                "metric_id": k,
            }
        )
    out.short = (
        "Month to date: " + "; ".join(line[2:].split(" (")[0] for line in lines)[:240] + "."
        if lines
        else "No KPI values for this month yet."
    )
    out.full = "\n".join([out.short, *lines])
    out.status = "answered" if lines else "partial"


TEMPLATES = {
    "why_change": why_change,
    "on_track": on_track,
    "policy_breach": policy_breach,
    "anomaly_scan": anomaly_scan,
    "exec_brief": exec_brief,
}
UNAVAILABLE = {
    "cohort_retention": (
        "no cohort definition (first purchase per customer) exists in the semantic model"
    ),
    "funnel": "no ordered stage dimension exists in the semantic model",
}
