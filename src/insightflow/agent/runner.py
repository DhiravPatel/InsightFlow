"""Template selection and the bounded state machine (IX.8.4, IF-SYS-104-V01/V02/V06/V07).

``PLAN`` picks a template from the question level and cues (never free-form without a Tier 2
model, which this release does not enable). ``ACT``/``OBSERVE`` are the template's tool calls,
each spending budget. Budget exhaustion or a tool failure moves to ``SYNTHESIZE`` with what
the checkpoints hold and the status ``partial`` (IF-SYS-104-V06). ``VERIFY`` (claim checking)
and ``DONE``/``ABSTAIN`` are completed by the ask service, which owns the response contract.
"""

from __future__ import annotations

import re

from insightflow.agent.core import BudgetExhaustedError, Outcome, Tools
from insightflow.agent.extensions import AgentExtensions
from insightflow.agent.templates import TEMPLATES, UNAVAILABLE, Request
from insightflow.errors import InsightFlowError

_BREACH = ("breach", "breached", "exceed", "exceeded", "violat", "over the limit", "cross", "limit")


# Subject phrases of the template questions, on the normalized text (Hinglish "kyun" is
# normalized to "why"). A phrase that is not exactly a name of the parsed metric means the parser
# matched a nearby metric, and the template must not answer about that one instead.
_SUBJECT: dict[str, tuple[re.Pattern[str], ...]] = {
    "why_change": (
        re.compile(r"why did (?:the )?(.+?) (?:drop|fall|rise|increase|decline|go up|go down)\b"),
        re.compile(r"\bpichle \w+ (?:ka |ki |ke )?(.+?) (?:kam|zyada|badha|ghata)\w* why\b"),
    ),
    "on_track": (
        re.compile(r"(?:hit|reach|achieve|meet) the (.+?) target\b"),
        re.compile(r"\bis \w+ (?:ka|ki|ke) (.+?) on track\b"),
    ),
}


#: Pronouns that refer back to the previous answer's metric in a follow-up.
_REFERENCES = frozenset(
    {"it", "that", "this", "these", "those", "they", "uska", "iska", "yeh", "woh"}
)


def _unmatched_subject(req: Request, template: str) -> str | None:
    """The question's subject phrase when it is not exactly a label or synonym of the parsed
    metric (e.g. "sales per sq ft" parsed as Net sales)."""
    text = req.question.lower()
    m = next((x for x in (rx.search(text) for rx in _SUBJECT.get(template, ())) if x), None)
    if not m:
        return None
    subject = re.sub(r"[^a-z0-9% ]+", " ", m.group(1)).split()
    if subject and all(w in _REFERENCES for w in subject):
        return None  # "why did it drop?": a follow-up already resolved "it" (IF-SYS-030)
    metric = req.model.model.metric(req.metrics[0])
    if metric is None:
        return None
    names = {
        metric.label.lower(),
        metric.id.replace("_", " "),
        *(s.lower() for s in metric.synonyms),
    }
    names = {" ".join(re.sub(r"[^a-z0-9% ]+", " ", n).split()) for n in names}
    phrase = " ".join(subject)
    return None if phrase in names else m.group(1)


def select_template(req: Request, ext: AgentExtensions | None = None) -> str | None:
    """Built-in templates first; then the first plugin template that matches (EX-01)."""
    name = _builtin_template(req)
    if name is None and ext is not None:
        for spec in ext.templates.values():
            try:
                if spec.matches(req):
                    return f"plugin:{spec.name}"
            except Exception:  # noqa: S112 - a broken matcher never selects its template
                continue
    return name


def _builtin_template(req: Request) -> str | None:
    q = req.question.lower()
    named = " ".join(
        " ".join([m.label, *m.synonyms]).lower()
        for m in (req.model.model.metric(x) for x in req.metrics)
        if m is not None
    )
    # "net revenue retention" is a modelled metric, not a request for a cohort analysis.
    if "cohort" in q or ("retention" in q and "retention" not in named):
        return "cohort_retention"
    if "funnel" in q:
        return "funnel"
    if req.level == "L6":
        return "anomaly_scan" if "anomaly" in req.cues and "why" not in req.cues else "why_change"
    if req.level == "L7":
        return "on_track"
    if req.level == "L8":
        return "policy_breach" if any(w in q for w in _BREACH) else None
    if "brief" in req.cues:
        return "exec_brief"
    return None


def run(req: Request, tools: Tools) -> Outcome:
    name = select_template(req, tools.extensions)
    plugin = (
        tools.extensions.templates[name.removeprefix("plugin:")]
        if name is not None and name.startswith("plugin:") and tools.extensions is not None
        else None
    )
    out = Outcome(status="unsupported", template=name or "")
    tools.trace.template = out.template
    tools.trace.state("PLAN", template=name, level=req.level, cues=sorted(req.cues))
    if name in UNAVAILABLE:
        out.reason = f"the {name} template is not available: {UNAVAILABLE[name]}"
        return out
    if name is None or (name not in TEMPLATES and plugin is None):
        out.reason = "no plan template fits this question"
        return out
    if not req.metrics:
        out.status, out.reason = "abstained", "the question names no metric I can measure"
        return out
    unmatched = _unmatched_subject(req, name) if plugin is None else None
    if unmatched:  # never analyse a nearby metric in place of the one asked about
        out.status = "abstained"
        closest = req.label(req.metrics[0])
        out.reason = f"I could not match '{unmatched}' to a metric; the closest was {closest}"
        return out
    try:
        if plugin is not None:
            plugin.run(req, tools, out)
        else:
            TEMPLATES[name](req, tools, out)
    except BudgetExhaustedError as exc:
        tools.trace.state("SYNTHESIZE", budget_exhausted=exc.detail)
        out.status = "partial" if out.short else "failed"
        out.limitations.append(f"analysis stopped early: {exc.detail}")
        if not out.short:
            out.reason = f"the analysis budget was exhausted before any result ({exc.detail})"
    except InsightFlowError as exc:
        tools.trace.state("SYNTHESIZE", error=exc.code)
        if exc.code.startswith("IF-POLICY") or "denied" in exc.code.lower():
            out.status, out.reason = "denied", "denied"
        elif out.short:
            out.status = "partial"
            out.limitations.append(f"a step failed ({exc.code}); results so far are shown")
        else:
            out.status, out.reason = "unsupported", exc.detail
    except Exception as exc:  # a plugin template bug must not crash the request
        if plugin is None:
            raise
        tools.trace.state("SYNTHESIZE", error=type(exc).__name__)
        out.status, out.reason = "failed", f"the {name} template failed"
        out.short = ""
    out.assumptions += [n for n in req.notes if n not in out.assumptions]
    out.metric_ids = list(req.metrics[:1])
    tools.trace.state("SYNTHESIZE", status=out.status, budget=tools.budget.snapshot())
    return out
