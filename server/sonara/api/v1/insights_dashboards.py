"""Sonara Insights (Phase 43, builder IE): dashboards, their widgets and templates. Who may call and what answers look
like: ``api/insights_common.py``; what a dashboard is: ``services/insights/dashboards.py``.

Reading one's own dashboards and their data needs ``library.stream``; making and changing them ``insights.use``. An API key
reads definitions (``GET``), but not of a dashboard with administrative numbers.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Response

from sonara.api.insights_common import Asking, InsightsEditor, ViaKey, insights_router, refuse_demo
from sonara.core.errors import Forbidden
from sonara.models import InsightsDashboard
from sonara.schemas.insights_dashboards import (
    DashboardAsk,
    DashboardCopy,
    DashboardData,
    DashboardDefault,
    DashboardFromTemplate,
    DashboardImported,
    DashboardIn,
    DashboardList,
    DashboardMade,
    DashboardOrder,
    DashboardOut,
    DashboardPreview,
    DashboardTemplateList,
    DashboardUpdate,
    PortableIn,
    PortableOut,
    WidgetPresetList,
)
from sonara.services.insights import config, dashboards, portable, registry, widgets
from sonara.services.insights.query import Context

router = insights_router()
KEY_REFUSED = "API keys can't read a dashboard with administrative numbers. Sign in instead."


def _out(ctx: Context, row: InsightsDashboard) -> DashboardOut:
    return DashboardOut.model_validate(dashboards.out(ctx, row))


def _read(ctx: Context, dashboard_id: uuid.UUID, via_key: bool) -> InsightsDashboard:
    row = dashboards.get(ctx.db, ctx.user, dashboard_id)
    if via_key and dashboards.summary(row)["administrative"]:
        raise Forbidden(KEY_REFUSED, details={"api_key": True})
    return row


def _list(ctx: Context, rows: list[InsightsDashboard], via_key: bool = False) -> DashboardList:
    items = [dashboards.summary(row) for row in rows]
    shown = [i for i in items if not (via_key and i["administrative"])]
    return DashboardList.model_validate({"items": shown, "limit": config.settings(ctx.db).max_dashboards})


@router.get("/dashboards")
def insights_dashboards(ctx: Asking, via_key: ViaKey) -> DashboardList:
    """Your dashboards in their order, without their widgets' numbers."""
    return _list(ctx, dashboards.listing(ctx.db, ctx.user), via_key)


@router.post("/dashboards", status_code=201)
def insights_dashboard_create(body: DashboardIn, ctx: Asking, user: InsightsEditor) -> DashboardOut:
    """Make a dashboard. 422 names the widget and the field that can't be saved."""
    refuse_demo(user)
    row = dashboards.create(
        ctx, name=body.name, description=body.description, icon=body.icon, config=body.config
    )
    return _out(ctx, row)


@router.get("/dashboards/widgets")
def insights_widgets(ctx: Asking) -> WidgetPresetList:
    """The ready-made widgets you may use, by group."""
    found = [
        {"key": p.key, "title": p.title, "description": p.description, "type": p.type, "group": p.group,
         "group_label": registry.GROUPS[p.group], "query": dict(p.query), "size": {"w": p.size[0], "h": p.size[1]},
         "options": dict(p.options)}
        for p in widgets.available(ctx)
    ]  # fmt: skip
    return WidgetPresetList.model_validate({"items": found})


@router.get("/dashboards/templates")
def insights_dashboard_templates(ctx: Asking) -> DashboardTemplateList:
    """The built-in templates, with what each would show you and what of it isn't there."""
    return DashboardTemplateList.model_validate({"items": dashboards.templates(ctx)})


@router.post("/dashboards/from-template", status_code=201)
def insights_dashboard_from_template(
    body: DashboardFromTemplate, ctx: Asking, user: InsightsEditor
) -> DashboardMade:
    refuse_demo(user)
    row, left_out = dashboards.from_template(ctx, body.template, body.name)
    return DashboardMade.model_validate({"dashboard": dashboards.out(ctx, row), "left_out": left_out})


