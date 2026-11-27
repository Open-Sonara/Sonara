"""Writes scanned metadata into artists, albums, tracks and audio files."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import exists, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.ids import uuid7
from sonara.models import Album, Artist, AudioFile, Track, TrackArtist
from sonara.services.library.tags import AudioMetadata
from sonara.services.library.text import featured_from_title, fold, search_key, sort_name, version_tags

UNKNOWN_ARTIST = "Unknown Artist"
VARIOUS_ARTISTS = "Various Artists"
_ISRC = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")
_TRACK_PREFIX = re.compile(r"^\s*\d{1,3}\s*[-._ ]\s*")


def _uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        return None


def _isrc(value: str | None) -> str | None:
    if not value:
        return None
    candidate = value.replace("-", "").replace(" ", "").upper()
    return candidate if _ISRC.match(candidate) else None


def _release_date(iso: str | None) -> date | None:
    if not iso or len(iso) != 10:
        return None
    try:
        return date.fromisoformat(iso)
    except ValueError:
        return None


def title_from_filename(name: str) -> str:
    stem = name.rsplit(".", 1)[0]
    return _TRACK_PREFIX.sub("", stem).strip() or stem


@dataclass(slots=True)
class CatalogCache:
    """Per-scan caches so repeated artist/album lookups do not hit the database."""

    artists: dict[tuple[str, uuid.UUID | None], uuid.UUID] = field(default_factory=dict)
    albums: dict[tuple[uuid.UUID, str, uuid.UUID | None], uuid.UUID] = field(default_factory=dict)


def get_or_create_artist(db: Session, name: str, mbid: uuid.UUID | None, cache: CatalogCache) -> uuid.UUID:
    name = name.strip()[:500] or UNKNOWN_ARTIST
    key = fold(name)
    cache_key = (key, mbid)
    if cache_key in cache.artists:
        return cache.artists[cache_key]

    artist_id: uuid.UUID | None = None
    if mbid is not None:
        artist_id = db.scalar(select(Artist.id).where(Artist.musicbrainz_id == mbid))
        if artist_id is None:
            # Upgrade an existing identifier-less artist with the same name.
            artist_id = db.scalar(
                select(Artist.id)
                .where(Artist.name_normalized == key, Artist.musicbrainz_id.is_(None))
                .limit(1)
            )
            if artist_id is not None:
                db.execute(update(Artist).where(Artist.id == artist_id).values(musicbrainz_id=mbid))
    else:
        artist_id = db.scalar(
            select(Artist.id)
            .where(Artist.name_normalized == key)
            .order_by(Artist.musicbrainz_id.is_(None).desc(), Artist.created_at)
            .limit(1)
        )
    if artist_id is None:
        values = {"id": uuid7(), "name": name, "sort_name": sort_name(name)[:500], "name_normalized": key,
                  "musicbrainz_id": mbid}  # fmt: skip
        if mbid is not None:
            stmt = (
                insert(Artist).values(**values).on_conflict_do_nothing(index_elements=[Artist.musicbrainz_id])
            )
        else:
            stmt = (
                insert(Artist)
                .values(**values)
                .on_conflict_do_nothing(
                    index_elements=[Artist.name_normalized], index_where=text("musicbrainz_id IS NULL")
                )
            )
        db.execute(stmt)
        condition = (
            Artist.musicbrainz_id == mbid
            if mbid
            else ((Artist.name_normalized == key) & Artist.musicbrainz_id.is_(None))
        )
        artist_id = db.scalar(select(Artist.id).where(condition))
    assert artist_id is not None
    cache.artists[cache_key] = artist_id
    return artist_id


def get_or_create_album(
    db: Session,
    title: str,
    album_artist_id: uuid.UUID,
    mbid: uuid.UUID | None,
    cache: CatalogCache,
) -> uuid.UUID:
    title = title.strip()[:500]
    key = fold(title)
    cache_key = (album_artist_id, key, mbid)
    if cache_key in cache.albums:
        return cache.albums[cache_key]
    album_id: uuid.UUID | None = None
    base = (Album.album_artist_id == album_artist_id) & (Album.title_normalized == key)
    if mbid is not None:
        album_id = db.scalar(select(Album.id).where(Album.musicbrainz_release_id == mbid))
        if album_id is None:
            album_id = db.scalar(
                select(Album.id).where(base, Album.musicbrainz_release_id.is_(None)).limit(1)
            )
            if album_id is not None:
                db.execute(update(Album).where(Album.id == album_id).values(musicbrainz_release_id=mbid))
    else:
        album_id = db.scalar(
            select(Album.id).where(base).order_by(Album.musicbrainz_release_id.is_(None).desc()).limit(1)
        )
    if album_id is None:
        values = {"id": uuid7(), "title": title, "title_normalized": key, "album_artist_id": album_artist_id,
                  "musicbrainz_release_id": mbid}  # fmt: skip
        if mbid is not None:
            stmt = (
                insert(Album)
                .values(**values)
                .on_conflict_do_nothing(index_elements=[Album.musicbrainz_release_id])
            )
        else:
            stmt = (
                insert(Album)
                .values(**values)
                .on_conflict_do_nothing(
                    index_elements=[Album.album_artist_id, Album.title_normalized],
                    index_where=text("musicbrainz_release_id IS NULL"),
                )
            )
        db.execute(stmt)
        condition = (
            Album.musicbrainz_release_id == mbid if mbid else (base & Album.musicbrainz_release_id.is_(None))
        )
        album_id = db.scalar(select(Album.id).where(condition))
    assert album_id is not None
    cache.albums[cache_key] = album_id
    return album_id


def apply_metadata(
    db: Session,
    audio_file: AudioFile,
    meta: AudioMetadata,
    *,
    filename: str,
    artwork_id: uuid.UUID | None,
    cache: CatalogCache,
) -> Track:
    """Create or update the track (and its artists/album) represented by ``audio_file``."""
    artist_names = meta.artists or [UNKNOWN_ARTIST]
    title = (meta.title or title_from_filename(filename))[:500]
    featured = [n for n in featured_from_title(title) if fold(n) not in {fold(a) for a in artist_names}]
    mb_artist = (
        _uuid(meta.mb_artist_ids[0]) if len(meta.mb_artist_ids) == 1 and len(artist_names) == 1 else None
    )

    primary_ids = []
    for index, name in enumerate(artist_names[:20]):
        primary_ids.append(get_or_create_artist(db, name, mb_artist if index == 0 else None, cache))
    featured_ids = [get_or_create_artist(db, name, None, cache) for name in featured[:20]]

    album_id = None
    album: Album | None = None
    if meta.album:
        if meta.album_artists:
            album_artist_id = get_or_create_artist(db, meta.album_artists[0], None, cache)
        elif meta.compilation:
            album_artist_id = get_or_create_artist(db, VARIOUS_ARTISTS, None, cache)
        else:
            album_artist_id = primary_ids[0]
        album_id = get_or_create_album(db, meta.album, album_artist_id, _uuid(meta.mb_release_id), cache)
        album = db.get(Album, album_id)
        if album is not None:
            if album.release_year is None and meta.year:
                album.release_year = meta.year
                album.release_date = _release_date(meta.date)
            album.original_year = album.original_year or meta.original_year
            album.total_discs = meta.disc_total or album.total_discs
            album.total_tracks = meta.track_total or album.total_tracks
            album.label = album.label or (meta.label[:300] if meta.label else None)
            if meta.compilation:
                album.compilation = True
                album.album_type = "compilation"
            album.musicbrainz_release_group_id = album.musicbrainz_release_group_id or _uuid(
                meta.mb_release_group_id
            )
            if album.artwork_id is None and artwork_id is not None:
                album.artwork_id = artwork_id

    track = db.get(Track, audio_file.track_id) if audio_file.track_id else None
    if track is None:
        track = Track(title=title, title_normalized=fold(title))
        db.add(track)
    track.title = title
    track.title_normalized = fold(title)[:500]
    track.version_tags = version_tags(title)
    track.album_id = album_id
    track.disc_number = meta.disc_number
    track.track_number = meta.track_number
    track.duration_ms = meta.duration_ms
    track.release_year = meta.year
    track.explicit = meta.explicit
    track.isrc = _isrc(meta.isrc)
    track.musicbrainz_recording_id = _uuid(meta.mb_recording_id)
    track.composer = meta.composer[:500] if meta.composer else None
    track.available = True
    track.lyrics_status = "available" if meta.has_lyrics else track.lyrics_status
    db.flush()

    desired = [(aid, "primary", i) for i, aid in enumerate(dict.fromkeys(primary_ids))]
    desired += [
        (aid, "featured", i) for i, aid in enumerate(dict.fromkeys(featured_ids)) if aid not in primary_ids
    ]
    current = {(link.artist_id, link.role): link for link in track.artist_links}
    wanted = {(aid, role) for aid, role, _ in desired}
    for key, link in list(current.items()):
        if key not in wanted:
            track.artist_links.remove(link)
    for aid, role, position in desired:
        existing_link = current.get((aid, role))
        if existing_link is None:
            track.artist_links.append(TrackArtist(artist_id=aid, role=role, position=position))
        else:
            existing_link.position = position

    names = artist_names + featured
    album_title = meta.album or ""
    track.search_text = " ".join(
        filter(None, [search_key(title), search_key(" ".join(names)), search_key(album_title)])
    )
    audio_file.track_id = track.id
    track.primary_audio_file_id = audio_file.id
    db.flush()
    return track


def refresh_availability(db: Session, track_ids: list[uuid.UUID]) -> None:
    """Re-point tracks at a present audio file, or mark them unavailable if none remains."""
    for chunk_start in range(0, len(track_ids), 500):
        chunk = track_ids[chunk_start : chunk_start + 500]
        present = (
            select(AudioFile.id)
            .where(AudioFile.track_id == Track.id, AudioFile.status == "present")
            .order_by(AudioFile.lossless.desc(), AudioFile.bitrate_kbps.desc().nulls_last())
            .limit(1)
            .scalar_subquery()
        )
        db.execute(
            update(Track)
            .where(Track.id.in_(chunk))
            .values(
                available=exists().where(AudioFile.track_id == Track.id, AudioFile.status == "present"),
                primary_audio_file_id=present,
            )
            .execution_options(synchronize_session=False)
        )


def prune_orphans(db: Session) -> None:
    """Remove tracks without audio files, then albums and artists nothing references."""
    db.execute(
        text("DELETE FROM tracks t WHERE NOT EXISTS (SELECT 1 FROM audio_files af WHERE af.track_id = t.id)")
    )
    db.execute(text("DELETE FROM albums a WHERE NOT EXISTS (SELECT 1 FROM tracks t WHERE t.album_id = a.id)"))
    db.execute(
        text(
            "DELETE FROM artists ar WHERE NOT EXISTS (SELECT 1 FROM track_artists ta WHERE ta.artist_id = ar.id)"
            " AND NOT EXISTS (SELECT 1 FROM albums al WHERE al.album_artist_id = ar.id)"
        )
    )
