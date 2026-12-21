"""Colors of covers for a picture (Phase 44, spec §59.8): what was worked out when a cover was stored
(``artwork.dominant_colors``), for songs (a queue at once), an album, an artist, a playlist, a Blend or a collection.

Nothing is computed from a picture here, and nothing made up: a song without a cover has no colors (``basis`` ``none``) and
whoever asked takes the theme's or the preset's. Something without a cover of its own gets those of the covers it shows
instead (a playlist's mosaic; ``basis`` ``covers``). Everybody gets only what their restrictions let them see: the caller's
request session filters songs and albums.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.models import Album, Artwork, AudioFile, CollectionRequirement, Track, User

Kind = Literal["track", "album", "artist", "playlist", "collection", "blend"]
Basis = Literal["artwork", "covers", "none"]

MAX_TRACKS = 50
COLORS = 6
_HEX = re.compile(r"#[0-9a-f]{6}")


@dataclass(frozen=True, slots=True)
class Colors:
    kind: Kind
    id: uuid.UUID
    basis: Basis = "none"
    primary: str | None = None
    vivid: str | None = None
    palette: list[str] = field(default_factory=list)


def _hex(value: Any) -> str | None:
    text = value.lower() if isinstance(value, str) else ""
    return text if _HEX.fullmatch(text) else None


def _read(stored: dict[str, Any] | None) -> tuple[str, str, list[str]] | None:
    """(primary, vivid, palette) as stored; None when a cover has no colors."""
    data = stored or {}
    colors = [c for c in map(_hex, data.get("palette") or []) if c is not None]
    primary = _hex(data.get("primary")) or (colors[0] if colors else None)
    if primary is None:
        return None
    vivid = _hex(data.get("vivid")) or primary
    return primary, vivid, list(dict.fromkeys(colors or [primary, vivid]))[:COLORS]


def _together(covers: Sequence[tuple[str, str, list[str]]]) -> tuple[str, str, list[str]]:
    """The colors of several covers as one palette: the strong color of each first, then the others in turn."""
    if len(covers) == 1:
        return covers[0]
    rows = [[vivid, primary, *palette] for primary, vivid, palette in covers]
    turns = [row[i] for i in range(max(map(len, rows))) for row in rows if i < len(row)]
    return covers[0][0], covers[0][1], list(dict.fromkeys(turns))[:COLORS]


def _stored(db: Session, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, tuple[str, str, list[str]]]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = db.execute(select(Artwork.id, Artwork.dominant_colors).where(Artwork.id.in_(wanted))).all()
    return {i: found for i, stored in rows if (found := _read(stored)) is not None}


def _of(
    db: Session, kind: Kind, item: uuid.UUID, own: uuid.UUID | None, covers: Sequence[uuid.UUID] = ()
) -> Colors:
    """The colors of its own picture, else of ``covers``, else none."""
    known = _stored(db, [own, *covers])
    if own is not None and own in known:
        return Colors(kind, item, "artwork", *known[own])
    several = [known[c] for c in covers if c in known]
    return Colors(kind, item, "covers", *_together(several)) if several else Colors(kind, item)


def of_tracks(db: Session, ids: Sequence[uuid.UUID]) -> list[Colors]:
    """In the order asked, each once. Songs this person can't see, or that are gone, are left out."""
    wanted = list(dict.fromkeys(ids))[:MAX_TRACKS]
    rows = db.execute(
        select(Track.id, AudioFile.artwork_id, Album.artwork_id)
        .select_from(Track)
        .outerjoin(AudioFile, AudioFile.id == Track.primary_audio_file_id)
        .outerjoin(Album, Album.id == Track.album_id)
        .where(Track.id.in_(wanted), Track.deleted_at.is_(None))
    )
    shown = {track: file_art or album_art for track, file_art, album_art in rows}  # as ``TrackOut`` shows it
    known = _stored(db, shown.values())
    return [Colors("track", i, "artwork", *known[art]) if (art := shown[i]) is not None and art in known else Colors("track", i)
            for i in wanted if i in shown]  # fmt: skip


def of_album(db: Session, album_id: uuid.UUID) -> Colors:
    from sonara.services.library import browse

    summary, _ = browse.get_album(db, album_id)
    return _of(db, "album", album_id, summary.album.artwork_id)


def of_artist(db: Session, artist_id: uuid.UUID) -> Colors:
    """Their own picture, else the album cover their page shows."""
    from sonara.services.library import browse

    found = browse.get_artist(db, artist_id)
    own = found.artist.artwork_id
    return _of(db, "artist", artist_id, own, [found.artwork_id] if found.artwork_id is not None else [])


def of_playlist(db: Session, user: User, playlist_id: uuid.UUID) -> Colors:
    from sonara.services import playlists

    playlist = playlists.get_visible(db, playlist_id, user)
    covers = playlists.cover_artwork_ids(db, [playlist_id]).get(playlist_id, [])
    return _of(db, "playlist", playlist_id, playlist.artwork_id, covers)


def of_blend(db: Session, user: User, blend_id: uuid.UUID) -> Colors:
    from sonara.services.blend import access, service

    blend, _ = access.get_blend(db, user, blend_id)
    return _of(
        db, "blend", blend_id, blend.artwork_id, service.cover_artwork_ids(db, [blend]).get(blend_id, [])
    )


def of_collection(db: Session, user: User, collection_id: uuid.UUID) -> Colors:
    """The covers of what it has. Its own picture is an address elsewhere, which nothing here fetches."""
    from sonara.services.collections import access
    from sonara.services.collections.flow import OWNED

    access.get_collection(db, user, collection_id)
    first = func.min(CollectionRequirement.sort_key).label("first")
    rows = db.execute(
        select(Album.artwork_id, first)
        .select_from(CollectionRequirement)
        .join(Track, Track.id == CollectionRequirement.satisfied_track_id)
        .join(Album, Album.id == Track.album_id)
        .where(CollectionRequirement.collection_id == collection_id, CollectionRequirement.state == "eligible",
               CollectionRequirement.satisfaction.in_(OWNED), Track.deleted_at.is_(None), Album.artwork_id.is_not(None))
        .group_by(Album.artwork_id)
        .order_by(first, Album.artwork_id)
        .limit(4)
    )  # fmt: skip
    return _of(db, "collection", collection_id, None, [art for art, _ in rows if art is not None])


def colors(db: Session, user: User, kind: Kind, ids: Sequence[uuid.UUID]) -> list[Colors]:
    """What ``GET /visualizer/palette`` answers. NotFound for a single thing this person can't see."""
    if kind == "track":
        found = of_tracks(db, ids)
        if not found and len(set(ids)) == 1:
            raise NotFound("Track not found.")
        return found
    item = ids[0]
    if kind == "album":
        return [of_album(db, item)]
    if kind == "artist":
        return [of_artist(db, item)]
    if kind == "playlist":
        return [of_playlist(db, user, item)]
    if kind == "blend":
        return [of_blend(db, user, item)]
    return [of_collection(db, user, item)]
