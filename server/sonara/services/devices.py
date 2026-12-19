"""A listener's devices (browsers, apps, speakers): registration, names, groups, quality overrides and Connect status.

A person sees at most :data:`MAX_DEVICES`. Phase 43: registering another hides the one that has been away longest
instead of deleting it, so plays and traffic keep the name of the device they came from; it's back in the list as soon
as it connects again (:func:`used`)."""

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
MAX_HIDDEN = 1000  # a browser that forgets its id registers anew every time; past this the oldest are deleted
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


def views(db: Session, user_id: uuid.UUID, *, include_hidden: bool = False) -> list[DeviceView]:
    """The person's devices, most recently active first."""
    stmt = select(Device).where(Device.user_id == user_id)
    if not include_hidden:
        stmt = stmt.where(Device.hidden_at.is_(None))
    return _views(
        user_id,
        list(db.scalars(stmt.order_by(Device.last_active_at.desc().nulls_last(), Device.created_at.desc()))),
    )


def view(device: Device) -> DeviceView:
    return _views(device.user_id, [device])[0]


def _views(user_id: uuid.UUID, devices: list[Device]) -> list[DeviceView]:
    online = connect.online_ids(user_id, [d.id for d in devices])
    active = connect.active_device(user_id)
    return [DeviceView(d, d.id in online, d.id == active and d.id in online) for d in devices]


def remove(db: Session, device: Device) -> None:
    """Delete a device. Its plays keep its name (``device_label``): the months it played in are counted again under
    it, since the rollups tell devices apart (Phase 43); summarized plays follow."""
    from sonara.services.timemachine import aggregates, sealing

    aggregates.invalidate_device(db, device.id, device.user_id)
    label = f"l:{device.name[:120]}" if device.name else ""
    sealing.client_renamed(db, device.user_id, f"d:{device.id}", label)
    db.delete(device)


def _make_room(db: Session, user_id: uuid.UUID) -> bool:
    """Hide the devices that have been away the longest until there's room for one more (never one that is connected).
    False when all of them are connected."""
    shown = select(Device).where(Device.user_id == user_id, Device.hidden_at.is_(None))
    count = db.scalar(select(func.count()).select_from(shown.subquery())) or 0
    if count < MAX_DEVICES:
        return True
    online = connect.online_ids(
        user_id,
        list(db.scalars(select(Device.id).where(Device.user_id == user_id, Device.hidden_at.is_(None)))),
    )
    away = list(
        db.scalars(
            shown.where(Device.id.not_in(online or {uuid.UUID(int=0)}))
            .order_by(Device.last_active_at.asc().nulls_first(), Device.created_at.asc())
            .limit(count - MAX_DEVICES + 1)
        )
    )
    now = utcnow()
    for device in away:
        device.hidden_at = now
    db.flush()
    oldest = (
        select(Device)
        .where(Device.user_id == user_id, Device.hidden_at.is_not(None))
        .order_by(Device.hidden_at.desc(), Device.id.desc())
        .offset(MAX_HIDDEN)
    )
    for device in list(db.scalars(oldest)):
        remove(db, device)
    db.flush()
    return bool(away)


def used(db: Session, device: Device) -> None:
    """The device is in use: its last activity is now, and a hidden one is back in the list (in place of the one away
    the longest; if all the others are connected, beside them)."""
    device.last_active_at = utcnow()
    if device.hidden_at is not None:
        _make_room(db, device.user_id)
        device.hidden_at = None


def register(db: Session, user: User, *, name: str, device_type: str, client_name: str | None,
             client_version: str | None, capabilities: dict[str, Any]) -> Device:  # fmt: skip
    if not _make_room(db, user.id):
        raise Conflict(f"You have {MAX_DEVICES} connected devices. Disconnect one first.")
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
