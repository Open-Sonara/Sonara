"""Sonara Storage: Cloud Usage, estimated costs, budgets, billed charges and storage reports (``/api/v1/storage/usage``,
``/storage/reports``, ``/storage/billed-charges``, ``/storage/pricing-presets``, ``/storage/budget``,
``/storage/enforcement``).

Everything needs ``storage.manage``. Costs are estimates from Sonara's own counts and each provider's pricing profile
(``services/storage/costs.py``, ``pricing.py``), never a provider's bill; billed charges are what an administrator
entered from one.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.models import User
from sonara.services.storage import billing, budgets, costs, metering, pricing
from sonara.services.storage import locations as location_service

router = APIRouter(prefix="/storage", tags=["storage"])
Manager = Annotated[User, Depends(require("storage.manage"))]
NO_DEMO = [Depends(no_demo("outbound"))]
Period = Literal["day", "week", "month", "billing", "custom"]
Dimension = Literal["day", "provider", "location", "user", "device", "media_type", "traffic_class", "delivery",
                    "network"]  # fmt: skip


def _default_dimensions() -> list[Dimension]:
    return ["provider", "user", "delivery"]


@router.get("/usage")
def storage_usage(
    db: DB,
    _: Manager,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
    location_id: uuid.UUID | None = None,
    period: Period | None = None,
    start: date | None = None,
    end: date | None = None,
) -> dict[str, Any]:
    """Cloud Usage: usage per location and day with estimated costs (``estimated`` is always true), transfers by
    provider, location, user, device, media type, delivery, network and traffic class, cache, operations,
    replication, provider costs with billed charges, budget, remaining allowances, active streams, abnormal usage
    and enforcement per location. ``period`` (``day``, ``week``, ``month``, ``billing``, ``custom`` with
    ``start``/``end``) replaces ``days``."""
    return costs.usage_report(db, days=days, location_id=location_id, period=period, start=start, end=end)


class ReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=30, ge=1, le=366)
    period: Period | None = None
    start: date | None = None
    end: date | None = None
    dimensions: list[Dimension] = Field(default_factory=_default_dimensions, max_length=9)


@router.post("/reports", status_code=status.HTTP_201_CREATED, dependencies=NO_DEMO)
def create_report(db: DB, user: Manager, body: ReportIn | None = None) -> dict[str, Any]:
    """Write a storage report (JSON, a usage CSV and a transfers CSV grouped by ``dimensions``) for the period under
    ``data_dir/exports/storage-reports``."""
    body = body or ReportIn()
    return costs.create_report(db, actor=user, days=body.days, period=body.period, start=body.start, end=body.end,
                               dimensions=body.dimensions)  # fmt: skip


@router.get("/reports/{report_id}")
def download_report(
    report_id: str,
    _: Manager,
    format: Literal["json", "csv"] = "json",
    table: Literal["usage", "transfers"] = "usage",
) -> FileResponse:
    path = costs.report_path(report_id, format, table)
    media_type = "application/json" if format == "json" else "text/csv; charset=utf-8"
    suffix = "-transfers" if format == "csv" and table == "transfers" else ""
    filename = f"sonara-storage-report-{date.today().isoformat()}{suffix}.{format}"
    return FileResponse(path, media_type=media_type, filename=filename, headers={"Cache-Control": "no-store"})


# --- pricing presets, billed charges ------------------------------------------------------------------------------


@router.get("/pricing-presets")
def pricing_presets(_: Manager) -> dict[str, Any]:
    """Dated copies of providers' published prices to start a profile from ("check your provider's current
    prices"), and what an own formula may use."""
    return {"items": pricing.presets(), "notice": pricing.PRESET_NOTICE, "formula": pricing.formula_help()}


class ChargeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: uuid.UUID
    period_start: date = Field(description="Any day of the billing period the charge is for")
    amount: Decimal = Field(ge=0, le=Decimal("9999999999"), decimal_places=4)
    currency: str = Field(min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    note: str | None = Field(default=None, max_length=500)


@router.get("/billed-charges")
def list_charges(db: DB, _: Manager, provider_id: uuid.UUID | None = None) -> dict[str, Any]:
    return {"items": billing.list_charges(db, provider_id=provider_id)}


@router.post("/billed-charges", status_code=status.HTTP_201_CREATED, dependencies=NO_DEMO)
def add_charge(body: ChargeIn, db: DB, user: Manager, ip: ClientIP) -> dict[str, Any]:
    """Record a charge from a provider's bill for the billing period containing ``period_start``."""
    provider = location_service.get_provider(db, body.provider_id)
    return billing.add_charge(db, provider, day=body.period_start, amount=body.amount, currency=body.currency,
                              note=body.note, actor=user, ip_address=ip)  # fmt: skip


@router.delete("/billed-charges/{charge_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=NO_DEMO)
def delete_charge(charge_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> Response:
    billing.delete_charge(db, charge_id, actor=user, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/billing-periods")
def billing_periods(db: DB, _: Manager, provider_id: uuid.UUID | None = None,
                    count: Annotated[int, Query(ge=1, le=24)] = 12) -> dict[str, Any]:  # fmt: skip
    """The current and previous billing periods of the installation or a provider (newest first)."""
    return {"items": billing.recent_periods(db, provider_id=provider_id, count=count)}


# --- budget, enforcement ------------------------------------------------------------------------------------------


@router.get("/budget")
def budget(db: DB, _: Manager) -> dict[str, Any]:
    """The budget settings (``/settings/storage_budget``), each scope's last evaluation and its flags."""
    return budgets.overview(db)


@router.post("/budget/check", dependencies=NO_DEMO)
def check_budget(db: DB, _: Manager) -> dict[str, Any]:
    """Evaluate budgets and alerts now (they're also evaluated every five minutes)."""
    budgets.evaluate(db)
    return budgets.overview(db)


@router.get("/enforcement")
def enforcement(db: DB, _: Manager) -> dict[str, Any]:
    """What each location's delivery methods can enforce: ``strict`` (proxied, gateway) or ``estimated`` (direct
    links, which can't be revoked before they expire)."""
    items = []
    for location in location_service.list_locations(db):
        caps = metering.capabilities(db, location)
        items.append({"location": {"id": str(location.id), "name": location.name,
                                   "provider": location.provider.name, "kind": location.provider.kind},
                      "mode": caps["mode"], "effective": caps["effective"], "capabilities": caps})  # fmt: skip
    return {"items": items, "notes": [metering.DIRECT_NOTE, metering.PROXIED_NOTE, metering.GATEWAY_NOTE]}
