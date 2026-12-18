"""A listener's devices (browsers, apps, speakers): registration, names, quality overrides and Connect status."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import Device, User
from sonara.services import connect

MAX_DEVICES = 50
DEVICE_TYPES = ("browser", "desktop", "mobile", "tablet", "tv", "speaker", "other")
QUALITY_OVERRIDES = ("original", "high", "standard", "data_saver")


@dataclass(frozen=True, slots=True)
class DeviceView:
    device: Device
    online: bool
    active: bool


def get_own(db: Session, user: User, device_id: uuid.UUID) -> Device:
    device = db.get(Device, device_id)
    if device is None or device.user_id != user.id:
        raise NotFound("Device not found.")
    return device


def views(db: Session, user_id: uuid.UUID) -> list[DeviceView]:
    devices = list(
        db.scalars(
            select(Device)
            .where(Device.user_id == user_id)
            .order_by(Device.last_active_at.desc().nulls_last(), Device.created_at.desc())
        )
    )
    online = connect.online_ids(user_id, [d.id for d in devices])
    active = connect.active_device(user_id)
    return [DeviceView(d, d.id in online, d.id == active and d.id in online) for d in devices]


def remove(db: Session, device: Device) -> None:
    """Delete a device. Its plays keep its name (``device_label``): the months it played in are counted again under
    it, since the rollups tell devices apart (Phase 43)."""
    from sonara.services.timemachine import aggregates

    aggregates.invalidate_device(db, device.id, device.user_id)
    db.delete(device)


def register(db: Session, user: User, *, name: str, device_type: str, client_name: str | None,
             client_version: str | None, capabilities: dict[str, Any]) -> Device:  # fmt: skip
    count = db.scalar(select(func.count()).select_from(Device).where(Device.user_id == user.id)) or 0
    if count >= MAX_DEVICES:
        # Make room by forgetting the devices that have been away the longest (never one that is connected).
        online = connect.online_ids(
            user.id, list(db.scalars(select(Device.id).where(Device.user_id == user.id)))
        )
        stale = db.scalars(
            select(Device)
            .where(Device.user_id == user.id, Device.id.not_in(online or {uuid.UUID(int=0)}))
            .order_by(Device.last_active_at.asc().nulls_first(), Device.created_at.asc())
            .limit(count - MAX_DEVICES + 1)
        )
        removed = 0
        for device in stale:
            remove(db, device)
            removed += 1
        if removed == 0:
            raise Conflict(f"You have {MAX_DEVICES} connected devices. Disconnect one first.")
        db.flush()
    device = Device(user_id=user.id, name=name.strip(), device_type=device_type, client_name=client_name,
                    client_version=client_version, capabilities=capabilities, last_active_at=utcnow())  # fmt: skip
    db.add(device)
    db.flush()
    return device


def snapshot(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    """What a Connect client needs to show the device picker: devices, the active one and the last state."""
    from sonara.schemas.devices import DeviceOut

    items = views(db, user_id)
    active = next((v.device.id for v in items if v.active), None)
    return {
        "devices": [DeviceOut.from_view(v).model_dump(mode="json") for v in items],
        "active_device_id": str(active) if active else None,
        "state": connect.get_state(user_id),
        "server_time": utcnow().isoformat(),
    }
