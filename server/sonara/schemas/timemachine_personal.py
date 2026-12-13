"""Sonara Time Machine (Phase 41) inputs of the personal area: life chapters, memories, their references, exclusions
and shares. Answers are JSON objects built by the services (see ``docs/API.md``, "Life chapters, memories,
exclusions, images, export, deletion and sharing"). The services validate what depends on the person (targets they
may see, dates, tags, limits) and answer 422 ``validation_error`` with per-field messages."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema

ApproxDate = Annotated[str, Field(min_length=4, max_length=10, description="YYYY, YYYY-MM or YYYY-MM-DD")]
Tag = Annotated[str, Field(min_length=1, max_length=40)]
Text500 = Annotated[str, Field(max_length=500)]

RefKind = Literal["track", "album", "artist", "playlist", "session", "era", "chapter", "range", "recording"]


class TimeMachineRefIn(Schema):
    """One reference of a memory or life chapter. ``track``, ``album``, ``artist``, ``playlist``, ``era``,
    ``chapter``: ``id``. ``session``: ``id`` is the session's first listening event (``gap_min`` defaults to your
    session gap preference). ``recording``: ``key`` (``t:``/``x:``/``s:``; an ``s:`` key the rollups don't know
    needs the ``title`` and ``artist`` as played). ``range``: ``start`` and ``end``."""

    kind: RefKind
    id: uuid.UUID | None = None
    key: str | None = Field(default=None, max_length=600)
    start: ApproxDate | None = None
    end: ApproxDate | None = None
    gap_min: int | None = Field(default=None, ge=5, le=240)
    title: Text500 | None = None
    artist: Text500 | None = None
    album: Text500 | None = None


class TimeMachineChapterIn(Schema):
    """``POST /timemachine/chapters``. ``start`` and ``end`` are approximate (a year, a month or a day); no
    ``end`` means the chapter is ongoing."""

    title: str = Field(min_length=1, max_length=200)
    start: ApproxDate
    end: ApproxDate | None = None
    description: str | None = Field(default=None, max_length=5000)
    notes: str | None = Field(default=None, max_length=20000)
    tags: list[Tag] = Field(default_factory=list, max_length=20)
    image_id: uuid.UUID | None = None
    refs: list[TimeMachineRefIn] = Field(default_factory=list, max_length=50)


class TimeMachineChapterPatch(Schema):
    """``PATCH /timemachine/chapters/{id}``: the fields given change (``end: null`` makes it ongoing, ``image_id:
    null`` removes the image, ``refs`` replaces every reference)."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    start: ApproxDate | None = None
    end: ApproxDate | None = None
    description: str | None = Field(default=None, max_length=5000)
    notes: str | None = Field(default=None, max_length=20000)
    tags: list[Tag] | None = Field(default=None, max_length=20)
    image_id: uuid.UUID | None = None
    refs: list[TimeMachineRefIn] | None = Field(default=None, max_length=50)


class TimeMachineMemoryIn(Schema):
    """``POST /timemachine/memories``: at least a title, a note, an image or a reference. A date is ``date`` (a
    year, a month or a day) or ``date_from``/``date_to`` (a range); ``remind_on`` is today or later."""

    title: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=20000)
    image_id: uuid.UUID | None = None
    date: ApproxDate | None = None
    date_from: ApproxDate | None = None
    date_to: ApproxDate | None = None
    tags: list[Tag] = Field(default_factory=list, max_length=20)
    remind_on: dt.date | None = None
    refs: list[TimeMachineRefIn] = Field(default_factory=list, max_length=50)


class TimeMachineMemoryPatch(Schema):
    """``PATCH /timemachine/memories/{id}``: the fields given change (``date: null`` removes the date unless
    ``date_from`` is given, ``image_id: null`` the image, ``remind_on: null`` the reminder; ``refs`` replaces every
    reference)."""

    title: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=20000)
    image_id: uuid.UUID | None = None
    date: ApproxDate | None = None
    date_from: ApproxDate | None = None
    date_to: ApproxDate | None = None
    tags: list[Tag] | None = Field(default=None, max_length=20)
    remind_on: dt.date | None = None
    refs: list[TimeMachineRefIn] | None = Field(default=None, max_length=50)


class TimeMachineExclusionIn(Schema):
    """``POST /timemachine/exclusions``: a ``track``, ``artist`` or ``album`` (``id``), a ``recording`` (``key``;
    an ``s:`` key the rollups don't know needs ``title`` and ``artist``) or a ``range`` (``start``, ``end``)."""

    kind: Literal["track", "artist", "album", "recording", "range"]
    id: uuid.UUID | None = None
    key: str | None = Field(default=None, max_length=600)
    start: ApproxDate | None = None
    end: ApproxDate | None = None
    reason: Literal["hidden", "excluded", "missing_ignored"] = "excluded"
    title: Text500 | None = None
    artist: Text500 | None = None


ShareSubjectKind = Literal[
    "mix_snapshot", "era", "memory", "artist_journey", "comparison", "rewind", "on_this_day"
]


class TimeMachineSharePreviewIn(Schema):
    """``POST /timemachine/shares/preview``. ``redactions``: switches to turn off (every switch is on unless given
    as ``false``)."""

    subject_kind: ShareSubjectKind
    subject_id: uuid.UUID | None = None
    redactions: dict[str, bool] = Field(default_factory=dict)
    title: str | None = Field(default=None, max_length=200)


class TimeMachineRecipientIn(Schema):
    """A person (``user_id``) or a role of this server (``role``)."""

    user_id: uuid.UUID | None = None
    role: str | None = Field(default=None, min_length=1, max_length=64)


class TimeMachineShareIn(TimeMachineSharePreviewIn):
    """``POST /timemachine/shares``: what the preview shows, stored once per recipient."""

    recipients: list[TimeMachineRecipientIn] = Field(min_length=1, max_length=20)


def dump(model: Schema, *, patch: bool = False) -> dict[str, Any]:
    """An input as the services take it (``patch``: only the fields given)."""
    return model.model_dump(mode="json", exclude_unset=patch)


__all__ = [
    "TimeMachineChapterIn",
    "TimeMachineChapterPatch",
    "TimeMachineExclusionIn",
    "TimeMachineMemoryIn",
    "TimeMachineMemoryPatch",
    "TimeMachineRecipientIn",
    "TimeMachineRefIn",
    "TimeMachineShareIn",
    "TimeMachineSharePreviewIn",
    "dump",
]
