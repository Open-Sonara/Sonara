"""Writes scanned metadata into artists, albums, tracks and audio files."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import and_, exists, false, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from sonara.core.ids import uuid7
from sonara.core.sql import in_values
from sonara.models import (
    Album,
    AlbumAlias,
    Artist,
    ArtistAlias,
    AudioFile,
    Track,
    TrackArtist,
    TrackSource,
    VirtualTrack,
)
from sonara.services.library.tags import AudioMetadata
from sonara.services.library.text import featured_from_title, fold, search_key, sort_name, version_tags
from sonara.services.metadata import sources
from sonara.services.metadata.genres import GenreIndex, classify_tracks
from sonara.services.metadata.history import locked_fields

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
    """Per-scan caches so repeated artist/album/settings lookups do not hit the database."""

    artists: dict[tuple[str, uuid.UUID | None], uuid.UUID] = field(default_factory=dict)
    albums: dict[tuple[uuid.UUID, str, uuid.UUID | None], uuid.UUID] = field(default_factory=dict)
    album_locks: dict[uuid.UUID, set[str]] = field(default_factory=dict)
    _precedence: tuple[str, ...] | None = None
    _genres: GenreIndex | None = None
    _infer: bool | None = None

    def precedence(self, db: Session) -> tuple[str, ...]:
        if self._precedence is None:
            from sonara.services.settings import MetadataSettings, get_group

            group = get_group(db, "metadata", MetadataSettings)
            self._precedence = sources.normalize_precedence(group.precedence)
        return self._precedence

    def infer(self, db: Session) -> bool:
        if self._infer is None:
            from sonara.services.settings import BackgroundSettings, get_group

            self._infer = get_group(db, "background", BackgroundSettings).auto_categorize
        return self._infer

    def genres(self, db: Session) -> GenreIndex:
        if self._genres is None:
            self._genres = GenreIndex.load(db)
        return self._genres

    def locks_for_album(self, db: Session, album_id: uuid.UUID) -> set[str]:
        if album_id not in self.album_locks:
            self.album_locks[album_id] = locked_fields(db, "album", album_id)
        return self.album_locks[album_id]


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
        # Renamed or merged artists keep their old spellings as aliases.
        artist_id = db.scalar(select(ArtistAlias.artist_id).where(ArtistAlias.name_normalized == key))
    if artist_id is not None:
        pass
    elif mbid is not None:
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
        if db.execute(stmt.returning(Artist.id)).first() is not None:
            from sonara.services import hooks

            hooks.emit(db, "artist.added", {"artist_id": str(values["id"]), "name": name})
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
            select(AlbumAlias.album_id).where(
                AlbumAlias.album_artist_id == album_artist_id, AlbumAlias.title_normalized == key
            )
        )
    if album_id is not None:
        pass
    elif mbid is not None:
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
        if db.execute(stmt.returning(Album.id)).first() is not None:
            from sonara.services import hooks

            hooks.emit(db, "album.added", {"album_id": str(values["id"]), "title": title,
                                           "artist_id": str(album_artist_id)})  # fmt: skip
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
    """Create or update the track represented by ``audio_file`` from its tags.

    The tags are stored as the track's ``embedded`` source; effective values are then resolved by
    precedence, skipping locked fields (see :mod:`sonara.services.metadata.sources`).
    """
    track = db.get(Track, audio_file.track_id) if audio_file.track_id else None
    if track is not None and not audio_file.metadata_authority:
        # Phase 36: a file Sonara Quality promoted (an upgrade) never re-identifies its track from its own tags;
        # the track keeps its title, artists, album, duration and lyrics (QM2). Technical fields were updated.
        track.available = track.deleted_at is None  # Phase 40: a recording in the recycle bin stays hidden
        return track
    if track is not None:
        lead_id = track.primary_audio_file_id
        if track.preferred_audio_file_id not in (None, lead_id):
            pinned = db.get(AudioFile, track.preferred_audio_file_id)
            if pinned is not None and pinned.status == "present":
                lead_id = pinned.id  # the chosen asset describes the track (Phase 36)
        if lead_id not in (None, audio_file.id):
            lead = db.get(AudioFile, lead_id)
            if lead is not None and lead.status == "present":
                # An additional file of a merged track: the primary file's tags describe the track.
                track.available = track.deleted_at is None
                return track
    if track is None:
        fallback = title_from_filename(filename)[:500]
        track = Track(title=fallback, title_normalized=fold(fallback)[:500])
        db.add(track)
        db.flush()
        from sonara.services import hooks

        hooks.emit(db, "track.discovered", {"track_id": str(track.id), "file": filename[:300]})
    embedded = sources.embedded_values(meta)
    previous = db.get(TrackSource, (track.id, "embedded"))
    if previous is not None and _identity(previous.values or {}) != _identity(embedded):
        from sonara.services.metadata.enrichment import mark_stale

        mark_stale(db, track.id)
    sources.save_source(db, track.id, "embedded", embedded)
    sources.save_source(db, track.id, "filename", {"title": title_from_filename(filename)[:500]})
    track.duration_ms = meta.duration_ms
    track.available = track.deleted_at is None
    audio_file.track_id = track.id
    track.primary_audio_file_id = audio_file.id
    resolve_and_apply(db, track, cache=cache, artwork_id=artwork_id)
    from sonara.services.library import lyrics

    lyrics.record_local(db, track, audio_file, meta)
    return track


def _recording_identity(track: Track) -> tuple[object, ...]:
    """What decides which recording a track is for Sonara Collections: title, ISRC, MusicBrainz recording id and the
    primary artists."""
    return (track.title, track.isrc, track.musicbrainz_recording_id, tuple(role_ids(track, "primary")))


def _identity(values: dict[str, Any]) -> tuple[object, ...]:
    """The tag values that decide which recording a file is."""
    return tuple(
        values.get(k) if not isinstance(values.get(k), list) else tuple(values[k])
        for k in ("title", "artists", "album", "isrc", "mb_recording_id", "mb_release_id")
    )


def resolve_and_apply(
    db: Session, track: Track, *, cache: CatalogCache, artwork_id: uuid.UUID | None = None
) -> sources.Resolved:
    """Re-resolve a track's effective metadata from its sources and apply it (locked fields stay).

    Tracks scanned before sources were recorded have none yet; their current values are kept until the
    next scan re-reads the file.
    """
    loaded = sources.load_sources(db, track.id)
    resolved = sources.resolve(loaded, cache.precedence(db))
    if any(s.source == "embedded" for s in loaded):
        locks = locked_fields(db, "track", track.id)
        before = _recording_identity(track)
        _apply_resolved(db, track, resolved, locks, cache, artwork_id)
        if track.collections_checked_at is not None and _recording_identity(track) != before:
            # Sonara Collections looks at it again: it may now be a recording a collection is missing (or not)
            track.collections_checked_at = None
    classify_tracks(db, [track.id], cache.genres(db))
    from sonara.services.metadata import categories

    categories.classify_tracks(db, [track.id], infer=cache.infer(db))
    return resolved


def set_role_links(track: Track, role: str, artist_ids: list[uuid.UUID]) -> None:
    """Make ``track``'s links of one role exactly ``artist_ids`` (in order)."""
    wanted = list(dict.fromkeys(artist_ids))
    current = {link.artist_id: link for link in track.artist_links if link.role == role}
    for artist_id, link in list(current.items()):
        if artist_id not in wanted:
            track.artist_links.remove(link)
    for position, artist_id in enumerate(wanted):
        existing = current.get(artist_id)
        if existing is None:
            track.artist_links.append(TrackArtist(artist_id=artist_id, role=role, position=position))
        else:
            existing.position = position


