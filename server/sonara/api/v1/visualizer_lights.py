"""Sonara Visualizer (Phase 44), lights (``/visualizer/lights``): lamps that follow somebody's music, and the devices an
administrator entered. Who may call, limits and sizes: ``api/visualizer_common.py``.

``VizEditor`` for people (``visualizer.use``, never demo guests), ``VizManager`` for the devices. Nothing here is open to API keys.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Body, Response

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizManager,
    limit_reads,
    limit_writes,
    refuse_demo,
    visualizer_router,
)
from sonara.core.ratelimit import Limit
from sonara.models import User
from sonara.schemas.visualizer_lights import (
    LightChecked,
    LightDevice,
    LightDeviceCreate,
    LightDevices,
    LightDeviceUpdate,
    LightLook,
    LightLooked,
    LightPaired,
    LightPairing,
    LightSessionOut,
    LightSessionStart,
    LightSessionStopped,
    LightSettingsOut,
    LightsOut,
    LightTested,
)
from sonara.services.visualizer.lights import devices, service

router = visualizer_router()


def _limit_devices(limiter: Limiter, user: User) -> None:
    """What contacts a device: 30 a minute (a page that pairs a bridge asks every two seconds)."""
    limiter.consume(Limit(f"visualizer-light-ask:{user.id}", 30, 60))


# --- people ---------------------------------------------------------------------------------------------------------------


@router.get("/lights")
def visualizer_lights(db: DB, user: VizEditor, limiter: Limiter) -> LightsOut:
    """The lights you may use, how they follow your music, and whether they do now."""
    refuse_demo(user, "lights")
    limit_reads(limiter, user)
    return LightsOut.model_validate(service.overview(db, user))


@router.patch("/lights/settings")
def visualizer_lights_settings(
    db: DB, user: VizEditor, limiter: Limiter, body: dict[str, Any] = Body()
) -> LightSettingsOut:
    """Change some of how they follow your music; null puts one back to its default. Lights that are on follow at once."""
    refuse_demo(user, "lights")
    limit_writes(limiter, user)
    return LightSettingsOut(settings=service.change_choices(db, user, body))


@router.get("/lights/session")
def visualizer_lights_session(db: DB, user: VizEditor, limiter: Limiter) -> LightSessionOut:
    """The lights that are on now, or why the last ones went off."""
    del db
    refuse_demo(user, "lights")
    limit_reads(limiter, user)
    return LightSessionOut.model_validate(service.session(user))


@router.put("/lights/session")
def visualizer_lights_on(
    db: DB, user: VizEditor, limiter: Limiter, body: LightSessionStart | None = None
) -> LightSessionOut:
    """Lights on, or on with other devices or another player. Answers once the devices did, after three seconds at the latest."""
    refuse_demo(user, "lights")
    limit_writes(limiter, user)
    wanted = body or LightSessionStart()
    return LightSessionOut.model_validate(
        service.switch_on(db, user, device_id=wanted.device_id, lights=wanted.lights)
    )


@router.delete("/lights/session")
def visualizer_lights_off(db: DB, user: VizEditor, limiter: Limiter) -> LightSessionStopped:
    """Lights off, and as they were before."""
    refuse_demo(user, "lights")
    limit_writes(limiter, user)
    return LightSessionStopped.model_validate(service.switch_off(db, user))


# --- administrators -------------------------------------------------------------------------------------------------------


@router.get("/lights/devices")
def visualizer_light_devices(db: DB, user: VizManager) -> LightDevices:
    """Every device, without its key."""
    del user
    return LightDevices.model_validate({"items": devices.listing(db)})


@router.post("/lights/devices", status_code=201)
def visualizer_light_create(
    body: LightDeviceCreate, db: DB, user: VizManager, limiter: Limiter
) -> LightDevice:
    """Save a device. It isn't contacted: look at it first (``probe``) or check it afterwards."""
    limit_writes(limiter, user)
    return LightDevice.model_validate(devices.view(devices.create(db, user, body.model_dump(mode="python"))))


@router.post("/lights/devices/probe")
def visualizer_light_probe(body: LightLook, db: DB, user: VizManager, limiter: Limiter) -> LightLooked:
    """What is at an address, before it's saved: its name, its lamps, and what to know about it. Changes nothing."""
    _limit_devices(limiter, user)
    return LightLooked.model_validate(devices.look(db, user, body.model_dump(mode="python")))


@router.post("/lights/devices/pair")
def visualizer_light_pair(body: LightPairing, db: DB, user: VizManager, limiter: Limiter) -> LightPaired:
    """Pair a Hue bridge: call it, press the button on the bridge, call it again within 30 seconds."""
    _limit_devices(limiter, user)
    return LightPaired.model_validate(devices.pair(db, user, body.address, body.certificate))


@router.get("/lights/devices/{light_id}")
def visualizer_light_device(light_id: uuid.UUID, db: DB, user: VizManager) -> LightDevice:
    """One device, without its key."""
    del user
    return LightDevice.model_validate(devices.view(devices.get(db, light_id)))


@router.patch("/lights/devices/{light_id}")
def visualizer_light_update(
    light_id: uuid.UUID, body: LightDeviceUpdate, db: DB, user: VizManager, limiter: Limiter
) -> LightDevice:
    """Change what is named. A new address of a Home Assistant needs its token again."""
    limit_writes(limiter, user)
    changes = body.model_dump(mode="python", exclude_unset=True)
    return LightDevice.model_validate(
        devices.view(devices.change(db, user, devices.get(db, light_id), changes))
    )


@router.delete("/lights/devices/{light_id}", status_code=204)
def visualizer_light_delete(light_id: uuid.UUID, db: DB, user: VizManager, limiter: Limiter) -> Response:
    """Forget a device and its key. Lights that are on with it go back to how they were."""
    limit_writes(limiter, user)
    devices.delete(db, user, devices.get(db, light_id))
    return Response(status_code=204)


@router.post("/lights/devices/{light_id}/check")
def visualizer_light_check(light_id: uuid.UUID, db: DB, user: VizManager, limiter: Limiter) -> LightChecked:
    """Ask it how it is and what it has now."""
    _limit_devices(limiter, user)
    return LightChecked.model_validate(devices.check(db, user, devices.get(db, light_id)))


@router.post("/lights/devices/{light_id}/test")
def visualizer_light_test(light_id: uuid.UUID, db: DB, user: VizManager, limiter: Limiter) -> LightTested:
    """Three seconds of colors that come and go once, then as before."""
    _limit_devices(limiter, user)
    return LightTested.model_validate(devices.sweep(db, user, devices.get(db, light_id)))
