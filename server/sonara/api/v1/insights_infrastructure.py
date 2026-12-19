"""Sonara Insights (Phase 43, builder IN): storage, bandwidth, costs, optimization, downloads, automation, the server and one's own devices. Who may
call and what answers look like: ``api/insights_common.py``.

Every page takes the period like the website's address: ``period`` (a preset such as ``last_30``, or a Time Machine period such
as ``year:2026``) or ``from`` and ``to``, and ``compare``."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import Depends, Query

from sonara.api.insights_common import Asking, InsightsUser, holder, holder_of_any, insights_router, obj
from sonara.core.errors import ValidationFailed
from sonara.models import User
from sonara.schemas.insights_infrastructure import (
    AcquisitionPageOut,
    AutomationPageOut,
    BandwidthPageOut,
    CostsPageOut,
    DevicesPageOut,
    OptimizationPageOut,
    ServerPageOut,
    StoragePageOut,
)
from sonara.services.insights.infrastructure.pages import (
    acquisition,
    automation,
    bandwidth,
    costs,
    devices,
    optimization,
    server,
    storage,
)
from sonara.services.insights.query import Period
from sonara.services.insights.query.schema import PRESETS, Compare, parse

router = insights_router()

StorageManager = Annotated[User, Depends(holder("storage.manage"))]
Optimizer = Annotated[User, Depends(holder_of_any("storage.manage", "quality.manage"))]
Downloader = Annotated[User, Depends(holder_of_any("acquisition.manage", "acquisition.request"))]
Automator = Annotated[User, Depends(holder_of_any("flow.manage", "flow.use"))]
ServerViewer = Annotated[User, Depends(holder("system.view"))]


def _period(
    period: Annotated[
        str | None, Query(max_length=100, description="A preset or a Time Machine period; the last 30 days")
    ] = None,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
) -> Period:
    if from_ is not None or to is not None:
        if period is not None:
            raise ValidationFailed({"period": ["give a period or two dates, not both"]})
        if from_ is None or to is None or to < from_:
            raise ValidationFailed(
                {"period": ["a period of dates needs from and to, and ends on or after the day it starts"]}
            )
        return Period(from_=from_, to=to)
    if period is None:
        return Period(preset="last_30")
    return parse(Period, {"preset" if period in PRESETS else "spec": period}, "period")


Asked = Annotated[Period, Depends(_period)]


@router.get("/storage", response_model=StoragePageOut)
def insights_storage(
    ctx: Asking, _: StorageManager, period: Asked, compare: Compare | None = None
) -> StoragePageOut:
    """What takes up space, how it grew, and how long the disks and locations last."""
    return StoragePageOut.model_validate(obj(storage.page(ctx, period, compare)))


@router.get("/bandwidth", response_model=BandwidthPageOut)
def insights_bandwidth(
    ctx: Asking, _: StorageManager, period: Asked, compare: Compare | None = None
) -> BandwidthPageOut:
    """What was sent to players, which way, and how well it played (``playback``, ``conversions`` and ``requests`` need
    ``system.view``)."""
    return BandwidthPageOut.model_validate(obj(bandwidth.page(ctx, period, compare)))


@router.get("/costs", response_model=CostsPageOut)
def insights_costs(
    ctx: Asking, _: StorageManager, period: Asked, compare: Compare | None = None
) -> CostsPageOut:
    """What storage is estimated to cost, per currency, and the budgets and alerts that are set."""
    return CostsPageOut.model_validate(obj(costs.page(ctx, period, compare)))


@router.get("/optimization", response_model=OptimizationPageOut)
def insights_optimization(ctx: Asking, _: Optimizer) -> OptimizationPageOut:
    """Where space, requests or money could be saved. Previews and confirming: ``/quality/optimization/preview``."""
    return OptimizationPageOut.model_validate(obj(optimization.page(ctx)))


@router.get("/acquisition", response_model=AcquisitionPageOut)
def insights_acquisition(
    ctx: Asking, _: Downloader, period: Asked, compare: Compare | None = None
) -> AcquisitionPageOut:
    """Downloads: everybody's for ``acquisition.manage``, otherwise one's own (``scope``)."""
    return AcquisitionPageOut.model_validate(obj(acquisition.page(ctx, period, compare)))


@router.get("/devices", response_model=DevicesPageOut)
def insights_devices(
    ctx: Asking, _: InsightsUser, period: Asked, compare: Compare | None = None
) -> DevicesPageOut:
    """One's own devices and apps: what was played on them and sent to them."""
    return DevicesPageOut.model_validate(obj(devices.page(ctx, period, compare)))


@router.get("/automation", response_model=AutomationPageOut)
def insights_automation(
    ctx: Asking, _: Automator, period: Asked, compare: Compare | None = None
) -> AutomationPageOut:
    """Runs of workflows: all for ``flow.manage``, otherwise one's own and shared ones (``scope``)."""
    return AutomationPageOut.model_validate(obj(automation.page(ctx, period, compare)))


@router.get("/server", response_model=ServerPageOut)
def insights_server(
    ctx: Asking, _: ServerViewer, period: Asked, compare: Compare | None = None
) -> ServerPageOut:
    """Streams, conversions, background tasks, queues and caches: the machine, never who listens to what."""
    return ServerPageOut.model_validate(obj(server.page(ctx, period, compare)))
