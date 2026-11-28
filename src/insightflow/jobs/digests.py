"""Scheduled digests (IF-SYS-117, VIII.4 T4): persona briefs without new infrastructure.

The host's own scheduler (cron, a job runner) calls ``insightflow run-job --due`` or
``run-job digest:<id>``; nothing here keeps a process running.

* **V01 definition.** A digest names its KPI set, optional breakdowns and filters, a cadence
  and a delivery hook. Its recipients each carry a trusted identity written by the operator.
  :func:`lint` validates all of it against the semantic model and the zero-cost profile.
* **V02 per-recipient policy.** Every recipient's queries run under *their own*
  :class:`UserContext` through ``execute_document``. That path applies their policy, row
  scope and checks, and bypasses the answer cache, so no result is shared between
  recipients. A KPI a recipient may not see is omitted without saying it exists; a
  recipient who sees nothing gets nothing.
* **V03 rendering.** Self-contained HTML (inline styles and SVG bar charts drawn here, no
  external resource), escaped throughout. Every value is copied from claim-checked
  responses. PDF and PNG are not produced (ADR-050).
* **V04 delivery.** File drop, a host webhook or the host's mail relay. All three may only
  reach loopback or private addresses under the zero-cost profile. Each
  (digest, recipient, period) has an idempotency key: delivered keys are never re-sent, and
  failures are retried with exponential backoff and recorded in ``digest_deliveries``.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import json
import os
import re
import smtplib
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from insightflow.api.client import InsightFlow
from insightflow.api.dashboards import TileView
from insightflow.api.response import AskResponse
from insightflow.context.personas import resolve_persona
from insightflow.context.user_context import UserContext
from insightflow.errors import AuthError, InsightFlowError
from insightflow.ir.document import IRDocument
from insightflow.ir.nodes import (
    AbsoluteRange,
    Compare,
    FieldRef,
    Filter,
    MetricQuery,
    OrderBy,
    TimeSpec,
    TypedLiteral,
)
from insightflow.normalize.numbers import display

ID = r"^[a-z][a-z0-9_]{0,63}$"
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class DigestError(InsightFlowError):
    code = "IF-DIGEST-INVALID"


class _S(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Cadence(_S):
    every: Literal["day", "week", "month"]
    at: str = Field(default="08:00", pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    weekday: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] = "mon"
    day: int = Field(default=1, ge=1, le=28)
    timezone: str = "UTC"

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        ZoneInfo(v)
        return v


class DigestFilter(_S):
    dimension: str
    op: Literal["eq", "ne", "in", "not_in"] = "in"
    values: tuple[str, ...] = Field(min_length=1, max_length=50)


class Breakdown(_S):
    metric: str
    by: str
    top: int = Field(default=5, ge=1, le=20)


class Recipient(_S):
    tenant_id: str = Field(pattern=r"^[A-Za-z0-9_.:@-]{1,128}$")
    user_id: str = Field(pattern=r"^[A-Za-z0-9_.:@-]{1,128}$")
    roles: tuple[str, ...] = ()
    org_unit_ids: tuple[str, ...] = ()
    persona: str | None = None
    locale: str = "en-IN"
    timezone: str | None = None
    email: str | None = Field(default=None, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    def context(self, tz: str) -> UserContext:
        return UserContext(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            roles=self.roles,
            org_unit_ids=self.org_unit_ids,
            persona=self.persona,
            locale=self.locale,
            timezone=self.timezone or tz,
            auth_source="cli",
        )


class FileDelivery(_S):
    kind: Literal["file"]
    dir: str


class WebhookDelivery(_S):
    kind: Literal["webhook"]
    url: str = Field(pattern=r"^https?://")
    #: Environment variable holding the HMAC secret for X-InsightFlow-Signature (optional).
    secret_env: str | None = None
    timeout_s: float = Field(default=10, gt=0, le=60)


class MailDelivery(_S):
    kind: Literal["mail"]
    host: str = "127.0.0.1"
    port: int = Field(default=25, ge=1, le=65535)
    sender: str = Field(pattern=r"^[^@\s]+@[^@\s]+$")
    starttls: bool = False
    timeout_s: float = Field(default=10, gt=0, le=60)


Delivery = Annotated[FileDelivery | WebhookDelivery | MailDelivery, Field(discriminator="kind")]


class Digest(_S):
    id: str = Field(pattern=ID)
    title: str = Field(min_length=1, max_length=120)
    kpis: tuple[str, ...] = Field(default=(), max_length=12)
    #: DB-03: render this dashboard's tiles (each recipient's own scope) instead of, or as
    #: well as, ``kpis``. Recipients who cannot open the dashboard get nothing from it.
    dashboard: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")
    breakdowns: tuple[Breakdown, ...] = Field(default=(), max_length=6)
    filters: tuple[DigestFilter, ...] = Field(default=(), max_length=8)
    cadence: Cadence
    recipients: tuple[Recipient, ...] = Field(min_length=1, max_length=500)
    delivery: Delivery

    @model_validator(mode="after")
    def _content(self) -> Digest:
        if not self.kpis and self.dashboard is None:
            raise ValueError("a digest needs kpis or a dashboard")
        return self


class DigestFile(_S):
    digests: tuple[Digest, ...]


def load(paths: Sequence[Path]) -> list[Digest]:
    out: list[Digest] = []
    for p in paths:
        try:
            doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            out.extend(DigestFile.model_validate(doc).digests)
        except ValidationError as exc:
            raise DigestError(f"{p}: {exc.errors()[0]['loc']}: {exc.errors()[0]['msg']}") from None
    ids = [d.id for d in out]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise DigestError(f"duplicate digest ids: {dup}")
    return out


# -- addresses (zero-cost: host-owned endpoints only) ---------------------------------------


def _private_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError:
            return False
        addrs = [ipaddress.ip_address(i[4][0]) for i in infos]
    return bool(addrs) and all(a.is_loopback or a.is_private for a in addrs)


def lint(client: InsightFlow, digests: Sequence[Digest], governance: UserContext) -> list[str]:
    """IF-SYS-117-V01: every reference resolves and every hook is a host-owned endpoint."""
    model = client.semantic_model(governance)
    role_map = client.config.config.personas.role_map
    zero_cost = client.config.config.profile == "zero_cost"
    issues: list[str] = []
    for d in digests:
        where = f"digest {d.id}"
        for mid in [*d.kpis, *(b.metric for b in d.breakdowns)]:
            if model.model.metric(mid) is None:
                issues.append(f"{where}: unknown metric {mid!r}")
        for did in [*(b.by for b in d.breakdowns), *(f.dimension for f in d.filters)]:
            if model.model.dimension(did) is None:
                issues.append(f"{where}: unknown dimension {did!r}")
        if (
            d.dashboard is not None
            and client.store().dashboard(governance.tenant_id, d.dashboard) is None
        ):
            issues.append(f"{where}: unknown dashboard {d.dashboard!r}")
        seen: set[tuple[str, str]] = set()
        for r in d.recipients:
            if (r.tenant_id, r.user_id) in seen:
                issues.append(f"{where}: recipient {r.user_id} listed twice")
            seen.add((r.tenant_id, r.user_id))
            try:
                resolve_persona(r.context(d.cadence.timezone), role_map)
            except AuthError:
                issues.append(f"{where}: recipient {r.user_id} asks for an ungranted persona")
            if d.delivery.kind == "mail" and r.email is None:
                issues.append(f"{where}: recipient {r.user_id} has no email for mail delivery")
        if isinstance(d.delivery, WebhookDelivery):
            host = urllib.parse.urlparse(d.delivery.url).hostname or ""
            if zero_cost and not _private_host(host):
                issues.append(
                    f"{where}: webhook host {host!r} is not loopback or private (zero-cost "
                    "profile: deliver only to host-owned endpoints)"
                )
            if d.delivery.secret_env and d.delivery.secret_env not in os.environ:
                issues.append(f"{where}: webhook secret env {d.delivery.secret_env} is not set")
        if (
            isinstance(d.delivery, MailDelivery)
            and zero_cost
            and not _private_host(d.delivery.host)
        ):
            issues.append(f"{where}: mail relay {d.delivery.host!r} is not loopback or private")
    return issues


# -- schedule ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Period:
    key: str
    label: str
    start: date
    end: date  # exclusive
    prev_start: date
    prev_end: date


def last_due(c: Cadence, now: datetime) -> datetime:
    """The most recent scheduled instant at or before ``now`` (in the cadence's zone)."""
    tz = ZoneInfo(c.timezone)
    local = now.astimezone(tz)
    hh, mm = (int(x) for x in c.at.split(":"))
    at = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if c.every == "day":
        return at if at <= local else at - timedelta(days=1)
    if c.every == "week":
        back = (local.weekday() - WEEKDAYS.index(c.weekday)) % 7
        cand = at - timedelta(days=back)
        return cand if cand <= local else cand - timedelta(days=7)
    cand = at.replace(day=c.day)
    if cand > local:
        prev_month = (cand.replace(day=1) - timedelta(days=1)).replace(day=c.day)
        cand = prev_month
    return cand


def period_for(c: Cadence, due: datetime) -> Period:
    """The complete period a run at ``due`` reports on, and the one before it."""
    d = due.astimezone(ZoneInfo(c.timezone)).date()
    if c.every == "day":
        start, end = d - timedelta(days=1), d
        return Period(
            start.isoformat(), start.isoformat(), start, end, start - timedelta(days=1), start
        )
    if c.every == "week":
        end = d - timedelta(days=d.weekday())  # Monday of the run's week (ISO weeks)
        start = end - timedelta(days=7)
        y, w, _ = start.isocalendar()
        return Period(
            f"{y}-W{w:02d}",
            f"week of {start.isoformat()}",
            start,
            end,
            start - timedelta(days=7),
            start,
        )
    end = d.replace(day=1)
    start = (end - timedelta(days=1)).replace(day=1)
    prev_start = (start - timedelta(days=1)).replace(day=1)
    return Period(start.strftime("%Y-%m"), start.strftime("%B %Y"), start, end, prev_start, start)


# -- queries ----------------------------------------------------------------------------------


def _filters(d: Digest) -> tuple[Filter, ...]:
    return tuple(
        Filter(
            field=FieldRef(kind="dimension", id=f.dimension),
            op=f.op,
            values=tuple(TypedLiteral(type="string", value=v) for v in f.values)
            if f.op in ("in", "not_in")
            else (TypedLiteral(type="string", value=f.values[0]),),
        )
        for f in d.filters
    )


def kpi_document(d: Digest, metric: str, p: Period) -> IRDocument:
    flt = _filters(d)
    cur = MetricQuery(
        metrics=(metric,), filters=flt, time=TimeSpec(range=AbsoluteRange(start=p.start, end=p.end))
    )
    prev = MetricQuery(
        metrics=(metric,),
        filters=flt,
        time=TimeSpec(range=AbsoluteRange(start=p.prev_start, end=p.prev_end)),
    )
    return IRDocument(
        root="n1", nodes={"n1": Compare(base="n2", other="n3", mode="pct"), "n2": cur, "n3": prev}
    )


def breakdown_document(d: Digest, b: Breakdown, p: Period) -> IRDocument:
    q = MetricQuery(
        metrics=(b.metric,),
        dimensions=(b.by,),
        filters=_filters(d),
        time=TimeSpec(range=AbsoluteRange(start=p.start, end=p.end)),
        order=(OrderBy(field=FieldRef(kind="metric", id=b.metric), dir="desc"),),
        limit=b.top,
    )
    return IRDocument(root="n1", nodes={"n1": q})


# -- rendering --------------------------------------------------------------------------------

_CSS = (
    "body{margin:0;background:#f4f6f8;font-family:system-ui,-apple-system,'Segoe UI',Roboto,"
    "'Noto Sans','Noto Sans Devanagari',sans-serif;color:#1b1f24}"
    ".w{max-width:640px;margin:0 auto;padding:24px;background:#fff}"
    "h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:24px 0 8px}"
    ".m{color:#4b5563;font-size:13px}table{border-collapse:collapse;width:100%}"
    "th,td{text-align:start;padding:6px 8px;border-bottom:1px solid #e5e7eb;font-size:14px}"
    "td.n{text-align:end;font-variant-numeric:tabular-nums}.b{font-size:12px;color:#8a4b00}"
)


def _bars(
    title: str, rows: list[tuple[str, Any]], unit: str | None, currency: str | None, locale: str
) -> str:
    nums = [float(v) for _l, v in rows if isinstance(v, int | float) or _is_number(v)]
    peak = max((abs(n) for n in nums), default=0.0) or 1.0
    h, w, label_w = 24, 560, 160
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{html.escape(title)}" '
        f'width="{w}" height="{h * len(rows) + 8}" viewBox="0 0 {w} {h * len(rows) + 8}">'
    ]
    for i, (label, v) in enumerate(rows):
        y = 4 + i * h
        n = float(v) if _is_number(v) else 0.0
        bw = max(1.0, (w - label_w - 110) * abs(n) / peak)
        parts.append(
            f'<text x="0" y="{y + 16}" font-size="12" fill="#1b1f24">{html.escape(str(label)[:24])}</text>'
            f'<rect x="{label_w}" y="{y + 4}" width="{bw:.1f}" height="{h - 8}" fill="#0072B2"/>'
            f'<text x="{label_w + bw + 6:.1f}" y="{y + 16}" font-size="12" fill="#1b1f24">'
            f"{html.escape(display(v if not isinstance(v, str) else float(v), unit, currency, locale))}</text>"
        )
    parts.append("</svg>")
    return "".join(parts)