def role_ids(track: Track, role: str) -> list[uuid.UUID]:
    links = sorted((link for link in track.artist_links if link.role == role), key=lambda link: link.position)
    return [link.artist_id for link in links]


def album_artist_for(
    db: Session, values: dict[str, Any], primary_ids: list[uuid.UUID], cache: CatalogCache
) -> uuid.UUID:
    album_artists = values.get("album_artists") or []
    if album_artists:
        return get_or_create_artist(db, str(album_artists[0]), None, cache)
    if values.get("compilation"):
        return get_or_create_artist(db, VARIOUS_ARTISTS, None, cache)
    return primary_ids[0] if primary_ids else get_or_create_artist(db, UNKNOWN_ARTIST, None, cache)


def _apply_resolved(
    db: Session,
    track: Track,
    resolved: sources.Resolved,
    locks: set[str],
    cache: CatalogCache,
    artwork_id: uuid.UUID | None,
) -> None:
    values = resolved.values
    if "title" not in locks:
        title = str(values.get("title") or track.title or "Untitled")[:500]
        track.title = title
        track.title_normalized = fold(title)[:500]
        track.version_tags = version_tags(title)

    if "artists" not in locks:
        names = [str(n) for n in (values.get("artists") or [UNKNOWN_ARTIST])][:20]
        mb_ids = [_uuid(m) for m in values.get("mb_artist_ids") or []]
        # Provider credits list one id per artist; tag ids are only trusted for a single artist.
        aligned = len(mb_ids) == len(names) and resolved.sources.get("artists") not in (
            None,
            "embedded",
            "filename",
        )
        if not aligned:
            mb_ids = [mb_ids[0]] if len(mb_ids) == 1 and len(names) == 1 else []
        ids = [
            get_or_create_artist(db, n, mb_ids[i] if i < len(mb_ids) else None, cache)
            for i, n in enumerate(names)
        ]
        set_role_links(track, "primary", ids)
        db.flush()
    primary_ids = role_ids(track, "primary")

    if "featured_artists" not in locks:
        featured_names = [
            str(n) for n in (values.get("featured_artists") or featured_from_title(track.title))
        ]
        primary_names = {
            fold(n) for n in db.scalars(select(Artist.name).where(Artist.id.in_(primary_ids)))
        } if primary_ids else set()  # fmt: skip
        featured_ids = [
            get_or_create_artist(db, n, None, cache)
            for n in featured_names[:20]
            if fold(n) not in primary_names
        ]
        set_role_links(track, "featured", [a for a in featured_ids if a not in primary_ids])

    if "album" not in locks:
        album_id = None
        if values.get("album"):
            album_artist_id = album_artist_for(db, values, primary_ids, cache)
            album_id = get_or_create_album(
                db, str(values["album"]), album_artist_id, _uuid(values.get("mb_release_id")), cache
            )
        track.album_id = album_id
    album = db.get(Album, track.album_id) if track.album_id else None
    if album is not None:
        _update_album(db, album, resolved, cache.locks_for_album(db, album.id), artwork_id)

    simple = {"track_number": "track_number", "disc_number": "disc_number", "year": "release_year",
              "explicit": "explicit"}  # fmt: skip
    for name, attr in simple.items():
        if name not in locks:
            setattr(track, attr, values.get(name))
    if "composer" not in locks:
        composer = values.get("composer")
        track.composer = str(composer)[:500] if composer else None
    if "isrc" not in locks:
        track.isrc = _isrc(values.get("isrc"))
    track.musicbrainz_recording_id = _uuid(values.get("mb_recording_id"))

    provenance = dict(resolved.sources)
    for name in locks:
        provenance[name] = "user"
    track.field_sources = provenance
    db.flush()
    refresh_search_text(db, track)


