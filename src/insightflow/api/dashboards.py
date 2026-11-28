"""Dashboards (DB-01, DB-02, IF-SYS-044).

* **DB-01:** any answer with an IR plan can be pinned as a tile. The tile stores the
  validated IR document, never result data, and every view re-executes it under the
  *viewer's* own policy: a shared dashboard shows each viewer their own scope, and a tile
  the viewer may not see renders as "not available" without data.
* **DB-02:** ``persona_dashboard`` builds tiles from the persona's KPI set, with the persona's
  time defaults (X.2), plus a breakdown by the org-bound dimension for managers and up. It
  covers ``personas.kpi_sets`` in config, else metrics with ``persona_default``.
* Views go through the governed path (compile, policy, small-cell suppression, claim
  checking, charts), use the answer cache keyed by the viewer's policy fingerprint, and are
  audited (``execute``). Cache warm-up (IF-SYS-112-V04) pre-computes them.

Relative periods resolve at view time ("last month" pinned in November shows October; viewed
in December it shows November). That is what a dashboard means; the tile title says so.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from insightflow.api.response import KPI, DataBlock
from insightflow.context.user_context import UserContext
from insightflow.errors import AuthError, RequestError
from insightflow.ir.document import IRDocument, check_invariants, ir_hash
from insightflow.ir.nodes import Compare, MetricQuery, RelativeRange, TimeSpec
from insightflow.policy.engine import GENERIC_DENIAL

if TYPE_CHECKING:
    from insightflow.api.ask import AskService
    from insightflow.catalog.store import MetadataStore

MAX_TILES = 24
_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TileView(_M):
    tile_id: str
    title: str
    status: Literal["answered", "partial", "denied", "failed", "abstained", "unsupported"]
    answer: str = ""
    certified: bool = False
    kpis: tuple[KPI, ...] = ()
    visualizations: tuple[dict[str, Any], ...] = ()
    data: DataBlock | None = None
    limitations: tuple[str, ...] = ()
    request_id: str | None = None
    route: str = ""  # "cache" when served from the warmed answer cache


class DashboardSummary(_M):
    dashboard_id: str
    title: str
    kind: Literal["pinned", "persona"]
    owner: bool
    tiles: int
    shared_roles: tuple[str, ...] = ()
    updated_at: str


class DashboardView(_M):
    dashboard_id: str
    title: str
    kind: Literal["pinned", "persona"]
    persona: str | None = None
    tiles: tuple[TileView, ...] = Field(default=(), max_length=MAX_TILES)


class PinResult(_M):
    dashboard_id: str
    tile_id: str
    title: str


# -- persona tiles (DB-02) ----------------------------------------------------------------

_DAY0 = RelativeRange(unit="day", offset=0)
_PERSONA_TIME: dict[str, tuple[RelativeRange, RelativeRange | None, str]] = {
    # persona: (base range, comparison range or None, label) per the X.2 defaults table
    "frontline": (_DAY0, None, "today"),
    "team_lead": (_DAY0, RelativeRange(unit="day", offset=-7), "today vs the same day last week"),
    "manager": (
        RelativeRange(unit="week", to_date=True),
        RelativeRange(unit="week", offset=-1, to_date=True),
        "this week vs last week",
    ),
    "vp": (
        RelativeRange(unit="month", to_date=True),
        RelativeRange(unit="month", offset=-1, to_date=True),
        "month to date vs last month",
    ),
    "founder": (
        RelativeRange(unit="month", to_date=True),
        RelativeRange(unit="month", offset=-1, to_date=True),
        "month to date vs last month",
    ),
    "finance": (RelativeRange(unit="month", offset=-1), None, "last month"),
    "analyst": (RelativeRange(unit="month", offset=-1), None, "last month"),
}


def kpi_set(svc: AskService, ctx: UserContext, persona: str) -> list[str]:
    model = svc.model_for(ctx)
    configured = svc.config.config.personas.kpi_sets.get(persona)  # type: ignore[call-overload]
    ids = (
        list(configured)
        if configured
        else [m.id for m in model.model.metrics if persona in m.persona_default]
    )
    return [i for i in ids if model.model.metric(i) is not None][:8]


def persona_documents(
    svc: AskService, ctx: UserContext, persona: str
) -> list[tuple[str, IRDocument]]:
    base, other, label = _PERSONA_TIME.get(persona, _PERSONA_TIME["analyst"])
    model = svc.model_for(ctx)
    out: list[tuple[str, IRDocument]] = []
    kpis = kpi_set(svc, ctx, persona)
    for mid in kpis:
        metric = model.model.metric(mid)
        assert metric is not None
        if other is None:
            doc = IRDocument(
                root="n1", nodes={"n1": MetricQuery(metrics=(mid,), time=TimeSpec(range=base))}
            )
        else:
            doc = IRDocument(
                root="n1",
                nodes={
                    "n1": Compare(base="n2", other="n3"),
                    "n2": MetricQuery(metrics=(mid,), time=TimeSpec(range=base)),
                    "n3": MetricQuery(metrics=(mid,), time=TimeSpec(range=other)),
                },
            )
        out.append((f"{metric.label}, {label}", doc))
    dims = {b.dimension for b in svc.policy.policy.org.bindings}
    dim = next((d.id for d in model.model.dimensions if d.id in dims), None)
    if kpis and dim and persona in ("manager", "vp", "founder") and model.model.metric(kpis[0]):
        lead = model.model.metric(kpis[0])
        assert lead is not None
        d = model.model.dimension(dim)
        doc = IRDocument(
            root="n1",
            nodes={
                "n1": MetricQuery(metrics=(lead.id,), dimensions=(dim,), time=TimeSpec(range=base))
            },
        )
        out.append(
            (
                f"{lead.label} by {(d.label if d and d.label else dim).lower()}, "
                f"{label.split(' vs ')[0]}",
                doc,
            )
        )
    for _t, doc in out:
        check_invariants(doc)
    return out


# -- service ------------------------------------------------------------------------------


def _can_open(d: dict[str, Any], ctx: UserContext) -> bool:
    return d["owner_id"] == ctx.user_id or bool(set(d["shared_roles"]) & set(ctx.roles))


def _get(store: MetadataStore, ctx: UserContext, dashboard_id: str) -> dict[str, Any]:
    d = store.dashboard(ctx.tenant_id, dashboard_id)
    if d is None or not _can_open(d, ctx):  # foreign and missing look the same
        raise RequestError("unknown dashboard", code="IF-REQUEST-UNKNOWN")
    return d


def _own(store: MetadataStore, ctx: UserContext, dashboard_id: str) -> dict[str, Any]:
    d = _get(store, ctx, dashboard_id)
    if d["owner_id"] != ctx.user_id:
        raise AuthError("only the owner can change this dashboard", code="IF-AUTH-DENIED")
    return d


def create(
    store: MetadataStore,
    ctx: UserContext,
    title: str,
    shared_roles: tuple[str, ...] = (),
    *,
    kind: str = "pinned",
    persona: str | None = None,
    dashboard_id: str | None = None,
) -> str:
    title = title.strip()
    if not 1 <= len(title) <= 120:
        raise RequestError("a dashboard title of 1 to 120 characters is required")
    if not all(re.fullmatch(r"[A-Za-z0-9_.:@-]{1,128}", r) for r in shared_roles):
        raise RequestError("shared_roles must be role identifiers")
    did = dashboard_id or "d_" + uuid.uuid4().hex[:16]
    store.put_dashboard(
        ctx.tenant_id,
        {
            "dashboard_id": did,
            "owner_id": ctx.user_id,
            "title": title,
            "kind": kind,
            "persona": persona,
            "shared_roles": shared_roles,
        },
    )
    return did


def pin(
    svc: AskService,
    store: MetadataStore,
    ctx: UserContext,
    request_id: str,
    *,
    dashboard_id: str | None,
    title: str | None,
) -> PinResult:
    meta = svc.answer_meta(ctx, request_id)
    if meta is None:
        raise RequestError("unknown request_id", code="IF-REQUEST-UNKNOWN")
    spec = meta.get("export")  # the re-runnable plan of semantic / verified / cached answers
    if spec is None:
        raise RequestError(
            "only answers with a data plan can be pinned", code="IF-REQUEST-PIN-UNSUPPORTED"
        )
    if dashboard_id is None:
        dashboard_id = f"pins_{ctx.user_id}".lower().replace("@", "_")[:64]
        dashboard_id = re.sub(r"[^a-z0-9_.-]", "_", dashboard_id)
        if store.dashboard(ctx.tenant_id, dashboard_id) is None:
            create(store, ctx, "My pinned answers", dashboard_id=dashboard_id)
    d = _own(store, ctx, dashboard_id)
    if len(store.tiles(ctx.tenant_id, d["dashboard_id"])) >= MAX_TILES:
        raise RequestError(f"a dashboard holds at most {MAX_TILES} tiles")
    doc: IRDocument = spec["doc"]
    check_invariants(doc)
    name = (title or meta.get("question") or "Pinned answer").strip()[:120]
    tid = "t_" + uuid.uuid4().hex[:12]
    store.put_tile(
        ctx.tenant_id,
        d["dashboard_id"],
        {
            "tile_id": tid,
            "title": name,
            "ir_json": doc.model_dump_json(),
            "ir_hash": ir_hash(doc),
            "source_id": spec["source_id"],
            "question": meta.get("question", ""),
            "created_by": ctx.user_id,
        },
    )
    return PinResult(dashboard_id=d["dashboard_id"], tile_id=tid, title=name)


def persona_dashboard(
    svc: AskService, store: MetadataStore, ctx: UserContext, persona: str, source_id: str
) -> str:
    """(Re)build the principal's persona dashboard; idempotent per user."""
    did = re.sub(r"[^a-z0-9_.-]", "_", f"persona_{ctx.user_id}".lower())[:64]
    if store.dashboard(ctx.tenant_id, did) is not None:
        store.delete_dashboard(ctx.tenant_id, did)
    create(store, ctx, "My area", kind="persona", persona=persona, dashboard_id=did)
    for title, doc in persona_documents(svc, ctx, persona):
        store.put_tile(
            ctx.tenant_id,
            did,
            {
                "tile_id": "t_" + uuid.uuid4().hex[:12],
                "title": title,
                "ir_json": doc.model_dump_json(),
                "ir_hash": ir_hash(doc),
                "source_id": source_id,
                "created_by": ctx.user_id,
            },
        )
    return did