def _is_number(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, int | float):
        return True
    try:
        float(str(v))
    except ValueError:
        return False
    return True


@dataclass
class Rendered:
    html: str
    kpis: list[dict[str, Any]] = field(default_factory=list)
    sections: int = 0


def render(
    d: Digest,
    recipient: Recipient,
    p: Period,
    kpis: list[tuple[str, AskResponse]],
    breakdowns: list[tuple[Breakdown, AskResponse]],
    labels: Callable[[str], tuple[str, str | None, str | None]],
    tiles: Sequence[TileView] = (),
) -> Rendered:
    esc = html.escape
    locale = recipient.locale
    out = Rendered("")
    body = [
        f"<h1>{esc(d.title)}</h1>",
        f'<p class="m">{esc(p.label)} · {esc(p.start.isoformat())} to {esc((p.end - timedelta(days=1)).isoformat())}</p>',
    ]
    if kpis:
        body.append(
            "<h2>Key metrics</h2><table><tr><th>Metric</th><th>Value</th><th>Change vs previous</th></tr>"
        )
        for mid, r in kpis:
            label, unit, currency = labels(mid)
            k = r.kpis[0] if r.kpis else None
            value = display(k.value, unit, currency, locale) if k else "n/a"
            change = f"{k.delta_pct:+.1f}%" if k and k.delta_pct is not None else "n/a"
            badge = "" if r.certified else ' <span class="b">uncertified</span>'
            body.append(
                f'<tr><td>{esc(label)}{badge}</td><td class="n">{esc(value)}</td><td class="n">{esc(change)}</td></tr>'
            )
            out.kpis.append(
                {
                    "metric_id": mid,
                    "value": None if k is None else str(k.value),
                    "delta_pct": None if k is None else k.delta_pct,
                    "certified": r.certified,
                    "request_id": r.request_id,
                }
            )
        body.append("</table>")
        out.sections += 1
    for b, r in breakdowns:
        label, unit, currency = labels(b.metric)
        rows = [(row[0], row[-1]) for row in (r.data.rows if r.data else ())]
        title = f"{label} by {b.by.replace('_', ' ')}"
        body.append(f"<h2>{esc(title)}</h2>")
        if rows:
            body.append(_bars(title, rows, unit, currency, locale))
            body.append(
                "<table>"
                + "".join(
                    f'<tr><td>{esc(str(lbl))}</td><td class="n">{esc(display(float(v) if _is_number(v) else v, unit, currency, locale))}</td></tr>'
                    for lbl, v in rows
                )
                + "</table>"
            )
        else:
            body.append(f'<p class="m">{esc(r.answer)}</p>')
        out.sections += 1
    for t in tiles:  # DB-03: dashboard tiles, already scoped to this recipient
        body.append(f"<h2>{esc(t.title)}</h2>")
        rows = [(row[0], row[-1]) for row in (t.data.rows if t.data else ())]
        if t.kpis and len(rows) <= 1:
            k = t.kpis[0]
            unit = k.unit
            value = display(k.value, unit, k.currency, locale)
            change = f" ({k.delta_pct:+.1f}% vs previous)" if k.delta_pct is not None else ""
            badge = "" if t.certified else ' <span class="b">uncertified</span>'
            body.append(f'<p><span class="n">{esc(value)}</span>{esc(change)}{badge}</p>')
        elif rows and len(t.data.columns if t.data else ()) >= 2:
            unit = t.kpis[0].unit if t.kpis else None
            currency = t.kpis[0].currency if t.kpis else None
            body.append(_bars(t.title, rows, unit, currency, locale))
            body.append(
                "<table>"
                + "".join(
                    f'<tr><td>{esc(str(lbl))}</td><td class="n">{esc(display(float(v) if _is_number(v) else v, unit, currency, locale))}</td></tr>'
                    for lbl, v in rows
                )
                + "</table>"
            )
        else:
            body.append(f'<p class="m">{esc(t.answer)}</p>')
        out.sections += 1
    notes = sorted(
        {lim for _m, r in [*kpis, *((b.metric, r) for b, r in breakdowns)] for lim in r.limitations}
        | {lim for t in tiles for lim in t.limitations}
    )
    if notes:
        body.append(
            '<h2>Notes</h2><ul class="m">' + "".join(f"<li>{esc(n)}</li>" for n in notes) + "</ul>"
        )
    body.append(
        '<p class="m">Generated by InsightFlow from governed queries under your own access. '
        "Every number above comes from those queries.</p>"
    )
    out.html = (
        '<!doctype html><html lang="' + esc(locale.split("-")[0]) + '"><head><meta charset="utf-8">'
        f'<title>{esc(d.title)}</title><style>{_CSS}</style></head><body><div class="w">'
        + "".join(body)
        + "</div></body></html>"
    )
    return out


