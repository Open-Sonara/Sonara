"""Request and response shapes of the storage cache API (``/api/v1/storage/cache``; contract §13, docs/API.md
"Storage" → "Cache")."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from sonara.schemas.common import UTCDateTime

PolicyKind = Literal["frequent", "favorites", "playlist", "artist", "album", "recent"]
EntryState = Literal["downloading", "ready", "failed"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SummaryOut(BaseModel):
    enabled: bool
    used_bytes: int
    max_bytes: int
    free_bytes: int | None
    entries: int
    pinned: int
    downloading: int
    hit_ratio_7d: float | None


class EntryTrack(BaseModel):
    id: uuid.UUID
    title: str
    artists: list[str]
    album: str | None


class EntryOut(BaseModel):
    id: uuid.UUID
    asset_type: str
    asset_id: uuid.UUID
    track: EntryTrack | None
    size_bytes: int | None
    state: EntryState
    pinned: bool
    reason: str | None
    hits: int
    last_access_at: UTCDateTime | None
    created_at: UTCDateTime
    expires_at: UTCDateTime | None


class PinIn(_In):
    """What to pin or unpin: tracks, or everything on an album, by an artist or in a playlist (their primary files)."""

    track_ids: list[uuid.UUID] = Field(default_factory=list, max_length=5000)
    album_id: uuid.UUID | None = None
    artist_id: uuid.UUID | None = None
    playlist_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _something(self) -> PinIn:
        if (
            not self.track_ids
            and self.album_id is None
            and self.artist_id is None
            and self.playlist_id is None
        ):
            raise ValueError("name tracks, an album, an artist or a playlist")
        return self


class PinOut(BaseModel):
    pinned: int
    queued: int


class UnpinOut(BaseModel):
    unpinned: int


class EvictIn(_In):
    entry_ids: list[uuid.UUID] | None = Field(default=None, max_length=5000)
    unpinned: bool = False


class EvictOut(BaseModel):
    evicted: int
    freed_bytes: int


class PrefetchOut(BaseModel):
    queued: int


class PolicyParams(_In):
    """``min_plays`` (frequent), ``days`` (frequent, recent), ``limit`` (all kinds) and ``user_id`` (frequent,
    recent, favorites: one person's listening or likes instead of everyone's)."""

    min_plays: int | None = Field(default=None, ge=1, le=100_000)
    days: int | None = Field(default=None, ge=1, le=3650)
    limit: int | None = Field(default=None, ge=1, le=5000)
    user_id: uuid.UUID | None = None


class PolicyIn(_In):
    kind: PolicyKind
    enabled: bool = True
    target_id: uuid.UUID | None = None
    params: PolicyParams = Field(default_factory=PolicyParams)
    location_id: uuid.UUID | None = None
    priority: int = Field(default=100, ge=0, le=10_000)


class PolicyPatch(_In):
    kind: PolicyKind | None = None
    enabled: bool | None = None
    target_id: uuid.UUID | None = None
    params: PolicyParams | None = None
    location_id: uuid.UUID | None = None
    priority: int | None = Field(default=None, ge=0, le=10_000)


class PolicyTarget(BaseModel):
    id: uuid.UUID
    name: str
    type: Literal["playlist", "artist", "album"]


class PolicyLocation(BaseModel):
    id: uuid.UUID
    name: str


class PolicyOut(BaseModel):
    id: uuid.UUID
    kind: PolicyKind
    enabled: bool
    target: PolicyTarget | None
    params: dict[str, Any]
    location: PolicyLocation | None
    priority: int
    created_at: UTCDateTime
