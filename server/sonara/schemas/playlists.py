from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.models import (
    ListeningEvent,
    Playlist,
    PlaylistActivity,
    PlaylistEntry,
    PlaylistFolder,
    PlaylistMember,
    User,
)
from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.library import TrackOut, artwork_url
from sonara.services.playlists import Access


class PlaylistOwner(Schema):
    id: uuid.UUID
    username: str
    display_name: str

    @classmethod
    def from_user(cls, user: User) -> PlaylistOwner:
        return cls(id=user.id, username=user.username, display_name=user.display_name)


class PlaylistAccessOut(Schema):
    """What the signed-in user can do with the playlist."""

    role: Literal["owner", "collaborator", "viewer", "public"]
    can_edit: bool
    can_share: bool
    can_add: bool
    can_remove: bool
    can_remove_own: bool
    can_reorder: bool

    @classmethod
    def from_access(cls, a: Access) -> PlaylistAccessOut:
        return cls(role=a.role, can_edit=a.edit, can_share=a.share, can_add=a.add,
                   can_remove=a.remove_any, can_remove_own=a.remove_own, can_reorder=a.reorder)  # fmt: skip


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
    access: PlaylistAccessOut
    member_count: int
    entry_count: int
    duration_ms: int
    version: int
    artwork_url: str | None
    cover_urls: list[str]
    created_at: UTCDateTime
    updated_at: UTCDateTime

    @classmethod
    def from_playlist(
        cls,
        p: Playlist,
        viewer_id: uuid.UUID,
        covers: list[uuid.UUID] | None = None,
        *,
        access: Access,
        member_count: int = 0,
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
            access=PlaylistAccessOut.from_access(access),
            member_count=member_count,
            entry_count=p.entry_count,
            duration_ms=p.duration_ms,
            version=p.version,
            artwork_url=artwork_url(p.artwork_id),
            cover_urls=[u for u in (artwork_url(a) for a in (covers or [])) if u],
            created_at=p.created_at,
            updated_at=p.updated_at,
        )


class ExternalEntryOut(Schema):
    """Phase 27: a slot naming a recording found outside the library (filled in once it is imported)."""

    recording_id: uuid.UUID
    title: str
    artists: list[str]
    album: str | None
    artwork_url: str | None
    preview_url: str | None
    links: list[dict[str, str]]


class PlaylistEntryOut(Schema):
    id: uuid.UUID
    position: str
    added_at: UTCDateTime
    added_by: uuid.UUID | None
    added_by_user: PlaylistOwner | None = None
    track: TrackOut | None
    unavailable_title: str | None = None
    unavailable_artist: str | None = None
    external: ExternalEntryOut | None = None

    @classmethod
    def from_entry(
        cls,
        entry: PlaylistEntry,
        track: TrackOut | None,
        added_by: User | None = None,
        external: dict[str, Any] | None = None,
    ) -> PlaylistEntryOut:
        return cls(
            id=entry.id,
            position=entry.position,
            added_at=entry.added_at,
            added_by=entry.added_by_id,
            added_by_user=PlaylistOwner.from_user(added_by) if added_by else None,
            track=track,
            unavailable_title=entry.title_snapshot if track is None else None,
            unavailable_artist=entry.artist_snapshot if track is None else None,
            external=ExternalEntryOut(**external) if external and track is None else None,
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


class MemberOut(Schema):
    user: PlaylistOwner
    role: Literal["viewer", "collaborator"]
    can_remove: bool
    can_reorder: bool
    added_at: UTCDateTime

    @classmethod
    def from_member(cls, m: PlaylistMember) -> MemberOut:
        return cls(user=PlaylistOwner.from_user(m.user), role=m.role, can_remove=m.can_remove,
                   can_reorder=m.can_reorder, added_at=m.created_at)  # fmt: skip


class MembersOut(Schema):
    owner: PlaylistOwner
    visibility: Literal["private", "shared", "authenticated"]
    members: list[MemberOut]


class MemberIn(Schema):
    role: Literal["viewer", "collaborator"] = "viewer"
    can_remove: bool = False
    can_reorder: bool = False


class ActivityOut(Schema):
    id: uuid.UUID
    action: str
    actor: PlaylistOwner | None
    details: dict[str, Any]
    created_at: UTCDateTime
    updated_at: UTCDateTime

    @classmethod
    def from_activity(cls, a: PlaylistActivity) -> ActivityOut:
        return cls(id=a.id, action=a.action, actor=PlaylistOwner.from_user(a.actor) if a.actor else None,
                   details=a.details, created_at=a.created_at, updated_at=a.updated_at)  # fmt: skip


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
    # collection: Phase 35 (played from a collection); blend: Phase 42 (played from a Blend, ``id`` its id)
    type: Literal["album", "artist", "playlist", "liked", "search", "queue", "collection", "blend"]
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
    # the client played its own cached copy (Phase 34; for Sonara Flow's "client has cached media")
    cached: bool | None = None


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
    # Phase 38: imported history is labelled (the source's name), with what the source couldn't say
    imported: bool = False
    imported_from: str | None = None
    duration_known: bool = True
    time_precision: str = "second"

    @classmethod
    def from_event(
        cls, event: ListeningEvent, track: TrackOut, sources: dict[Any, str] | None = None
    ) -> HistoryItem:
        imported = event.origin is not None
        return cls(
            played_at=event.started_at, played_ms=event.played_ms, completed=event.completed, track=track,
            imported=imported,
            imported_from=(sources or {}).get(event.migration_source_id) if imported else None,
            duration_known=event.duration_source != "unknown", time_precision=event.time_precision or "second",
        )  # fmt: skip