# -- run --------------------------------------------------------------------------------------


@dataclass
class RecipientResult:
    recipient: str
    status: Literal["delivered", "already_delivered", "failed", "skipped"]
    key: str
    attempts: int = 0
    target: str = ""
    error: str | None = None


@dataclass
class RunResult:
    digest_id: str
    period: Period
    results: list[RecipientResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r.status != "failed" for r in self.results)


def idempotency_key(digest_id: str, r: Recipient, period_key: str) -> str:
    return hashlib.sha256(
        f"{digest_id}\x1f{r.tenant_id}\x1f{r.user_id}\x1f{period_key}".encode()
    ).hexdigest()


Sender = Callable[[Digest, Recipient, Period, Rendered, str], str]


def _send_file(base: Path) -> Sender:
    def send(d: Digest, r: Recipient, p: Period, out: Rendered, key: str) -> str:
        assert isinstance(d.delivery, FileDelivery)
        folder = (base / d.delivery.dir / d.id / p.key).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_.@-]", "_", r.user_id)
        target = folder / f"{safe}.html"
        tmp = folder / f".{safe}.{key[:12]}.tmp"
        tmp.write_text(out.html, encoding="utf-8")
        os.replace(tmp, target)  # atomic: a reader never sees half a digest
        return str(target)

    return send


