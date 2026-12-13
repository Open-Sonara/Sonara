"""Request bodies of Sonara Time Machine's historical playlists, historical library and historical Rewind (Phase 41,
BV). Answers are JSON objects built by the services (see ``docs/API.md``)."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from pydantic import Field

from sonara.schemas.common import Schema


class PlaylistVersionSaveIn(Schema):
    name: str | None = Field(default=None, max_length=200, description="The new playlist's name.")


class PointPlaylistIn(Schema):
    source: Literal["tracks", "album", "artist", "playlist"] = Field(
        description="Chosen tracks of the recovery point, or one of its albums, artists or your playlists."
    )
    ids: list[Annotated[str, Field(max_length=64)]] = Field(
        default_factory=list, max_length=10_000, description="The point's track ids (``tracks``), in order."
    )
    entity_id: str | None = Field(
        default=None, max_length=64, description="The album, artist or playlist id."
    )
    name: str | None = Field(default=None, max_length=200)


class RewindGenerateIn(Schema):
    period: str = Field(min_length=1, max_length=400, description="One Time Machine period spec.")


class RewindSaveIn(Schema):
    period: str = Field(min_length=1, max_length=400, description="One Time Machine period spec.")
    label: str | None = Field(default=None, max_length=120, description="The saved Rewind's name.")
    replace_id: uuid.UUID | None = Field(default=None, description="A saved Rewind of yours to replace.")
    confirm_replace: bool = Field(default=False, description="Required (true) to replace ``replace_id``.")
    job_id: uuid.UUID | None = Field(
        default=None, description="Your finished Rewind job of this period to save."
    )