@router.post("/dashboards/import", status_code=201)
def insights_dashboard_import(
    body: PortableIn, ctx: Asking, user: InsightsEditor, response: Response
) -> DashboardImported:
    """Make a dashboard from a file, or only look at what would happen (``preview``: 200)."""
    refuse_demo(user)
    row, review = dashboards.import_file(ctx, body.file, name=body.name, preview=body.preview)
    if row is None:
        response.status_code = 200
    made = dashboards.out(ctx, row) if row is not None else None
    return DashboardImported.model_validate({"dashboard": made, "review": review})


@router.post("/dashboards/preview", response_model=DashboardData, response_model_exclude_unset=True)
def insights_dashboard_preview(body: DashboardPreview, ctx: Asking, user: InsightsEditor) -> Any:
    """What a definition would show, without saving it: for the builder. Widgets that can't be answered say why."""
    return dashboards.preview(ctx, body.config, ids=body.widgets, period=body.period, compare=body.compare,
                              also=body.filters)  # fmt: skip


@router.put("/dashboards/order")
def insights_dashboard_order(body: DashboardOrder, ctx: Asking, user: InsightsEditor) -> DashboardList:
    """The order of your dashboards; ones you don't name come last."""
    return _list(ctx, dashboards.order(ctx, body.ids))


@router.get("/dashboards/{dashboard_id}")
def insights_dashboard(dashboard_id: uuid.UUID, ctx: Asking, via_key: ViaKey) -> DashboardOut:
    """A dashboard's definition, with the names of what its filters name."""
    return _out(ctx, _read(ctx, dashboard_id, via_key))


@router.patch("/dashboards/{dashboard_id}")
def insights_dashboard_update(
    dashboard_id: uuid.UUID, body: DashboardUpdate, ctx: Asking, user: InsightsEditor
) -> DashboardOut:
    """Change what you send. 409 when it was saved somewhere else since ``version`` (``details.current_version``)."""
    refuse_demo(user)
    row = dashboards.update_dashboard(
        ctx, dashboard_id, version=body.version, name=body.name, description=body.description, icon=body.icon,
        clear_icon="icon" in body.model_fields_set and body.icon is None, config=body.config,
    )  # fmt: skip
    return _out(ctx, row)


@router.delete("/dashboards/{dashboard_id}", status_code=204)
def insights_dashboard_delete(dashboard_id: uuid.UUID, ctx: Asking, user: InsightsEditor) -> None:
    refuse_demo(user)
    dashboards.delete(ctx, dashboard_id)


@router.post("/dashboards/{dashboard_id}/default")
def insights_dashboard_default(
    dashboard_id: uuid.UUID, body: DashboardDefault, ctx: Asking, user: InsightsEditor
) -> DashboardOut:
    """Open this one first (``on`` false: none is the first)."""
    refuse_demo(user)
    return _out(ctx, dashboards.set_default(ctx, dashboard_id, body.on))


@router.post("/dashboards/{dashboard_id}/duplicate", status_code=201)
def insights_dashboard_duplicate(
    dashboard_id: uuid.UUID, body: DashboardCopy, ctx: Asking, user: InsightsEditor
) -> DashboardOut:
    refuse_demo(user)
    return _out(ctx, dashboards.duplicate(ctx, dashboard_id, body.name))


@router.get("/dashboards/{dashboard_id}/file")
def insights_dashboard_file(dashboard_id: uuid.UUID, ctx: Asking, via_key: ViaKey) -> PortableOut:
    """The dashboard as a file for another person or server: artists, albums, genres, tracks and songs by name, and nothing that
    says who you are or what you own."""
    row = _read(ctx, dashboard_id, via_key)
    file, left_out = dashboards.export_file(ctx, dashboard_id)
    return PortableOut.model_validate(
        {"file": file, "filename": portable.filename(row.name, "dashboard"), "left_out": left_out}
    )


@router.post(
    "/dashboards/{dashboard_id}/data", response_model=DashboardData, response_model_exclude_unset=True
)
def insights_dashboard_data(dashboard_id: uuid.UUID, body: DashboardAsk, ctx: Asking) -> Any:
    """What all its widgets show, each with its own error; what is in the cache comes first. Widgets in ``waiting`` had no time
    left in this request: ask again with ``widgets``."""
    row = dashboards.get(ctx.db, ctx.user, dashboard_id)
    return dashboards.data(ctx, row, ids=body.widgets, period=body.period, compare=body.compare, also=body.filters,
                           fresh=body.fresh)  # fmt: skip