def view(
    svc: AskService,
    store: MetadataStore,
    ctx: UserContext,
    dashboard_id: str,
    *,
    now: datetime | None,
) -> DashboardView:
    d = _get(store, ctx, dashboard_id)
    tiles = []
    for t in store.tiles(ctx.tenant_id, d["dashboard_id"]):
        doc = IRDocument.model_validate_json(t["ir_json"])
        check_invariants(doc)
        r = svc.execute_document(doc, ctx, source_id=t["source_id"], now=now, use_cache=True)
        if r.status == "denied":
            tiles.append(
                TileView(
                    tile_id=t["tile_id"], title=t["title"], status="denied", answer=GENERIC_DENIAL
                )
            )
            continue
        status = (
            r.status
            if r.status in ("answered", "partial", "failed", "abstained", "unsupported")
            else "failed"
        )
        tiles.append(
            TileView(
                tile_id=t["tile_id"],
                title=t["title"],
                status=status,
                answer=r.answer,
                certified=r.certified,
                kpis=r.kpis,
                visualizations=r.visualizations,
                data=r.data,
                limitations=r.limitations,
                request_id=r.request_id,
                route=r.route,
            )
        )
    return DashboardView(
        dashboard_id=d["dashboard_id"],
        title=d["title"],
        kind=d["kind"],
        persona=d["persona"],
        tiles=tuple(tiles),
    )


def summaries(store: MetadataStore, ctx: UserContext) -> list[DashboardSummary]:
    return [
        DashboardSummary(
            dashboard_id=d["dashboard_id"],
            title=d["title"],
            kind=d["kind"],
            owner=d["owner_id"] == ctx.user_id,
            tiles=len(store.tiles(ctx.tenant_id, d["dashboard_id"])),
            shared_roles=tuple(d["shared_roles"]),
            updated_at=d["updated_at"],
        )
        for d in store.dashboards(ctx.tenant_id)
        if _can_open(d, ctx)
    ]


def remove_tile(store: MetadataStore, ctx: UserContext, dashboard_id: str, tile_id: str) -> None:
    d = _own(store, ctx, dashboard_id)
    if not store.delete_tile(ctx.tenant_id, d["dashboard_id"], tile_id):
        raise RequestError("unknown tile", code="IF-REQUEST-UNKNOWN")


def delete(store: MetadataStore, ctx: UserContext, dashboard_id: str) -> None:
    d = _own(store, ctx, dashboard_id)
    store.delete_dashboard(ctx.tenant_id, d["dashboard_id"])
