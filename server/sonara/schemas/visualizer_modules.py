"""Shapes of what modules add to the Visualizer (Phase 44): importers for files of other programs, and module visualizers."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, Written
from sonara.schemas.visualizer import Flashing, Motion, VisualizerNoteOut
from sonara.services.visualizer import registry


class VisualizerImporterOut(Schema):
    """A kind of file a module can turn into a preset. ``suffixes``: which files to offer (``.milk``). ``healthy`` false: the
    module didn't answer Sonara's last health check, so it may not answer now."""

    module_id: str
    module_name: str
    key: str
    label: str
    description: str | None
    suffixes: list[str]
    healthy: bool


class VisualizerModuleStageOut(Schema):
    """A module visualizer: a custom component that draws to the music in its sandboxed frame, instead of a preset.
    ``ref``: ``<module id>:<component id>``, as in ``now_playing.visualizer`` of a theme. ``hears``: ``analysis`` (all the
    Visualizer hears), ``spectrum`` (64 bands) or null. ``url`` and ``capabilities`` as in ``GET /modules/extensions``."""

    ref: str
    module_id: str
    module_name: str
    component_id: str
    title: str
    description: str | None
    hears: Literal["analysis", "spectrum"] | None
    url: str
    capabilities: list[str]


class VisualizerModulesOut(Schema):
    importers: list[VisualizerImporterOut]
    visualizers: list[VisualizerModuleStageOut]


class VisualizerModuleImportIn(Written):
    """A file as text: its name (with its ending) and what is in it."""

    name: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=registry.MAX_SOURCE_TEXT)


class VisualizerModuleImportOut(Schema):
    """What the module made of the file. ``document`` is complete, its pictures inside; nothing is saved yet. ``notes``: what
    Sonara changed about it. ``said``: what the module says about it (parts of the file it couldn't take over)."""

    module_id: str
    module_name: str
    document: dict[str, Any]
    name: str
    category: str
    flashing: Flashing
    motion: Motion
    requirements: dict[str, Any]
    notes: list[VisualizerNoteOut]
    said: list[str]
