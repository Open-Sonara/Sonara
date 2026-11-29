"""Entity resolution for Flow: ids in events and fields become plain dicts, as the workflow's owner sees them.

Loaders are registered per kind (``track``, ``user`` …) with the payload keys that name them (``track_id``), so
``trigger.track`` resolves from an event's ``track_id``. Results are cached per execution step
(:class:`Entities`), and nothing is loaded until an expression, a condition or a node asks.

Adding a kind::

    @entity("album", keys=("album_id",))
    def _album(db: Session, entity_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
        album = db.get(Album, entity_id)
        return None if album is None else {"id": str(album.id), "title": album.title}

Return ``None`` when the entity doesn't exist *or the viewer may not see it* (a restricted user's hidden tracks,
someone else's private playlist). ``viewer`` is ``None`` for system workflows (they see everything).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import AudioFile, Genre, LibraryRoot, Track, TrackGenre, User
from sonara.services import restrictions

Loader = Callable[[Session, uuid.UUID, User | None], dict[str, Any] | None]


@dataclass(frozen=True, slots=True)
class EntityKind:
    kind: str
    loader: Loader
    keys: tuple[str, ...]
    label: str


ENTITIES: dict[str, EntityKind] = {}
# payload key -> entity kind (``track_id`` -> ``track``)
KEYS: dict[str, str] = {}


def entity(kind: str, *, keys: tuple[str, ...] = (), label: str | None = None) -> Callable[[Loader], Loader]:
    """Register a loader for ``kind``; ``keys`` are the payload keys holding its id (default ``<kind>_id``)."""

    def decorator(loader: Loader) -> Loader:
        names = keys or (f"{kind}_id",)
        ENTITIES[kind] = EntityKind(kind, loader, names, label or kind.replace("_", " ").capitalize())
        for key in names:
            KEYS[key] = kind
        return loader

    return decorator


def as_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str) and len(value) <= 64:
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    if isinstance(value, dict):
        return as_uuid(value.get("id"))
    return None


class Entities:
    """Per-execution cache of resolved entities, seen by ``viewer``."""

    def __init__(self, db: Session, viewer: User | None) -> None:
        self.db = db
        self.viewer = viewer
        self._cache: dict[tuple[str, uuid.UUID], dict[str, Any] | None] = {}

    def get(self, kind: str, entity_id: Any) -> dict[str, Any] | None:
        spec = ENTITIES.get(kind)
        key = as_uuid(entity_id)
        if spec is None or key is None:
            return None
        cache_key = (kind, key)
        if cache_key not in self._cache:
            self._cache[cache_key] = spec.loader(self.db, key, self.viewer)
        return self._cache[cache_key]


# --- starter loaders (the triggers builder adds album, artist, playlist, download, device …) -----------------


def _visible_track(track: Track, viewer: User | None) -> bool:
    if viewer is None:
        return True
    rules = restrictions.of(viewer)
    if not rules.active:
        return True
    if rules.hide_explicit and track.explicit:
        return False
    if rules.library_root_ids:
        root_id = track.primary_audio_file.library_root_id if track.primary_audio_file else None
        return root_id in rules.library_root_ids
    return True


@entity("track", keys=("track_id",))
def _track(db: Session, track_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    track = db.get(Track, track_id)
    if track is None or not _visible_track(track, viewer):
        return None
    primary = [a.name for a in track.primary_artists]
    artists = [a.name for a in track.display_artists]
    genres = list(
        db.scalars(
            select(Genre.name)
            .join(TrackGenre, TrackGenre.genre_id == Genre.id)
            .where(TrackGenre.track_id == track.id)
            .group_by(Genre.name)
            .order_by(func.max(TrackGenre.confidence).desc(), Genre.name)
        )
    )
    audio = track.primary_audio_file
    library = None
    if audio is not None:
        root = db.get(LibraryRoot, audio.library_root_id)
        if root is not None:
            library = {"id": str(root.id), "name": root.name}
    album = track.album
    return {
        "id": str(track.id),
        "title": track.title,
        "artist": ", ".join(primary or artists),
        "artists": artists,
        "album": album.title if album else None,
        "album_id": str(album.id) if album else None,
        "genres": genres,
        "genre": genres[0] if genres else None,
        "duration": round(track.duration_ms / 1000) if track.duration_ms else None,
        "track_number": track.track_number,
        "disc_number": track.disc_number,
        "year": track.release_year,
        "explicit": track.explicit,
        "version_tags": list(track.version_tags or []),
        "isrc": track.isrc,
        "musicbrainz_recording_id": str(track.musicbrainz_recording_id)
        if track.musicbrainz_recording_id
        else None,
        "added_at": track.added_at.isoformat() if track.added_at else None,
        "codec": audio.codec if audio else None,
        "library": library,
        "available": track.available,
    }


@entity("user", keys=("user_id",))
def _user(db: Session, user_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    user = db.get(User, user_id)
    if user is None or user.kind != "person":
        return None
    out: dict[str, Any] = {"id": str(user.id), "name": user.display_name, "username": user.username}
    if viewer is None or viewer.id == user.id or viewer.has_permission("users.manage"):
        out["roles"] = user.role_codes
        out["active"] = user.is_active
    return out


@entity("library", keys=("root_id", "library_id", "library_root_id"), label="Library folder")
def _library(db: Session, root_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    root = db.get(LibraryRoot, root_id)
    if root is None:
        return None
    if viewer is not None:
        rules = restrictions.of(viewer)
        if rules.library_root_ids and root.id not in rules.library_root_ids:
            return None
    files = db.scalar(select(func.count()).select_from(AudioFile).where(AudioFile.library_root_id == root.id))
    return {"id": str(root.id), "name": root.name, "read_only": root.read_only, "managed": root.managed,
            "files": int(files or 0)}  # fmt: skip
