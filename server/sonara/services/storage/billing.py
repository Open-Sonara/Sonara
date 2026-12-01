"""Billed charges (spec §50.21.8: estimated usage costs kept apart from billed charges; Phase 34).

An administrator enters what a provider's bill said for a billing period (``storage_billed_charges``); Cloud Usage
shows it next to Sonara's estimate for the same period. Sonara never reads a provider's billing data itself.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.timeutil import utcnow
from sonara.models import StorageBilledCharge, StorageProvider, User
from sonara.services import audit
from sonara.services.storage import metering


def list_charges(db: Session, *, provider_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    from sonara.services.storage.cloud_usage import charge_json

    stmt = select(StorageBilledCharge).order_by(StorageBilledCharge.period_start.desc(),
                                                StorageBilledCharge.created_at.desc())  # fmt: skip
    if provider_id is not None:
        stmt = stmt.where(StorageBilledCharge.provider_id == provider_id)
    return [charge_json(c) for c in db.scalars(stmt.limit(500))]


def add_charge(db: Session, provider: StorageProvider, *, day: date, amount: Decimal, currency: str,
               note: str | None, actor: User, ip_address: str | None = None) -> dict[str, Any]:  # fmt: skip
    """Record a billed charge for the provider's billing period containing ``day``."""
    from sonara.services.storage.cloud_usage import charge_json

    start, end = metering.period_containing(metering.cycle_day(db, provider_id=provider.id), day)
    charge = StorageBilledCharge(provider_id=provider.id, period_start=start, period_end=end, amount=amount,
                                 currency=currency.upper(), note=(note or "").strip() or None,
                                 created_by_id=actor.id)  # fmt: skip
    db.add(charge)
    db.flush()
    db.refresh(charge)
    audit.record(db, "storage.billed_charge.create", actor=actor, target_type="storage_provider",
                 target_id=provider.id, ip_address=ip_address,
                 details={"provider": provider.name, "period_start": start.isoformat(), "amount": str(amount),
                          "currency": charge.currency})  # fmt: skip
    return charge_json(charge)


def delete_charge(db: Session, charge_id: uuid.UUID, *, actor: User, ip_address: str | None = None) -> None:
    charge = db.get(StorageBilledCharge, charge_id)
    if charge is None:
        raise NotFound("Billed charge not found.")
    audit.record(db, "storage.billed_charge.delete", actor=actor, target_type="storage_provider",
                 target_id=charge.provider_id, ip_address=ip_address,
                 details={"period_start": charge.period_start.isoformat(), "amount": str(charge.amount),
                          "currency": charge.currency})  # fmt: skip
    db.delete(charge)


def recent_periods(
    db: Session, *, provider_id: uuid.UUID | None = None, count: int = 12
) -> list[dict[str, Any]]:
    """The current and previous billing periods, newest first (end shown inclusive)."""
    cycle = metering.cycle_day(db, provider_id=provider_id)
    out = []
    day = utcnow().date()
    for _ in range(max(1, count)):
        start, end = metering.period_containing(cycle, day)
        out.append({"start": start.isoformat(), "end": (end - timedelta(days=1)).isoformat()})
        day = start - timedelta(days=1)
    return out
