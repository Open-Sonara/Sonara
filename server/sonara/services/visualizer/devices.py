"""How the Visualizer runs on one of a person's devices (``visualizer_device_settings``): what depends on the machine and
the room, not on the person. The browser keeps a copy, so it starts without asking.

``profile`` and ``quality`` (with ``custom``) say how much work a picture may be, ``backend`` how it's drawn, ``adaptive``
whether resolution follows the frame rate, ``sync_offset_ms`` moves the picture against the sound (a TV or a Bluetooth
speaker is late), ``ambient`` is the slow display with a clock, ``strong_allowed`` says that somebody accepted the
warning about strong effects here, ``default_preset`` wins over the person's own, ``open_as`` how it opens.

A device belongs to one person (``devices``), and its row goes with it. A browser that lost its device id begins with the
defaults again.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, ValidationError, model_validator
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.timeutil import utcnow
from sonara.models import Device, User, VisualizerDeviceSettings
from sonara.services.visualizer import refs
from sonara.services.visualizer.preferences import _Part, problems, tolerant

__all__ = ["Ambient", "CustomQuality", "DeviceSettings", "Stored", "get", "put", "strong_allowed"]


class CustomQuality(_Part):
    """What the profile ``custom`` means: the engine's ``QualitySettings`` (``render/quality.ts``) in the API's spelling, with
    the same ranges; the defaults are the profile ``balanced``."""

    max_fps: int = Field(default=60, ge=10, le=240)
    scale: float = Field(default=1.0, ge=0.25, le=1.0)  # of the screen's resolution
    max_ratio: float = Field(default=1.5, ge=0.5, le=4.0)  # dots per CSS pixel at most
    max_pixels: int = Field(default=2_100_000, ge=100_000, le=33_000_000)
    particles: int = Field(default=20_000, ge=0, le=300_000)
    texture_size: int = Field(default=1024, ge=256, le=8192)
    shader_steps: float = Field(default=0.85, ge=0.25, le=2.0)  # multiplies the steps of a shader
    effects: int = Field(default=2, ge=0, le=3)  # none, the cheap ones, all, all at full resolution
    fft_size: Literal[512, 1024, 2048, 4096, 8192, 16384] = 4096
    analysis_rate: int = Field(default=60, ge=10, le=240)
    antialias: bool = True
    detail_3d: float = Field(default=0.75, ge=0.0, le=1.0)
    live_transitions: bool = True


class Ambient(_Part):
    clock: bool = True
    dim: float = Field(default=0.5, ge=0.05, le=1.0)  # brightness after a while without anybody
    shift: bool = True  # move everything a little from time to time: screens keep what never moves
    timeout_min: int = Field(default=0, ge=0, le=720)  # 0: never goes dark by itself


class DeviceSettings(_Part):
    profile: Literal["off", "battery", "minimal", "low", "balanced", "high", "ultra", "custom"] = "balanced"
    quality: CustomQuality | None = None
    backend: Literal["automatic", "webgl2", "canvas2d", "lite"] = "automatic"
    adaptive: bool = True
    sync_offset_ms: int = Field(default=0, ge=-500, le=500)
    keep_awake: bool = False
    ambient: Ambient = Field(default_factory=Ambient)
    strong_allowed: bool = False
    default_preset: refs.PresetRef | None = None
    open_as: Literal["view", "immersive", "ambient"] = "view"

    @model_validator(mode="after")
    def _custom(self) -> DeviceSettings:
        if self.profile == "custom" and self.quality is None:
            self.quality = CustomQuality()
        return self


@dataclass(frozen=True, slots=True)
class Stored:
    device_id: uuid.UUID
    settings: DeviceSettings
    updated_at: datetime | None  # None: nothing was saved, these are the defaults


def _device(db: Session, user: User, device_id: uuid.UUID) -> Device:
    device = db.get(Device, device_id)
    if device is None or device.user_id != user.id:
        raise NotFound("Device not found.")
    return device


def get(db: Session, user: User, device_id: uuid.UUID) -> Stored:
    """The settings of one of the person's devices. NotFound for anybody else's."""
    _device(db, user, device_id)
    row = db.get(VisualizerDeviceSettings, (user.id, device_id))
    settings = tolerant(DeviceSettings, row.settings if row is not None else None)
    return Stored(device_id, settings, row.updated_at if row is not None else None)


def put(db: Session, user: User, device_id: uuid.UUID, body: dict[str, Any]) -> Stored:
    """Store all settings of a device (what is left out goes back to its default). Tells the person's other tabs: it is one
    of theirs that is set up from another."""
    from sonara.services.visualizer import events, presets

    _device(db, user, device_id)
    try:
        settings = DeviceSettings.model_validate(body)
    except ValidationError as exc:
        raise problems(exc) from exc
    row = db.get(VisualizerDeviceSettings, (user.id, device_id))
    earlier = row.settings.get("default_preset") if row is not None else None
    if settings.default_preset is not None and settings.default_preset != earlier:
        presets.readable(db, user, settings.default_preset, field="default_preset")
    value = settings.model_dump(mode="json")
    if row is None:
        row = VisualizerDeviceSettings(user_id=user.id, device_id=device_id, settings=value)
        db.add(row)
    else:
        row.settings = value
        row.updated_at = utcnow()
    db.flush()
    events.publish(db, user.id, "visualizer.settings.updated", {"what": "device", "device_id": device_id})
    return Stored(device_id, settings, row.updated_at)


def strong_allowed(db: Session, user: User, device_id: uuid.UUID | None) -> bool:
    """Whether presets marked ``strong`` may start by themselves on this device: rules, rotation, Flow, displays and themes
    ask before they choose one."""
    if device_id is None:
        return False
    row = db.get(VisualizerDeviceSettings, (user.id, device_id))
    return row is not None and tolerant(DeviceSettings, row.settings).strong_allowed