def _update_album(
    db: Session, album: Album, resolved: sources.Resolved, locks: set[str], artwork_id: uuid.UUID | None
) -> None:
    """Fill album fields from a track's resolved values. Authoritative values replace existing ones;
    other sources only fill gaps. Locked album fields are never touched."""
    values = resolved.values

    def assign(name: str, attr: str, value: object) -> None:
        if name in locks or value is None:
            return
        if getattr(album, attr) is None or resolved.from_authority(name):
            setattr(album, attr, value)

    assign("year", "release_year", values.get("year"))
    if "release_date" not in locks and values.get("year") and album.release_year == values.get("year"):
        album.release_date = album.release_date or _release_date(values.get("date"))
    assign("original_year", "original_year", values.get("original_year"))
    if values.get("track_total"):
        album.total_tracks = values["track_total"]
    if values.get("disc_total"):
        album.total_discs = values["disc_total"]
    label = values.get("label")
    assign("label", "label", str(label)[:300] if label else None)
    if values.get("compilation") and "album_type" not in locks:
        album.compilation = True
        album.album_type = "compilation"
    elif values.get("album_type") and "album_type" not in locks and resolved.from_authority("album_type"):
        album.album_type = str(values["album_type"])
    if album.musicbrainz_release_group_id is None:
        album.musicbrainz_release_group_id = _uuid(values.get("mb_release_group_id"))
    from sonara.services.library.artwork import is_fallback

    if (
        artwork_id is not None
        and "artwork" not in locks
        and (
            album.artwork_id is None or (album.artwork_id != artwork_id and is_fallback(db, album.artwork_id))
        )
    ):
        album.artwork_id = artwork_id  # a cover in the file also replaces a video thumbnail standing in


