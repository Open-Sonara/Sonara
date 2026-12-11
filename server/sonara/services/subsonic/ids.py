"""Subsonic identifiers.

- Songs, albums, artists and playlists use their Sonara UUIDs (as strings).
- ``musicFolder.id`` is ``library_roots.folder_number`` (an integer; see ``visibility.folder_root``).
- Cover art ids: ``al-<album uuid>``, ``ar-<artist uuid>``, ``tr-<track uuid>`` (only when the track's file has
  artwork of its own, different from its album's), ``pl-<playlist uuid>``. ``getCoverArt`` also accepts a bare UUID
  (tried as a track, album, artist, then playlist).

An id that isn't a UUID answers code 70, like an unknown one.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Literal

from sonara.models import Album, Track
from sonara.services.subsonic.errors import not_found

CoverKind = Literal["album", "artist", "track", "playlist"]
COVER_PREFIXES: dict[str, CoverKind] = {"al": "album", "ar": "artist", "tr": "track", "pl": "playlist"}


def parse(value: str | None, what: str = "Item") -> uuid.UUID:
    """A Sonara id from a Subsonic id; not a UUID (or missing) → code 70 ``<what> not found.``"""
    if not value:
        raise not_found(what)
    try:
        return uuid.UUID(value.strip())
    except ValueError as exc:
        raise not_found(what) from exc


def parse_many(values: Iterable[str], what: str = "Item") -> list[uuid.UUID]:
    return [parse(v, what) for v in values]


def album_art(album_id: uuid.UUID) -> str:
    return f"al-{album_id}"


def artist_art(artist_id: uuid.UUID) -> str:
    return f"ar-{artist_id}"


def playlist_art(playlist_id: uuid.UUID) -> str:
    return f"pl-{playlist_id}"


def track_art(track: Track) -> str | None:
    """``tr-`` when the track's file has artwork of its own (not its album's), else the album's ``al-``, else None
    (no cover art: the field is left out)."""
    audio = track.primary_audio_file
    album: Album | None = track.album
    album_artwork = album.artwork_id if album is not None else None
    if audio is not None and audio.artwork_id is not None and audio.artwork_id != album_artwork:
        return f"tr-{track.id}"
    if album is not None and album_artwork is not None:
        return album_art(album.id)
    return None


def parse_cover_art(value: str | None) -> tuple[CoverKind | None, uuid.UUID]:
    """``(kind, id)`` from a cover art id; a bare UUID gives ``(None, id)``. Malformed → code 70."""
    raw = (value or "").strip()
    prefix, sep, rest = raw.partition("-")
    if sep and prefix in COVER_PREFIXES:
        return COVER_PREFIXES[prefix], parse(rest, "Cover art")
    return None, parse(raw, "Cover art")
