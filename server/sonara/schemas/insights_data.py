"""Deleting listening history and what Insights keeps, how long it is kept, and what is known about a person's data (Phase
43, ``docs/API.md``, "Insights: your data")."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import ConfigDict, Field

from sonara.schemas.common import Schema

Name = Annotated[str, Field(min_length=1, max_length=200)]


class HistorySelectionIn(Schema):
    """The plays a person chose. Kinds narrow each other, values of one kind add up; everything that names music is one
    kind. An unknown parameter is refused: a misspelled one would choose more than was meant."""

    model_config = ConfigDict(extra="forbid")

    since: datetime | None = None
    until: datetime | None = None
    first_day: date | None = None
    last_day: date | None = None
    tracks: list[uuid.UUID] = Field(default_factory=list)
    artists: list[uuid.UUID] = Field(default_factory=list)
    albums: list[uuid.UUID] = Field(default_factory=list)
    recordings: list[Name] = Field(default_factory=list)
    devices: list[Name] = Field(default_factory=list)
    clients: list[Name] = Field(default_factory=list)
    sources: list[Name] = Field(default_factory=list)
    sessions: list[uuid.UUID] = Field(default_factory=list)


class HistoryDeleteIn(HistorySelectionIn):
    """``confirm``: the ``events`` the preview showed. Needed for everything but the whole history and the history since
    a moment."""

    confirm: int | None = Field(default=None, ge=0)


class GoneCount(Schema):
    code: str
    count: int
    text: str


class StaysNote(Schema):
    code: str
    count: int | None
    text: str


class HistoryDeletionOut(Schema):
    """What deleting takes (or would take: ``preview``). ``events``: every started play, the number to ``confirm``;
    ``plays``: those that count. ``summarized``: plays of these that are no longer kept one by one. ``recordings`` null:
    not known, because of those. ``also``: what was made from these plays and goes, or is made again; ``stays``: what
    doesn't, and why; ``backups``: what recovery points still hold."""

    preview: bool
    events: int
    plays: int
    listened_ms: int
    recordings: int | None
    first_day: date | None
    last_day: date | None
    summarized: int
    imported_totals: int
    also: list[GoneCount]
    stays: list[StaysNote]
    backups: str
    downloaded_files: str


__all__ = ["GoneCount", "HistoryDeleteIn", "HistoryDeletionOut", "HistorySelectionIn", "StaysNote"]
