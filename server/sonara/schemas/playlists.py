from __future__ import annotations

import uuid
from typing import Literal

from pydantic import Field

from sonara.models import ListeningEvent, Playlist, PlaylistEntry, PlaylistFolder
from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.library import TrackOut, artwork_url


class PlaylistOwner(Schema):
    id: uuid.UUID
    username: str
    display_name: str


class PlaylistOut(Schema):
    id: uuid.UUID
    name: str
    description: str
    kind: str
    folder_id: uuid.UUID | None
    visibility: Literal["private", "shared", "authenticated"]
    collaborative: bool
    owner: PlaylistOwner
    is_owner: bool
    entry_count: int
    duration_ms: int
    version: int
    artwork_url: str | None
    cover_urls: list[str]
    created_at: UTCDateTime
    updated_at: UTCDateTime

    @classmethod
    def from_playlist(
        cls, p: Playlist, viewer_id: uuid.UUID, covers: list[uuid.UUID] | None = None
    ) -> PlaylistOut:
        return cls(
            id=p.id,
            name=p.name,
            description=p.description,
            kind=p.kind,
            folder_id=p.folder_id,
            visibility=p.visibility,
            collaborative=p.collaborative,
            owner=PlaylistOwner(id=p.owner.id, username=p.owner.username, display_name=p.owner.display_name),
            is_owner=p.owner_id == viewer_id,
            entry_count=p.entry_count,
            duration_ms=p.duration_ms,
            version=p.version,
            artwork_url=artwork_url(p.artwork_id),
            cover_urls=[u for u in (artwork_url(a) for a in (covers or [])) if u],
            created_at=p.created_at,
            updated_at=p.updated_at,
        )


class PlaylistEntryOut(Schema):
    id: uuid.UUID
    position: str
    added_at: UTCDateTime
    added_by: uuid.UUID | None
    track: TrackOut | None
    unavailable_title: str | None = None
    unavailable_artist: str | None = None

    @classmethod
    def from_entry(cls, entry: PlaylistEntry, track: TrackOut | None) -> PlaylistEntryOut:
        return cls(
            id=entry.id,
            position=entry.position,
            added_at=entry.added_at,
            added_by=entry.added_by_id,
            track=track,
            unavailable_title=entry.title_snapshot if track is None else None,
            unavailable_artist=entry.artist_snapshot if track is None else None,
        )


class PlaylistCreateIn(Schema):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    folder_id: uuid.UUID | None = None
    visibility: Literal["private", "shared", "authenticated"] = "private"
    track_ids: list[uuid.UUID] = Field(default_factory=list, max_length=10_000)


class PlaylistUpdateIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    folder_id: uuid.UUID | None = None
    visibility: Literal["private", "shared", "authenticated"] | None = None
    expected_version: int | None = None


class AddTracksIn(Schema):
    track_ids: list[uuid.UUID] = Field(default_factory=list, max_length=10_000)
    album_id: uuid.UUID | None = None
    artist_id: uuid.UUID | None = None
    playlist_id: uuid.UUID | None = None
    before_entry_id: uuid.UUID | None = None
    after_entry_id: uuid.UUID | None = None
    skip_duplicates: bool = False
    expected_version: int | None = None


class AddTracksOut(Schema):
    added: int
    skipped_duplicates: int
    entry_ids: list[uuid.UUID]
    playlist: PlaylistOut


class RemoveEntriesIn(Schema):
    entry_ids: list[uuid.UUID] = Field(min_length=1, max_length=10_000)
    expected_version: int | None = None


class MoveEntriesIn(Schema):
    entry_ids: list[uuid.UUID] = Field(min_length=1, max_length=10_000)
    before_entry_id: uuid.UUID | None = None
    after_entry_id: uuid.UUID | None = None
    expected_version: int | None = None


class DuplicateIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=200)


class FolderOut(Schema):
    id: uuid.UUID
    name: str
    parent_id: uuid.UUID | None
    depth: int
    position: str

    @classmethod
    def from_folder(cls, f: PlaylistFolder) -> FolderOut:
        return cls(id=f.id, name=f.name, parent_id=f.parent_id, depth=f.depth, position=f.position)


class FolderCreateIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    parent_id: uuid.UUID | None = None


class FolderUpdateIn(Schema):
    name: str = Field(min_length=1, max_length=100)


class LibrarySidebar(Schema):
    folders: list[FolderOut]
    playlists: list[PlaylistOut]
    liked_count: int


class LikedTrackOut(Schema):
    liked_at: UTCDateTime
    track: TrackOut


class QueueContext(Schema):
    type: Literal["album", "artist", "playlist", "liked", "search", "queue"]
    id: uuid.UUID | None = None


class QueueOut(Schema):
    tracks: list[TrackOut]
    current_index: int
    position_ms: int
    shuffle: bool
    repeat_mode: Literal["off", "all", "one"]
    context: QueueContext | None
    version: int
    updated_at: UTCDateTime


class QueueReplaceIn(Schema):
    track_ids: list[uuid.UUID] = Field(max_length=2000)
    current_index: int = Field(default=0, ge=0)
    position_ms: int = Field(default=0, ge=0)
    shuffle: bool = False
    repeat_mode: Literal["off", "all", "one"] = "off"
    context: QueueContext | None = None
    expected_version: int | None = None


class QueueUpdateIn(Schema):
    current_index: int | None = Field(default=None, ge=0)
    position_ms: int | None = Field(default=None, ge=0)
    shuffle: bool | None = None
    repeat_mode: Literal["off", "all", "one"] | None = None
    expected_version: int | None = None


class ListeningEventIn(Schema):
    client_event_id: str = Field(min_length=1, max_length=64)
    track_id: uuid.UUID
    started_at: UTCDateTime
    played_ms: int = Field(ge=0, le=24 * 3600 * 1000)
    final: bool = False
    context: QueueContext | None = None


class ListeningEventOut(Schema):
    recorded: bool
    counted: bool
    completed: bool
    skipped: bool


class HistoryItem(Schema):
    played_at: UTCDateTime
    played_ms: int
    completed: bool
    track: TrackOut

    @classmethod
    def from_event(cls, event: ListeningEvent, track: TrackOut) -> HistoryItem:
        return cls(
            played_at=event.started_at, played_ms=event.played_ms, completed=event.completed, track=track
        )