def _send_webhook(d: Digest, r: Recipient, p: Period, out: Rendered, key: str) -> str:
    assert isinstance(d.delivery, WebhookDelivery)
    body = json.dumps(
        {
            "digest_id": d.id,
            "title": d.title,
            "period": {"key": p.key, "start": p.start.isoformat(), "end": p.end.isoformat()},
            "recipient": {"tenant_id": r.tenant_id, "user_id": r.user_id, "email": r.email},
            "kpis": out.kpis,
            "html": out.html,
        },
        default=str,
    ).encode()
    headers = {"content-type": "application/json", "idempotency-key": key}
    if d.delivery.secret_env:
        secret = os.environ[d.delivery.secret_env].encode()
        headers["x-insightflow-signature"] = (
            "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
        )
    # The URL is http(s) by schema and loopback/private by lint (zero-cost profile).
    req = urllib.request.Request(d.delivery.url, data=body, method="POST", headers=headers)  # noqa: S310
    with urllib.request.urlopen(req, timeout=d.delivery.timeout_s) as resp:  # noqa: S310 - lint restricts hosts
        if resp.status >= 300:
            raise OSError(f"webhook answered HTTP {resp.status}")
    u = urllib.parse.urlparse(d.delivery.url)
    return f"{u.scheme}://{u.netloc}{u.path}"


