"""Storage routing (contract §10). STUB: the jobs builder replaces this module with rule evaluation (place,
replicate and migrate rules over the storage field catalogue); the signatures stay exactly these.

Until then routing changes nothing: :func:`choose_location` and :func:`choose_root` return the default,
:func:`after_import` does nothing, and :func:`context_for` builds a basic context from the database.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.orm import Session

from sonara.models import AudioFile, LibraryRoot, StorageLocation, Track


@dataclass
class RouteContext:
    content_type: str
    codec: str | None = None
    container: str | None = None
    bitrate_kbps: int | None = None
    size_bytes: int | None = None
    lossless: bool | None = None
    genres: list[str] = field(default_factory=list)
    artists: list[str] = field(default_factory=list)
    album: str | None = None
    library_root_id: uuid.UUID | None = None
    version_type: str | None = None
    play_count: int | None = None
    last_played_at: datetime | None = None
    favorite: bool | None = None
    tags: list[str] = field(default_factory=list)
    track_id: uuid.UUID | None = None


def choose_location(
    db: Session, ctx: RouteContext, *, default: StorageLocation | None
) -> StorageLocation | None:
    """Where new content of ``ctx.content_type`` goes (a ``place`` rule's location, or ``default``)."""
    return default


def choose_root(db: Session, ctx: RouteContext, *, default: LibraryRoot) -> LibraryRoot:
    """The library root new audio (``audio``, ``lossless``, ``archived``) is placed in."""
    return default


def after_import(db: Session, audio: AudioFile) -> None:
    """Run ``on_import`` replication rules for a file that just entered the library."""


def context_for(db: Session, audio: AudioFile) -> RouteContext:
    """The routing context of an audio file, built from the database."""
    track = db.get(Track, audio.track_id) if audio.track_id else None
    return RouteContext(
        content_type="lossless" if audio.lossless else "audio",
        codec=audio.codec,
        container=audio.container,
        bitrate_kbps=audio.bitrate_kbps,
        size_bytes=audio.size_bytes,
        lossless=audio.lossless,
        artists=[a.name for a in track.display_artists] if track else [],
        album=track.album.title if track and track.album else None,
        library_root_id=audio.library_root_id,
        track_id=audio.track_id,
    )
