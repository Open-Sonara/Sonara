"""Devices and Sonara Connect over HTTP: register, rename, group, quality overrides, status and playback transfer."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from sonara.api.deps import DB, require
from sonara.core.errors import Conflict
from sonara.models import User
from sonara.schemas.common import Items
from sonara.schemas.devices import ConnectOut, DeviceIn, DeviceOut, DeviceUpdateIn, TransferIn
from sonara.services import connect
from sonara.services import devices as service

router = APIRouter(tags=["connect"])
Listener = Annotated[User, Depends(require("library.stream"))]


def _announce(db: DB, user: User) -> None:
    """Tell the user's connected devices that the device list changed."""
    connect.hub.publish(user.id, {"type": "devices", **service.snapshot(db, user.id)})


@router.get("/devices", response_model=Items[DeviceOut])
def list_devices(db: DB, user: Listener, include_hidden: bool = False) -> Items[DeviceOut]:
    items = service.views(db, user.id, include_hidden=include_hidden)
    return Items(items=[DeviceOut.from_view(v) for v in items])


@router.post("/devices", response_model=DeviceOut, status_code=status.HTTP_201_CREATED)
def register_device(body: DeviceIn, db: DB, user: Listener) -> DeviceOut:
    device = service.register(db, user, name=body.name, device_type=body.device_type, client_name=body.client_name,
                              client_version=body.client_version, capabilities=body.capabilities)  # fmt: skip
    return DeviceOut.from_view(service.view(device))


@router.patch("/devices/{device_id}", response_model=DeviceOut)
def update_device(device_id: uuid.UUID, body: DeviceUpdateIn, db: DB, user: Listener) -> DeviceOut:
    device = service.get_own(db, user, device_id)
    if body.name is not None:
        device.name = body.name.strip() or device.name
    if "group_name" in body.model_fields_set:
        device.group_name = body.group_name
    if "quality_override" in body.model_fields_set:
        device.quality_override = body.quality_override
    if "remote_quality_override" in body.model_fields_set:
        device.remote_quality_override = body.remote_quality_override
    db.flush()
    _announce(db, user)
    return DeviceOut.from_view(service.view(device))


@router.delete("/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_device(device_id: uuid.UUID, db: DB, user: Listener) -> Response:
    device = service.get_own(db, user, device_id)
    service.remove(db, device)
    db.flush()
    connect.clear_active_if(user.id, device_id)
    connect.clear_state_if(user.id, device_id)
    connect.hub.publish(user.id, {"type": "revoked"}, to=device_id)  # its open socket closes
    _announce(db, user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/playback/connect", response_model=ConnectOut)
def connect_status(db: DB, user: Listener) -> ConnectOut:
    return ConnectOut.model_validate(service.snapshot(db, user.id))


@router.post("/playback/transfer", response_model=ConnectOut)
def transfer(body: TransferIn, db: DB, user: Listener) -> ConnectOut:
    """Move playback to another connected device. It loads the saved queue and continues from the last state."""
    device = service.get_own(db, user, body.device_id)
    if device.id not in connect.online_ids(user.id, [device.id]):
        raise Conflict("That device isn't connected right now.")
    connect.set_active(user.id, device.id)
    snapshot = service.snapshot(db, user.id)
    connect.hub.publish(user.id, {"type": "transfer", "device_id": str(device.id), "play": body.play,
                                  "state": snapshot["state"]})  # fmt: skip
    connect.hub.publish(user.id, {"type": "devices", **snapshot})
    return ConnectOut.model_validate(snapshot)
