"""Shapes of collections of presets (Phase 44; ``api/v1/visualizer_collections.py``)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime, Written
from sonara.schemas.visualizer import (
    Visibility,
    VisualizerChangeOut,
    VisualizerNoteOut,
    VisualizerPackageOut,
    VisualizerPresetBrief,
)
from sonara.services.visualizer.collections import DeviceType

Order = Literal["sequential", "random", "weighted"]


class VisualizerSwitch(Schema):
    """When the next preset comes: with every song (``track``), after ``seconds`` (``time``), after ``beats`` that were heard
    (``beat``), or in the first quiet part after ``seconds`` (``quiet``)."""

    on: Literal["track", "time", "beat", "quiet"]
    seconds: int
    beats: int


class VisualizerTransition(Schema):
    type: str
    duration: float


class VisualizerCollectionOut(Schema):
    """A collection in a list. ``count``: its presets, also those that are gone. ``previews``: up to four of them.
    ``rotation``: it's the one that plays when you chose nothing else. ``devices``, ``device_types`` and ``themes``: where it
    plays by itself (``devices`` only on your own ones)."""

    id: uuid.UUID
    name: str
    description: str
    origin: Literal["own", "copy", "import", "template", "module"]
    mine: bool
    shared_by: str | None
    visibility: Visibility
    rotation: bool
    count: int
    order: Order
    switch: VisualizerSwitch
    previews: list[VisualizerPresetBrief]
    devices: list[uuid.UUID]
    device_types: list[DeviceType]
    themes: list[str]
    package: VisualizerPackageOut | None
    version: int
    created_at: UTCDateTime
    updated_at: UTCDateTime


class VisualizerCollectionPage(Schema):
    items: list[VisualizerCollectionOut]
    next_cursor: str | None


class VisualizerCollectionDetail(VisualizerCollectionOut):
    """``config``: what ``PATCH`` takes. ``presets``: those of its presets you can see, by reference; ``missing`` the others
    (gone, or no longer shared). ``hidden_from_others``: private presets of yours in a shared one, which nobody else sees.
    ``changes``: what you changed on an installed one."""

    config: dict[str, Any]
    presets: dict[str, VisualizerPresetBrief]
    missing: list[str]
    hidden_from_others: list[str]
    changes: list[VisualizerChangeOut]


class VisualizerCollectionSaved(Schema):
    collection: VisualizerCollectionDetail
    notes: list[VisualizerNoteOut]


class VisualizerCollectionCreate(Written):
    name: str = Field(max_length=1000)
    description: str = Field(default="", max_length=4000)
    config: dict[str, Any] = Field(default_factory=dict)


class VisualizerCollectionUpdate(Written):
    """``version``: the one the change was made from. ``config`` replaces the whole config. ``rotation`` true: it plays when
    nothing else was chosen (instead of the one that did so far)."""

    version: int = Field(ge=1)
    name: str | None = Field(default=None, max_length=1000)
    description: str | None = Field(default=None, max_length=4000)
    config: dict[str, Any] | None = None
    visibility: Visibility | None = None
    rotation: bool | None = None


class VisualizerCollectionImport(Written):
    collection: dict[str, Any]
    name: str | None = Field(default=None, max_length=1000)


class VisualizerCollectionUpdated(Schema):
    """``changes``: what is different from the version before, ``lost``: changes of yours that no longer fit."""

    collection: VisualizerCollectionDetail
    previous_version: str | None
    version: str
    changes: list[VisualizerChangeOut]
    lost: list[VisualizerChangeOut]
    dry_run: bool


# --- what can be played ---------------------------------------------------------------------------------------------------


class VisualizerPlayable(VisualizerPresetBrief):
    """``version``: of the document (``GET /visualizer/presets/{ref}``); one that was loaded before is still good while it's
    the same. ``requirements``: what a browser needs, so one that can't draw it leaves it out."""

    weight: int
    version: int
    requirements: dict[str, Any]


class VisualizerSkippedPreset(Schema):
    """``reason``: ``missing``, ``left_out`` (you took it out of rotations), ``category`` (you switched its kind off) or
    ``strong`` (you haven't allowed strong effects on this device)."""

    ref: str
    name: str | None
    reason: Literal["missing", "left_out", "category", "strong"]


class VisualizerCollectionResolved(Schema):
    """A collection as a player goes through it: what can be shown to you on this device, in its order."""

    id: uuid.UUID
    name: str
    version: int
    order: Order
    switch: VisualizerSwitch
    transition: VisualizerTransition | None
    items: list[VisualizerPlayable]
    skipped: list[VisualizerSkippedPreset]
