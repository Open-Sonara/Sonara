"""Shapes of the numbers a person switched on for themselves (Phase 44; ``api/v1/visualizer_usage.py``)."""

from __future__ import annotations

from datetime import date

from pydantic import Field

from sonara.schemas.common import Schema
from sonara.schemas.visualizer import VisualizerMarksOut


class VisualizerUsedIn(Schema):
    """``starts``: how often it was started since you last said so, ``seconds``: how long it was on the screen."""

    starts: int = Field(default=1, ge=0, le=100)
    seconds: int = Field(default=0, ge=0, le=86_400)


class VisualizerUsedOut(Schema):
    """``counted``: it went into your numbers (you switched them on, and this isn't a private session)."""

    marks: VisualizerMarksOut
    counted: bool


class VisualizerUsedPreset(Schema):
    """``name`` null: the preset is gone."""

    ref: str
    name: str | None
    preview_url: str | None
    starts: int
    seconds: int


class VisualizerUsedDay(Schema):
    day: date
    starts: int
    seconds: int


class VisualizerUsageOut(Schema):
    """Your own numbers; nobody else sees them. ``available`` false: this server keeps none. ``enabled``: you switched them on
    (``privacy.usage``). ``first_day``: since when there are any. ``days`` has only days with something in them."""

    available: bool
    enabled: bool
    since: date
    until: date
    first_day: date | None
    presets: list[VisualizerUsedPreset]
    days: list[VisualizerUsedDay]


class VisualizerUsageDeleted(Schema):
    deleted: int