def refresh_search_text(db: Session, track: Track) -> None:
    names = list(
        db.scalars(
            select(Artist.name)
            .join(TrackArtist, TrackArtist.artist_id == Artist.id)
            .where(TrackArtist.track_id == track.id)
            .order_by(TrackArtist.role.desc(), TrackArtist.position)
        )
    )
    album_title = db.scalar(select(Album.title).where(Album.id == track.album_id)) if track.album_id else ""
    track.search_text = " ".join(
        filter(None, [search_key(track.title), search_key(" ".join(names)), search_key(album_title or "")])
    )


# Phase 36: a retired asset's row (status "retired") no longer holds its library path once its bytes left it (they
# live in a backup copy): the path becomes this placeholder, so the replacement or a new file can take the place.
# Scans never find it and never mark it missing; the original path is kept in audio_backups.original_relative_path.
RETIRED_PATH_PREFIX = ".sonara-retired/"


def retired_relative_path(audio_file_id: uuid.UUID) -> str:
    """The placeholder ``relative_path`` of a retired asset whose bytes left the library (see above)."""
    return f"{RETIRED_PATH_PREFIX}{audio_file_id.hex}"


def refresh_availability(db: Session, track_ids: list[uuid.UUID]) -> None:
    """Re-point tracks at a present audio file, or mark them unavailable if none remains. A track in the recycle bin
    (``deleted_at``, Phase 40) is never available.

    The track's preferred file (``tracks.preferred_audio_file_id``, Phase 36: chosen by someone or promoted by Sonara
    Quality) stays primary while it is present (QM1); otherwise the best present file: by the track's effective
    quality profile when one applies (Sonara Quality's evaluator, the one ranking; QM30), else lossless first, then
    the highest bitrate. Retired, missing and unreadable files are never primary. Pending changes are flushed first (a
    pin or a status set on the ORM objects just before counts). The tracks' quality status is marked for
    re-assessment."""
    from sonara.services.quality import status as quality_status

    db.flush()
    for chunk_start in range(0, len(track_ids), 500):
        chunk = track_ids[chunk_start : chunk_start + 500]
        present = (
            select(AudioFile.id)
            .where(AudioFile.track_id == Track.id, AudioFile.status == "present")
            .order_by(
                func.coalesce(AudioFile.id == Track.preferred_audio_file_id, false()).desc(),
                AudioFile.lossless.desc(),
                AudioFile.bitrate_kbps.desc().nulls_last(),
            )
            .limit(1)
            .scalar_subquery()
        )
        db.execute(
            update(Track)
            .where(in_values(Track.id, chunk))
            .values(
                available=and_(
                    exists().where(AudioFile.track_id == Track.id, AudioFile.status == "present"),
                    Track.deleted_at.is_(None),
                ),
                primary_audio_file_id=present,
            )
            .execution_options(synchronize_session=False)
        )
        for track_id, audio_file_id in quality_status.primaries(db, list(chunk)).items():
            db.execute(update(Track).where(Track.id == track_id, Track.primary_audio_file_id != audio_file_id)
                       .values(primary_audio_file_id=audio_file_id).execution_options(synchronize_session=False))  # fmt: skip
        quality_status.mark_dirty(db, chunk)
        refresh_virtual(db, list(chunk))


