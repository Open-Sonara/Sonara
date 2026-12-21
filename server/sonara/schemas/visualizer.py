"""Shapes of the Visualizer's API that several of its areas share (Phase 44): capabilities, settings and presets. Each builder
adds their own in ``schemas/visualizer_<area>.py``.

A preset's document is an object here on purpose: its shape is the engine's (``services/visualizer/documents.py`` checks it),
and an answer hands out what was checked when it was stored.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime, Written

Flashing = Literal["none", "mild", "strong"]
Motion = Literal["still", "low", "medium", "high"]
Visibility = Literal["private", "server"]


# --- what is there --------------------------------------------------------------------------------------------------------


class VisualizerFormats(Schema):
    """Versions this server reads and writes. ``catalog_etag`` changes with the layers and presets that come with it."""

    preset: int
    catalog: int
    catalog_etag: str


class VisualizerCategoryOut(Schema):
    """A kind of preset, in the engine's order."""

    id: str
    label: str
    description: str


class VisualizerLimits(Schema):
    """``document``: what a preset may hold (layers, bytes, characters …), as the engine's catalog says."""

    max_hz: int
    max_presets: int
    max_images: int
    document: dict[str, int]


class VisualizerThemeOut(Schema):
    """What the theme this person uses says about the Visualizer; it counts where they set nothing themselves. ``theme`` null:
    Sonara's own look. ``suggested``: a preset template the theme names that they haven't installed. ``palette``: where colors
    come from. ``transition``: one of the engine's."""

    theme: str | None
    preset: str | None
    suggested: str | None
    palette: Literal["preset", "artwork", "theme"] | None
    transition: str | None


class VisualizerCapabilities(Schema):
    stored_analysis: bool
    displays: bool
    overlays: bool
    external_streams: bool
    lights: bool
    usage: bool
    can_edit: bool
    can_manage: bool
    formats: VisualizerFormats
    default_preset: str
    categories: list[VisualizerCategoryOut]
    limits: VisualizerLimits
    theme: VisualizerThemeOut


# --- settings -------------------------------------------------------------------------------------------------------------


class VisualizerSettingsOut(Schema):
    """A person's settings (``services/visualizer/preferences.py`` describes them). ``server_enabled`` false: the
    Visualizer is off for everyone here, whatever they say."""

    settings: dict[str, Any]
    server_enabled: bool


class VisualizerDeviceSettingsOut(Schema):
    """``updated_at`` null: nothing was saved for this device, these are the defaults."""

    device_id: uuid.UUID
    settings: dict[str, Any]
    updated_at: UTCDateTime | None


# --- presets --------------------------------------------------------------------------------------------------------------


class VisualizerMarksOut(Schema):
    """What this person noted about a preset. ``controls``: their own values, by the control's id."""

    favorite: bool = False
    skip_rotation: bool = False
    controls: dict[str, Any] = Field(default_factory=dict)
    uses: int = 0
    last_used_at: UTCDateTime | None = None


class VisualizerPackageOut(Schema):
    """Where an installed preset or collection comes from. ``update``: a newer version there is. ``part_of_collection``: it
    came with a collection and is updated with it."""

    id: str
    version: str | None
    update: str | None = None
    part_of_collection: bool = False


class VisualizerChangeOut(Schema):
    """Something that is different, in words (``label``: "Bars: Gap"). ``code`` ``lost``: a change that no longer fits."""

    path: str
    code: Literal["added", "removed", "changed", "moved", "lost"]
    label: str


class VisualizerPresetBrief(Schema):
    """What other lists show of a preset."""

    ref: str
    name: str
    category: str
    flashing: Flashing
    motion: Motion
    preview_url: str | None


class VisualizerPresetOut(Schema):
    """A preset in a list. ``ref`` names it everywhere (``builtin:aurora``, ``preset:<uuid>``). ``origin`` ``builtin``: it
    comes with Sonara. ``mine``: this person can change it. ``shared_by``: who shares it, when it isn't theirs.
    ``requirements``: what a browser needs (``backends``, ``cost``, ``code``, ``images``, ``sources``, ``groups``)."""

    ref: str
    name: str
    description: str
    author: str
    license: str
    category: str
    tags: list[str]
    origin: Literal["builtin", "own", "copy", "import", "template", "module"]
    mine: bool
    shared_by: str | None
    visibility: Visibility
    flashing: Flashing
    motion: Motion
    requirements: dict[str, Any]
    preview_url: str | None
    source_format: str | None
    package: VisualizerPackageOut | None
    version: int
    created_at: UTCDateTime | None
    updated_at: UTCDateTime | None
    marks: VisualizerMarksOut


class VisualizerPresetPage(Schema):
    items: list[VisualizerPresetOut]
    next_cursor: str | None


class VisualizerPresetDetail(VisualizerPresetOut):
    """``document``: what is drawn. ``changed``: the paths this person changed on an installed one, ``changes`` the same in
    words."""

    document: dict[str, Any]
    changed: list[str]
    changes: list[VisualizerChangeOut]


class VisualizerNoteOut(Schema):
    """Something about a document that was changed when it was saved: ``dropped`` (a key this version doesn't know) or
    ``raised`` (it flashes or moves more than it said)."""

    path: str
    code: str
    message: str


class VisualizerPresetSaved(Schema):
    preset: VisualizerPresetDetail
    notes: list[VisualizerNoteOut]


class VisualizerPresetCreate(Written):
    document: dict[str, Any]


class VisualizerPresetUpdate(Written):
    """``version``: the one the change was made from (409 when somebody saved in between). ``name``, ``description``,
    ``category`` and ``tags`` change the document's own. ``visibility`` ``server``: others here can use and copy it.
    ``preview_image_id``: a picture of the kind ``preview`` that lists show it by, null for none."""

    version: int = Field(ge=1)
    document: dict[str, Any] | None = None
    name: str | None = Field(default=None, max_length=1000)
    description: str | None = Field(default=None, max_length=4000)
    category: str | None = Field(default=None, max_length=40)
    tags: list[str] | None = Field(default=None, max_length=50)
    visibility: Visibility | None = None
    preview_image_id: uuid.UUID | None = None


class VisualizerMarksIn(Written):
    """What to change. ``controls``: control id → value, null puts one back to the preset's; null for all of them."""

    favorite: bool | None = None
    skip_rotation: bool | None = None
    controls: dict[str, Any] | None = None
