"""Sonara Visualizer (Phase 44), foundation routes: what this server offers, and a person's settings, for them and for each
of their devices. The other areas have their own routers: ``visualizer_presets``, ``visualizer_collections``,
``visualizer_rules``, ``visualizer_images``, ``visualizer_usage``, ``visualizer_timelines``, ``visualizer_analysis``,
``visualizer_live`` and ``visualizer_lights``. Who may call: ``api/visualizer_common.py``.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Body

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import VizPerson, VizUser, limit_writes, visualizer_router
from sonara.schemas.visualizer import (
    VisualizerCapabilities,
    VisualizerDeviceSettingsOut,
    VisualizerSettingsOut,
)
from sonara.services.visualizer import capabilities, config, devices, preferences

router = visualizer_router()


@router.get("/capabilities")
def visualizer_capabilities(db: DB, user: VizUser) -> VisualizerCapabilities:
    """What there is for you here: which parts this server offers, format versions and limits."""
    return VisualizerCapabilities.model_validate(capabilities.of(db, user))


# --- settings (also while the Visualizer is off, so it can be turned on again) ----------------------------------------------


def _settings(db: DB, found: preferences.VisualizerPreferences) -> VisualizerSettingsOut:
    return VisualizerSettingsOut(settings=found.model_dump(mode="json"), server_enabled=config.enabled(db))


@router.get("/settings")
def visualizer_settings(db: DB, user: VizPerson) -> VisualizerSettingsOut:
    """Your settings. They hold on every device."""
    return _settings(db, preferences.get(db, user))


@router.patch("/settings")
def visualizer_settings_update(
    db: DB, user: VizPerson, limiter: Limiter, body: dict[str, Any] = Body()
) -> VisualizerSettingsOut:
    """Change some of them. A section (``palette``, ``lyrics``, ``safety``, ``privacy``) changes only what it names; null puts
    a setting or a whole section back to its default."""
    limit_writes(limiter, user)
    return _settings(db, preferences.update(db, user, body))


@router.get("/settings/devices/{device_id}")
def visualizer_device_settings(device_id: uuid.UUID, db: DB, user: VizPerson) -> VisualizerDeviceSettingsOut:
    """How the Visualizer runs on one of your devices."""
    return _device(devices.get(db, user, device_id))


@router.put("/settings/devices/{device_id}")
def visualizer_device_settings_save(
    device_id: uuid.UUID, db: DB, user: VizPerson, limiter: Limiter, body: dict[str, Any] = Body()
) -> VisualizerDeviceSettingsOut:
    """Save all settings of a device; what is left out goes back to its default."""
    limit_writes(limiter, user)
    return _device(devices.put(db, user, device_id, body))


def _device(found: devices.Stored) -> VisualizerDeviceSettingsOut:
    return VisualizerDeviceSettingsOut(
        device_id=found.device_id, settings=found.settings.model_dump(mode="json"), updated_at=found.updated_at
    )  # fmt: skip