def _send_mail(d: Digest, r: Recipient, p: Period, out: Rendered, key: str) -> str:
    assert isinstance(d.delivery, MailDelivery)
    msg = EmailMessage()
    msg["From"] = d.delivery.sender
    msg["To"] = r.email or ""
    msg["Subject"] = f"{d.title}: {p.label}"
    msg["Message-ID"] = f"<{key}@insightflow.digest>"  # the same key re-sent dedupes at the MTA
    msg["X-InsightFlow-Idempotency-Key"] = key
    msg.set_content(f"{d.title}, {p.label}. Open the HTML part to read the digest.")
    msg.add_alternative(out.html, subtype="html")
    with smtplib.SMTP(d.delivery.host, d.delivery.port, timeout=d.delivery.timeout_s) as smtp:
        if d.delivery.starttls:
            smtp.starttls()
        smtp.send_message(msg)
    return f"smtp://{d.delivery.host}:{d.delivery.port}"


def run(
    client: InsightFlow,
    d: Digest,
    *,
    now: datetime,
    base_dir: Path,
    max_attempts: int = 3,
    backoff_s: float = 1.0,
    sender: Sender | None = None,
    sleep: Callable[[float], None] = time.sleep,
    force: bool = False,
) -> RunResult:
    """Run digest ``d`` for the period due at ``now`` for every recipient."""
    due = last_due(d.cadence, now)
    p = period_for(d.cadence, due)
    store = client.store()
    result = RunResult(d.id, p)
    send = (
        sender
        or {
            "file": _send_file(base_dir),
            "webhook": _send_webhook,
            "mail": _send_mail,
        }[d.delivery.kind]
    )
    for r in d.recipients:
        key = idempotency_key(d.id, r, p.key)
        prior = store.delivery_status(r.tenant_id, key)
        if prior and prior[0] == "delivered" and not force:
            result.results.append(RecipientResult(r.user_id, "already_delivered", key))
            continue
        ctx = r.context(d.cadence.timezone)
        model = client.semantic_model(ctx)

        def labels(mid: str, model: Any = model) -> tuple[str, str | None, str | None]:
            m = model.model.metric(mid)
            return (m.label, m.unit, m.currency) if m else (mid, None, None)

        kpis: list[tuple[str, AskResponse]] = []
        for mid in d.kpis:  # V02: this recipient's policy, no cache, nothing shared
            resp = client.execute_document(kpi_document(d, mid, p), ctx, now=now)
            if resp.status in ("answered", "partial"):
                kpis.append((mid, resp))
        bds: list[tuple[Breakdown, AskResponse]] = []
        for b in d.breakdowns:
            resp = client.execute_document(breakdown_document(d, b, p), ctx, now=now)
            if resp.status in ("answered", "partial"):
                bds.append((b, resp))
        tiles: list[TileView] = []
        if d.dashboard is not None:
            try:
                view = client.dashboard(ctx, d.dashboard, now=now)
                tiles = [t for t in view.tiles if t.status in ("answered", "partial")]
            except InsightFlowError:  # not shared with this recipient: nothing from it
                tiles = []
        if not kpis and not bds and not tiles:  # sees nothing: send nothing, reveal nothing
            store.record_delivery(
                r.tenant_id,
                key,
                digest_id=d.id,
                recipient=r.user_id,
                period_key=p.key,
                status="skipped",
                attempts=0,
                target="",
                last_error="no visible content",
            )
            result.results.append(RecipientResult(r.user_id, "skipped", key))
            continue
        rendered = render(d, r, p, kpis, bds, labels, tiles)
        attempts, error, target = 0, None, ""
        for attempt in range(max_attempts):
            attempts += 1
            try:
                target = send(d, r, p, rendered, key)
                error = None
                break
            except (OSError, smtplib.SMTPException, urllib.error.URLError) as exc:
                error = f"{type(exc).__name__}: {str(exc)[:200]}"
                if attempt + 1 < max_attempts:
                    sleep(backoff_s * (2**attempt))
        status: Literal["delivered", "failed"] = "failed" if error else "delivered"
        store.record_delivery(
            r.tenant_id,
            key,
            digest_id=d.id,
            recipient=r.user_id,
            period_key=p.key,
            status=status,
            attempts=attempts,
            target=target,
            last_error=error,
        )
        result.results.append(RecipientResult(r.user_id, status, key, attempts, target, error))
    return result


def due_now(d: Digest, now: datetime, window: timedelta = timedelta(hours=24)) -> bool:
    """True when the digest's latest scheduled instant fell within ``window`` before ``now``
    (host schedulers call ``run-job --due`` at least daily; delivered periods are skipped)."""
    return now - last_due(d.cadence, now) <= window
