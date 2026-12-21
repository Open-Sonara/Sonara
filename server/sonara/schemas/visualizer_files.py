"""Shapes for bringing presets in and out (Phase 44): copies, files, packages and their updates
(``api/v1/visualizer_presets.py``, ``visualizer_collections.py``, ``visualizer_packages.py``)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, Storable, Written
from sonara.schemas.visualizer import (
    Flashing,
    Motion,
    VisualizerChangeOut,
    VisualizerNoteOut,
    VisualizerPresetDetail,
)

SourceFormat = Literal["shadertoy", "isf", "milkdrop", "butterchurn"]
Name = Storable | None


class VisualizerCopyIn(Schema):
    """``name``: without one it's called "<name> (copy)"."""

    name: Name = Field(default=None, max_length=100)


# --- files ----------------------------------------------------------------------------------------------------------------


class VisualizerPresetImport(Written):
    """``document``: a preset as Sonara exports it, its pictures inside. A preset of another program was turned into one by
    the page; ``source_format`` and ``source_text`` are the file it was, which is kept as it is and can be exported again."""

    document: dict[str, Any]
    name: str | None = Field(default=None, max_length=1000)
    source_format: SourceFormat | None = None
    source_text: str | None = None


class VisualizerPresetCheckIn(Written):
    document: dict[str, Any]


class VisualizerPresetCheck(Schema):
    """What a file is. Nothing of it was kept."""

    name: str
    description: str
    author: str
    license: str
    category: str
    tags: list[str]
    flashing: Flashing
    motion: Motion
    requirements: dict[str, Any]
    notes: list[VisualizerNoteOut]


# --- updates --------------------------------------------------------------------------------------------------------------


class VisualizerUpdateIn(Schema):
    """``version``: which one (without it: the newest this server can use). ``dry_run``: only say what would change."""

    version: str | None = Field(default=None, max_length=32)
    dry_run: bool = False


class VisualizerPresetUpdated(Schema):
    """``changes``: what is different from the version before. ``lost``: changes of yours that no longer fit. After a dry run
    ``preset`` is how it would be, its pictures inside the document."""

    preset: VisualizerPresetDetail
    previous_version: str | None
    version: str
    changes: list[VisualizerChangeOut]
    lost: list[VisualizerChangeOut]
    dry_run: bool


class VisualizerResetIn(Schema):
    """``version``: the one you saw (409 when somebody saved in between). ``paths``: only these of ``changes``; without them
    all of it, and the controls."""

    version: int | None = Field(default=None, ge=1)
    paths: list[str] | None = Field(default=None, min_length=1, max_length=200)


# --- packages -------------------------------------------------------------------------------------------------------------


class VisualizerInstalledOut(Schema):
    """Something you installed. ``ids`` name what it made: ``preset_ref``, ``collection_id`` … ``update``: a newer version
    there is. ``changed``: you changed it (an update keeps that)."""

    package: str
    version: str | None
    update: str | None
    kind: str
    name: str
    ids: dict[str, str]
    changed: bool


class VisualizerInstalledList(Schema):
    items: list[VisualizerInstalledOut]


class VisualizerTemplateIn(Written):
    """``template``: the whole file, as the registry has it."""

    template: dict[str, Any]
    name: str | None = Field(default=None, max_length=100)


class VisualizerTemplateCheck(Schema):
    """What a template file is. ``facts``: how much it flashes and moves (``flashing``, ``motion``), what a browser needs
    (``requirements``) and what is in it. ``installed_version``: you have it already."""

    id: str
    kind: str
    name: str
    version: str
    author: str
    license: str
    description: str
    tags: list[str]
    facts: dict[str, Any] | None
    installed_version: str | None


class VisualizerTemplateInstalled(Schema):
    """``lost``: changes of yours that no longer fit the new version, as paths."""

    id: str
    version: str
    kind: str
    name: str
    preset_ref: str | None = None
    collection_id: str | None = None
    timeline_id: str | None = None
    overlay_id: str | None = None
    lost: list[str] = Field(default_factory=list)
