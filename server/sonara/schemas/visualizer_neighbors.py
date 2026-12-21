"""Shapes of the Visualizer on the pages of playlists, Collections, Blends and Time Machine (Phase 44)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, Written

NeighborKind = Literal["playlist", "collection", "blend", "era", "chapter"]


class VisualizerNeighborRule(Schema):
    """What is used while this plays. ``action`` as in ``/visualizer/rules``; ``then``: the same in words. ``preset`` and
    ``collection``: their names. ``problem``: why the rule is passed over (``missing``, ``category``, ``unreadable``)."""

    id: uuid.UUID
    name: str
    enabled: bool
    action: dict[str, Any]
    then: str | None
    preset: str | None
    preset_preview_url: str | None
    collection: str | None
    problem: str | None


class VisualizerNeighborColors(Schema):
    """``basis``: ``artwork`` (its own picture), ``covers`` (of what is in it) or ``none``."""

    basis: Literal["artwork", "covers", "none"]
    primary: str | None
    vivid: str | None
    palette: list[str]


class VisualizerNeighborOut(Schema):
    """``other_rules``: how many more of your rules name this. ``rules_available`` false: rules can't be set on this server
    yet. ``colors`` null: not known on this server yet."""

    kind: NeighborKind
    id: uuid.UUID
    name: str
    rules_available: bool
    rule: VisualizerNeighborRule | None
    other_rules: int
    colors: VisualizerNeighborColors | None


class VisualizerNeighborIn(Written):
    """``action``: a preset or a collection, where colors come from, how strong it is: as in ``/visualizer/rules``."""

    action: dict[str, Any] = Field(max_length=10)
    enabled: bool = True