def refresh_virtual(db: Session, source_track_ids: list[uuid.UUID]) -> None:
    """Parts of a compilation (virtual tracks) are available exactly when their recording is, and never while they are
    in the recycle bin themselves. An ORM update of the rows that change, so ``updated_at`` moves (Subsonic apps sync
    by it, VG19)."""
    source = aliased(Track)
    for start in range(0, len(source_track_ids), 500):
        chunk = source_track_ids[start : start + 500]
        wanted = and_(
            func.coalesce(
                select(source.available)
                .join(VirtualTrack, VirtualTrack.source_track_id == source.id)
                .where(VirtualTrack.track_id == Track.id)
                .limit(1)
                .scalar_subquery(),
                false(),
            ),
            Track.deleted_at.is_(None),
        )
        db.execute(
            update(Track)
            .where(
                Track.id.in_(
                    select(VirtualTrack.track_id).where(in_values(VirtualTrack.source_track_id, chunk))
                ),
                Track.available.is_distinct_from(wanted),
            )
            .values(available=wanted)
            .execution_options(synchronize_session=False)
        )


def prune_orphans(db: Session) -> None:
    """Remove tracks without audio files, then albums and artists nothing references. A track in the recycle bin
    (Phase 40) is never removed here (only a purge removes it), so the albums and artists it references stay too.
    Plays and playlist slots of a removed track keep it by name (Phase 41, TI13)."""
    from sonara.services.vault import recycle_purge

    orphan = (
        "NOT EXISTS (SELECT 1 FROM audio_files af WHERE af.track_id = t.id)"
        " AND NOT EXISTS (SELECT 1 FROM virtual_tracks v WHERE v.track_id = t.id)"  # parts of a compilation
        " AND t.deleted_at IS NULL"
    )
    candidates = list(db.scalars(text(f"SELECT t.id FROM tracks t WHERE {orphan}")))  # noqa: S608 - fixed SQL
    if not candidates:
        removed: list[Any] = []
    else:
        recycle_purge.fill_snapshots(db, candidates)
        removed = list(
            db.execute(
                text(f"DELETE FROM tracks t WHERE t.id = ANY(:ids) AND {orphan} RETURNING t.id, t.title"),  # noqa: S608
                {"ids": candidates},
            ).all()
        )
    if removed:
        from sonara.services import hooks

        for track_id, title in removed:
            hooks.emit(
                db, "track.removed", {"track_id": str(track_id), "title": title, "reason": "files_gone"}
            )
    db.execute(
        text(
            "DELETE FROM albums a WHERE NOT EXISTS (SELECT 1 FROM tracks t WHERE t.album_id = a.id)"
            " AND NOT EXISTS (SELECT 1 FROM track_releases r WHERE r.album_id = a.id)"
        )
    )  # appearances
    db.execute(
        text(
            "DELETE FROM artists ar WHERE NOT EXISTS (SELECT 1 FROM track_artists ta WHERE ta.artist_id = ar.id)"
            " AND NOT EXISTS (SELECT 1 FROM albums al WHERE al.album_artist_id = ar.id)"
        )
    )


def prune_entities(db: Session, *, album_ids: list[uuid.UUID], artist_ids: list[uuid.UUID]) -> None:
    """Delete specific albums/artists that nothing references any more (after edits and merges)."""
    if album_ids:
        db.execute(
            text(
                "DELETE FROM albums a WHERE a.id = ANY(:ids)"
                " AND NOT EXISTS (SELECT 1 FROM tracks t WHERE t.album_id = a.id)"
                " AND NOT EXISTS (SELECT 1 FROM track_releases r WHERE r.album_id = a.id)"
            ),
            {"ids": list(album_ids)},
        )
    if artist_ids:
        db.execute(
            text(
                "DELETE FROM artists ar WHERE ar.id = ANY(:ids)"
                " AND NOT EXISTS (SELECT 1 FROM track_artists ta WHERE ta.artist_id = ar.id)"
                " AND NOT EXISTS (SELECT 1 FROM albums al WHERE al.album_artist_id = ar.id)"
            ),
            {"ids": list(artist_ids)},
        )


# --- move and rename detection (Phase 38, MD7) ------------------------------------------------------------------
#
# Another app sharing the library (Lidarr, beets, Plex's organizer) or a person renames or moves files. Without this a
# moved file became a new track and the old one went missing with its favorites, history and playlists. The scanner
# pairs, within one scan, a file that disappeared with a new file when they're the same recording for certain: the same
# size, and the same SHA-256 when the old file's is known (otherwise the same duration and the same identifying tags:
# title, artists, album, ISRC, MusicBrainz recording and release). Only unique pairs count: a file that could be two
# of the disappeared ones, or one of them that could be two new files, is left alone (missing + new, as before).

