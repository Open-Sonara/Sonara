"""Normalized migration records (decisions §4): what every adapter yields, whatever the source.

Plain dataclasses with plain-text fields. Adapters build them through :func:`text` (``core/text.plain_text``: markup
removed, lengths capped), so nothing a source says is ever interpreted as markup or a path Sonara opens. Source ids
(``source_id``) are the source's own ids as text; they are scoped by the migration source when stored (mappings), so
two installations never collide. Times are timezone-aware UTC ``datetime`` values; durations are milliseconds and
``None`` when the source doesn't say (never estimated).

A record that refers to a recording carries a :class:`TrackRecord` (inline: its identifiers and a snapshot), so the
identity service can resolve it without a second lookup at the source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sonara.core.text import plain_text

TITLE_MAX, NAME_MAX, DESCRIPTION_MAX, ID_MAX, PATH_MAX = 500, 300, 4000, 512, 4096


def text(value: Any, max_len: int = TITLE_MAX) -> str | None:
    """Plain text from anything a source sent (None for empty)."""
    if value is None:
        return None
    cleaned = plain_text(str(value), max_len)
    return cleaned or None


def source_key(value: Any) -> str:
    """A source id as stored in mappings (text, at most 512 characters; raises on empty)."""
    key = str(value).strip() if value is not None else ""
    if not key:
        raise ValueError("a source record needs an id")
    return key[:ID_MAX]


@dataclass(slots=True)
class TrackRecord:
    """A recording as the source knows it. ``path`` is the path the source reports (never opened as is: the path
    mappings translate it into a library root); ``checksum`` is ``<algorithm>:<hex>`` when the source has one;
    ``provider_ids`` maps globally unique providers (spotify, tidal, deezer, musicbrainz) to their ids — server-local
    ids (Plex ratingKey, Jellyfin and Subsonic ids) are ``source_id`` only."""

    source_id: str
    title: str | None = None
    artists: list[str] = field(default_factory=list)
    album: str | None = None
    album_artist: str | None = None
    track_number: int | None = None
    disc_number: int | None = None
    duration_ms: int | None = None
    year: int | None = None
    isrc: str | None = None
    musicbrainz_recording_id: str | None = None
    musicbrainz_release_id: str | None = None
    musicbrainz_artist_ids: list[str] = field(default_factory=list)
    provider_ids: dict[str, str] = field(default_factory=dict)
    path: str | None = None
    size_bytes: int | None = None
    checksum: str | None = None
    genres: list[str] = field(default_factory=list)
    explicit: bool | None = None
    added_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PlaylistItem:
    """One slot of a playlist, in order. Intentional duplicates are separate items."""

    track: TrackRecord
    position: int
    added_at: datetime | None = None


@dataclass(slots=True)
class PlaylistRecord:
    source_id: str
    name: str
    source_user_id: str = ""
    description: str | None = None
    items: list[PlaylistItem] = field(default_factory=list)
    folder_path: list[str] = field(default_factory=list)  # outermost first
    visibility: Literal["private", "public", "shared", "unknown"] = "unknown"
    collaborative: bool = False
    smart: bool = False  # a smart playlist whose rules aren't available: items are its current snapshot
    created_at: datetime | None = None
    updated_at: datetime | None = None
    artwork_url: str | None = None
    owner_name: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SmartPlaylistRecord:
    """A smart playlist. ``rules`` are present only when the source exposes them in a documented format
    (``format``: ``sonara`` or ``nsp``); ``rules_text`` is a readable form kept for review; ``items`` the current
    membership (the snapshot imported when rules can't be translated)."""

    source_id: str
    name: str
    source_user_id: str = ""
    format: str = "unknown"
    rules: dict[str, Any] | None = None
    rules_text: str | None = None
    items: list[PlaylistItem] = field(default_factory=list)
    created_at: datetime | None = None


@dataclass(slots=True)
class FavoriteRecord:
    """A like or star. ``kind`` track, album or artist (Sonara keeps track favorites; the rest are reported)."""

    source_id: str
    kind: Literal["track", "album", "artist"] = "track"
    source_user_id: str = ""
    track: TrackRecord | None = None
    name: str | None = None  # album or artist name for album and artist favorites
    artist: str | None = None
    musicbrainz_id: str | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class RatingRecord:
    """A rating on the source's own scale (``scale_min``..``scale_max``); conversion happens on import (decisions
    §8) and the original is kept in the mapping."""

    source_id: str
    value: float
    scale_max: float
    scale_min: float = 0.0
    kind: Literal["track", "album", "artist"] = "track"
    source_user_id: str = ""
    track: TrackRecord | None = None
    name: str | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class FollowRecord:
    source_id: str
    name: str
    source_user_id: str = ""
    musicbrainz_artist_id: str | None = None
    provider_ids: dict[str, str] = field(default_factory=dict)
    followed_at: datetime | None = None


@dataclass(slots=True)
class ListenRecord:
    """One play. ``started_at`` is when it began (an adapter whose source gives the end subtracts ``played_ms``);
    ``time_precision`` how exact that is; ``played_ms`` None when the source doesn't say (never estimated);
    ``counted`` whether the source counts it as a play (scrobbles: true) or None to apply Sonara's own rule."""

    source_event_id: str
    started_at: datetime
    track: TrackRecord
    source_user_id: str = ""
    time_precision: Literal["second", "minute", "day"] = "second"
    played_ms: int | None = None
    duration_ms: int | None = None
    skipped: bool | None = None
    counted: bool | None = None
    device_label: str | None = None


@dataclass(slots=True)
class AggregateRecord:
    """Counts a source keeps without the plays behind them ("150 plays stay 150 plays"). ``as_of`` is when the
    source reported them."""

    source_key: str
    track: TrackRecord
    as_of: datetime
    source_user_id: str = ""
    play_count: int = 0
    skip_count: int = 0
    first_played_at: datetime | None = None
    last_played_at: datetime | None = None
    last_skipped_at: datetime | None = None
    listened_ms: int | None = None


@dataclass(slots=True)
class MonitorRecord:
    """Something a source monitors (Lidarr artists and albums, a Sonara bundle's monitoring): imported paused."""

    source_id: str
    kind: Literal["artist", "release", "label", "collection"]
    name: str
    source_user_id: str = ""
    musicbrainz_id: str | None = None
    provider_ids: dict[str, str] = field(default_factory=dict)
    monitored: bool = True
    profile_source_id: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class QualityProfileRecord:
    """A quality profile as the source defines it (``raw``: the source's own structure, kept for translation and
    review; never credentials)."""

    source_id: str
    name: str
    raw: dict[str, Any] = field(default_factory=dict)
    upgrade_allowed: bool | None = None


@dataclass(slots=True)
class TagRecord:
    """A custom tag and the recordings it's on."""

    source_id: str
    name: str
    tracks: list[TrackRecord] = field(default_factory=list)


@dataclass(slots=True)
class UserRecord:
    """A source account. Never matched to a Sonara account by name or email automatically."""

    source_user_id: str
    name: str
    display_name: str | None = None
    email: str | None = None
    is_admin: bool = False
    created_at: datetime | None = None


@dataclass(slots=True)
class LibraryRecord:
    """A library (music folder, Plex section, Jellyfin library) and the paths it reports."""

    source_id: str
    name: str
    kind: str | None = None
    paths: list[str] = field(default_factory=list)
    item_count: int | None = None


Record = (
    TrackRecord
    | PlaylistRecord
    | SmartPlaylistRecord
    | FavoriteRecord
    | RatingRecord
    | FollowRecord
    | ListenRecord
    | AggregateRecord
    | MonitorRecord
    | QualityProfileRecord
    | TagRecord
    | UserRecord
    | LibraryRecord
)
# record type names (module adapters send {"type": <name>, ...}; categories.CategoryInfo.record names them)
RECORD_TYPES: dict[str, type[Any]] = {
    "track": TrackRecord,
    "playlist": PlaylistRecord,
    "smart_playlist": SmartPlaylistRecord,
    "favorite": FavoriteRecord,
    "rating": RatingRecord,
    "follow": FollowRecord,
    "listen": ListenRecord,
    "aggregate": AggregateRecord,
    "monitor": MonitorRecord,
    "quality_profile": QualityProfileRecord,
    "tag": TagRecord,
    "user": UserRecord,
    "library": LibraryRecord,
}


def record_key(record: Any) -> str:
    """The id a record is known by inside its source (for mappings, failures and review items)."""
    for name in ("source_event_id", "source_key", "source_id", "source_user_id"):
        value = getattr(record, name, None)
        if value:
            return str(value)[:ID_MAX]
    raise ValueError(f"{type(record).__name__} has no source id")


__all__ = [
    "RECORD_TYPES",
    "AggregateRecord",
    "FavoriteRecord",
    "FollowRecord",
    "LibraryRecord",
    "ListenRecord",
    "MonitorRecord",
    "PlaylistItem",
    "PlaylistRecord",
    "QualityProfileRecord",
    "RatingRecord",
    "Record",
    "SmartPlaylistRecord",
    "TagRecord",
    "TrackRecord",
    "UserRecord",
    "record_key",
    "source_key",
    "text",
]