MOVE_DURATION_TOLERANCE_MS = 1000


@dataclass(slots=True)
class MoveFacts:
    """What's known about a file that disappeared, to recognize it at its new path."""

    audio_file_id: uuid.UUID
    relative_path: str
    size_bytes: int
    duration_ms: int | None
    content_hash: bytes | None
    mtime: Any
    identity: tuple[object, ...] | None  # the embedded tags that decide the recording (None: never recorded)


@dataclass(slots=True)
class Arrival:
    """A new file that might be a moved one: its key (relative path), size, tags (None when unreadable) and, for a
    file on this server, how to compute its SHA-256 (only done when a candidate's is known)."""

    key: str
    size: int
    meta: AudioMetadata | None
    checksum: Any = None  # Callable[[], bytes | None] | None
    _digest: bytes | None = field(default=None, init=False, repr=False)
    _digested: bool = field(default=False, init=False, repr=False)

    @property
    def known_digest(self) -> bytes | None:
        """The SHA-256 if it was computed (never computes it)."""
        return self._digest if self._digested else None

    def digest(self) -> bytes | None:
        if not self._digested:
            self._digested = True
            try:
                self._digest = self.checksum() if self.checksum is not None else None
            except OSError:
                self._digest = None
        return self._digest


def move_facts(db: Session, audio_file_ids: list[uuid.UUID]) -> list[MoveFacts]:
    """The facts of disappeared files (with a track, present or missing) in one query per 1,000 ids."""
    out: list[MoveFacts] = []
    ids = list(dict.fromkeys(audio_file_ids))
    for start in range(0, len(ids), 1000):
        rows = db.execute(
            select(AudioFile.id, AudioFile.relative_path, AudioFile.size_bytes, AudioFile.duration_ms,
                   AudioFile.content_hash, AudioFile.mtime, TrackSource.values)
            .outerjoin(TrackSource, (TrackSource.track_id == AudioFile.track_id) & (TrackSource.source == "embedded"))
            .where(AudioFile.id.in_(ids[start : start + 1000]), AudioFile.track_id.isnot(None),
                   AudioFile.status.in_(("present", "missing")))
        )  # fmt: skip
        for file_id, rel, size, duration, digest, mtime, values in rows:
            out.append(MoveFacts(audio_file_id=file_id, relative_path=rel, size_bytes=int(size), duration_ms=duration,
                                 content_hash=bytes(digest) if digest is not None else None, mtime=mtime,
                                 identity=_identity(values) if values else None))  # fmt: skip
    return out


def same_recording(old: MoveFacts, arrival: Arrival) -> bool:
    """Whether ``arrival`` is ``old`` at a new path, for certain (see the section comment)."""
    if old.size_bytes != arrival.size:
        return False
    if old.content_hash is not None and arrival.checksum is not None:
        digest = arrival.digest()
        if digest is not None:
            return digest == old.content_hash
    meta = arrival.meta
    if meta is None or old.identity is None or old.duration_ms is None or meta.duration_ms is None:
        return False
    if abs(old.duration_ms - meta.duration_ms) > MOVE_DURATION_TOLERANCE_MS:
        return False
    new = _identity(sources.embedded_values(meta))
    if not new[0] or not new[1]:  # an untagged file (no title or no artists) is never recognized by its tags
        return False
    return new == old.identity


def pair_moves(gone: list[MoveFacts], arrivals: list[Arrival]) -> dict[str, MoveFacts]:
    """Unique pairs only: ``{arrival key: the disappeared file it is}``."""
    by_size: dict[int, list[MoveFacts]] = {}
    for old in gone:
        by_size.setdefault(old.size_bytes, []).append(old)
    matches: dict[str, list[MoveFacts]] = {}
    claims: dict[uuid.UUID, int] = {}
    for arrival in arrivals:
        found = [old for old in by_size.get(arrival.size, []) if same_recording(old, arrival)]
        if found:
            matches[arrival.key] = found
            for old in found:
                claims[old.audio_file_id] = claims.get(old.audio_file_id, 0) + 1
    return {key: found[0] for key, found in matches.items()
            if len(found) == 1 and claims[found[0].audio_file_id] == 1}  # fmt: skip
