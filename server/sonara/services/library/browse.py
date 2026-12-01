"""Read-side queries for browsing the library: artists, albums, tracks, search and stats."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import Numeric, Select, String, and_, cast, func, or_, select, text
from sqlalchemy.orm import Session, aliased, selectinload

from sonara.core.errors import BadRequest, NotFound
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import Album, Artist, AudioFile, Track, TrackArtist, TrackRelease
from sonara.services.library.text import fold, search_key

TrackSort = Literal["title", "added", "album"]
AlbumSort = Literal["title", "added", "year", "artist"]


def _uuid(value: object) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def _track_query() -> Select[Track]:
    return select(Track).where(Track.available.is_(True)).options(selectinload(Track.artist_links))


# --- tracks -------------------------------------------------------------------------------------------------


def list_tracks(
    db: Session,
    *,
    sort: TrackSort,
    limit: int,
    cursor: str | None,
    album_id: uuid.UUID | None = None,
    artist_id: uuid.UUID | None = None,
    genre_id: uuid.UUID | None = None,
    uncategorized: bool = False,
    era: str | None = None,
    mood_id: uuid.UUID | None = None,
    language: str | None = None,
    tag_id: uuid.UUID | None = None,
) -> tuple[list[Track], str | None]:
    from sonara.services.metadata import categories, eras, genres

    stmt = _track_query()
    if mood_id is not None:
        stmt = stmt.where(categories.mood_filter(db, mood_id))
    if language is not None:
        stmt = stmt.where(categories.language_filter(language))
    if tag_id is not None:
        from sonara.models import TrackTag

        stmt = stmt.where(select(TrackTag.track_id).where(TrackTag.track_id == Track.id,
                                                          TrackTag.tag_id == tag_id).exists())  # fmt: skip
    if genre_id is not None:
        stmt = stmt.where(genres.effective_genre_filter(db, genre_id))
    if uncategorized:
        stmt = stmt.where(genres.uncategorized_filter())
    if era is not None:
        album = aliased(Album)
        stmt = stmt.outerjoin(album, album.id == Track.album_id).where(
            eras.era_condition(era, eras.era_year(album))
        )
    if album_id is not None:
        stmt = stmt.where(Track.album_id == album_id)
    if artist_id is not None:
        stmt = stmt.where(
            Track.id.in_(select(TrackArtist.track_id).where(TrackArtist.artist_id == artist_id))
        )

    if sort == "added":
        stmt = stmt.order_by(Track.added_at.desc(), Track.id.desc())
        if cursor:
            added, last_id = decode_cursor(cursor, 2)
            stamp = datetime.fromisoformat(str(added))
            stmt = stmt.where(
                or_(Track.added_at < stamp, and_(Track.added_at == stamp, Track.id < _uuid(last_id)))
            )
    elif sort == "album":
        disc = func.coalesce(Track.disc_number, 1)
        number = func.coalesce(Track.track_number, 0)
        stmt = stmt.order_by(Track.album_id, disc, number, Track.title_normalized, Track.id)
        if cursor:
            raise BadRequest("Album order is not paginated; request the whole album.")
    else:
        stmt = stmt.order_by(Track.title_normalized, Track.id)
        if cursor:
            title, last_id = decode_cursor(cursor, 2)
            stmt = stmt.where(
                or_(
                    Track.title_normalized > str(title),
                    and_(Track.title_normalized == str(title), Track.id > _uuid(last_id)),
                )
            )
    rows = list(db.scalars(stmt.limit(limit + 1)).unique())
    next_cursor = None
    if len(rows) > limit and sort != "album":
        last = rows[limit - 1]
        key = last.added_at.isoformat() if sort == "added" else last.title_normalized
        next_cursor = encode_cursor([key, str(last.id)])
    return rows[:limit], next_cursor


def get_track(db: Session, track_id: uuid.UUID) -> Track:
    track = db.scalar(select(Track).where(Track.id == track_id).options(selectinload(Track.artist_links)))
    if track is None:
        raise NotFound("Track not found.")
    return track


# --- albums -------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class AlbumSummary:
    album: Album
    track_count: int
    duration_ms: int
    added_at: datetime


def _album_stats() -> tuple[Any, Any, Any, Any]:
    """Per-album figures as correlated subqueries, so only the albums actually returned get counted (an
    aggregate over every track would cost the same on every page of a large library)."""
    available = and_(Track.album_id == Album.id, Track.available.is_(True))
    # Phase 33: recordings that appear on the album (kept by a duplicate merge from another album) count too.
    appearing = and_(TrackRelease.album_id == Album.id, TrackRelease.track_id == Track.id, Track.available.is_(True),
                     or_(Track.album_id.is_(None), Track.album_id != Album.id))  # fmt: skip
    own_count = select(func.count(Track.id)).where(available).correlate(Album).scalar_subquery()
    also_count = select(func.count(Track.id)).where(appearing).correlate(Album).scalar_subquery()
    track_count = own_count + also_count
    duration = (
        select(func.coalesce(func.sum(Track.duration_ms), 0))
        .where(available)
        .correlate(Album)
        .scalar_subquery()
        + select(func.coalesce(func.sum(Track.duration_ms), 0))
        .where(appearing)
        .correlate(Album)
        .scalar_subquery()
    )
    added = func.coalesce(
        select(func.max(Track.added_at)).where(available).correlate(Album).scalar_subquery(),
        select(func.max(Track.added_at)).where(appearing).correlate(Album).scalar_subquery(),
    )
    has_tracks = or_(
        select(Track.id).where(available).correlate(Album).exists(),
        select(Track.id).where(appearing).correlate(Album).exists(),
    )
    return track_count, duration, added, has_tracks


def list_albums(
    db: Session,
    *,
    sort: AlbumSort,
    limit: int,
    cursor: str | None,
    artist_id: uuid.UUID | None = None,
    genre_id: uuid.UUID | None = None,
    era: str | None = None,
    ids: list[uuid.UUID] | None = None,
) -> tuple[list[AlbumSummary], str | None]:
    from sonara.services.metadata import eras, genres

    track_count, duration, added_at, has_tracks = _album_stats()
    stmt = select(Album, track_count, duration, added_at).where(has_tracks)
    if ids is not None:
        stmt = stmt.where(Album.id.in_(ids))
    if genre_id is not None:
        stmt = stmt.where(
            Album.id.in_(
                select(Track.album_id).where(
                    Track.available.is_(True), genres.effective_genre_filter(db, genre_id)
                )
            )
        )
    if era is not None:
        stmt = stmt.where(eras.era_condition(era, func.coalesce(Album.original_year, Album.release_year)))
    if artist_id is not None:
        stmt = stmt.where(
            or_(
                Album.album_artist_id == artist_id,
                Album.id.in_(
                    select(Track.album_id)
                    .join(TrackArtist, TrackArtist.track_id == Track.id)
                    .where(TrackArtist.artist_id == artist_id)
                ),
            )
        )
    year = func.coalesce(Album.release_year, 0)
    if sort == "added":
        stmt = stmt.order_by(added_at.desc(), Album.id.desc())
        if cursor:
            added, last_id = decode_cursor(cursor, 2)
            stamp = datetime.fromisoformat(str(added))
            stmt = stmt.where(or_(added_at < stamp, and_(added_at == stamp, Album.id < _uuid(last_id))))
    elif sort == "year":
        stmt = stmt.order_by(year.desc(), Album.title_normalized, Album.id)
        if cursor:
            last_year, title, last_id = decode_cursor(cursor, 3)
            stmt = stmt.where(
                or_(
                    year < int(last_year),
                    and_(year == int(last_year), Album.title_normalized > str(title)),
                    and_(
                        year == int(last_year),
                        Album.title_normalized == str(title),
                        Album.id > _uuid(last_id),
                    ),
                )
            )
    elif sort == "artist":
        stmt = stmt.join(Artist, Artist.id == Album.album_artist_id).order_by(
            Artist.sort_name, year, Album.title_normalized, Album.id
        )
        if cursor:
            raise BadRequest("Artist order is not paginated by cursor; filter by artist instead.")
    else:
        stmt = stmt.order_by(Album.title_normalized, Album.id)
        if cursor:
            title, last_id = decode_cursor(cursor, 2)
            stmt = stmt.where(
                or_(
                    Album.title_normalized > str(title),
                    and_(Album.title_normalized == str(title), Album.id > _uuid(last_id)),
                )
            )
    rows = db.execute(stmt.limit(limit + 1)).all()
    items = [AlbumSummary(row[0], int(row[1]), int(row[2]), row[3]) for row in rows[:limit]]
    next_cursor = None
    if len(rows) > limit and sort != "artist":
        last = items[-1]
        if sort == "added":
            next_cursor = encode_cursor([last.added_at.isoformat(), str(last.album.id)])
        elif sort == "year":
            next_cursor = encode_cursor(
                [last.album.release_year or 0, last.album.title_normalized, str(last.album.id)]
            )
        else:
            next_cursor = encode_cursor([last.album.title_normalized, str(last.album.id)])
    return items, next_cursor


def get_album(db: Session, album_id: uuid.UUID) -> tuple[AlbumSummary, list[Track]]:
    """An album and every recording on it: its own tracks, then the ones that appear on it (Phase 33)."""
    summary, tracks, appearances = get_album_with_appearances(db, album_id)
    return summary, tracks + [t for t, _ in appearances]


def album_appearances(db: Session, album_id: uuid.UUID) -> list[tuple[Track, TrackRelease]]:
    """Recordings that appear on an album without being its own tracks (Phase 33: kept by a duplicate merge that
    folded this album's copy into a track on another album), in disc and track order."""
    rows = db.execute(
        select(Track, TrackRelease)
        .join(TrackRelease, TrackRelease.track_id == Track.id)
        .where(TrackRelease.album_id == album_id, Track.available.is_(True),
               or_(Track.album_id.is_(None), Track.album_id != album_id))
        .order_by(func.coalesce(TrackRelease.disc_number, 1), TrackRelease.track_number.nulls_last(), Track.title)
    ).unique().all()  # fmt: skip
    return [(track, release) for track, release in rows]


def get_album_with_appearances(
    db: Session, album_id: uuid.UUID
) -> tuple[AlbumSummary, list[Track], list[tuple[Track, TrackRelease]]]:
    album = db.get(Album, album_id)
    if album is None:
        raise NotFound("Album not found.")
    tracks, _ = list_tracks(db, sort="album", limit=1000, cursor=None, album_id=album_id)
    appearances = album_appearances(db, album_id)
    every = tracks + [t for t, _ in appearances]
    if not every:
        raise NotFound("Album not found.")
    summary = AlbumSummary(
        album,
        len(every),
        sum(t.duration_ms or 0 for t in every),
        max(t.added_at for t in every),
    )
    return summary, tracks, appearances


# --- artists ------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class ArtistSummary:
    artist: Artist
    album_count: int
    track_count: int
    artwork_id: uuid.UUID | None


def _artist_stats_query() -> Select[*tuple[Any, ...]]:
    """Artists with at least one available track (credited or as album artist), with their figures computed
    per returned artist rather than for the whole library."""
    credited = and_(
        TrackArtist.artist_id == Artist.id, Track.id == TrackArtist.track_id, Track.available.is_(True)
    )
    album_tracks = and_(
        Album.album_artist_id == Artist.id, Track.album_id == Album.id, Track.available.is_(True)
    )
    track_count = (
        select(func.count(func.distinct(Track.id))).select_from(TrackArtist).join(Track, Track.id == TrackArtist.track_id)
        .where(credited).correlate(Artist).scalar_subquery()
    )  # fmt: skip
    album_count = (
        select(func.count(func.distinct(Album.id))).select_from(Album).join(Track, Track.album_id == Album.id)
        .where(album_tracks).correlate(Artist).scalar_subquery()
    )  # fmt: skip
    album_artwork = (
        select(func.min(cast(Album.artwork_id, String))).select_from(Album).join(Track, Track.album_id == Album.id)
        .where(album_tracks).correlate(Artist).scalar_subquery()
    )  # fmt: skip
    has_tracks = (
        select(TrackArtist.track_id).select_from(TrackArtist).join(Track, Track.id == TrackArtist.track_id)
        .where(credited).correlate(Artist).exists()
    )  # fmt: skip
    has_albums = (
        select(Album.id).select_from(Album).join(Track, Track.album_id == Album.id)
        .where(album_tracks).correlate(Artist).exists()
    )  # fmt: skip
    return select(
        Artist,
        func.coalesce(album_count, 0),
        func.coalesce(track_count, 0),
        func.coalesce(cast(Artist.artwork_id, String), album_artwork),
    ).where(or_(has_tracks, has_albums))


def artist_artwork_ids(db: Session, artist_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID | None]:
    """Each artist's picture as its page shows it: its own artwork, else a cover of one of its albums (the fallback
    ``_artist_stats_query`` uses), so lists of artists elsewhere show the same picture."""
    ids = list(set(artist_ids))
    if not ids:
        return {}
    own: dict[uuid.UUID, uuid.UUID | None] = dict(
        db.execute(select(Artist.id, Artist.artwork_id).where(Artist.id.in_(ids))).tuples().all()
    )
    missing = [a for a in ids if own.get(a) is None]
    covers: dict[uuid.UUID, uuid.UUID] = {}
    if missing:
        rows = db.execute(
            select(Album.album_artist_id, func.min(cast(Album.artwork_id, String))).select_from(Album)
            .join(Track, Track.album_id == Album.id)
            .where(Album.album_artist_id.in_(missing), Track.available.is_(True), Album.artwork_id.is_not(None))
            .group_by(Album.album_artist_id)
        )  # fmt: skip
        covers = {a: uuid.UUID(str(art)) for a, art in rows if a is not None and art}
    return {a: own.get(a) or covers.get(a) for a in ids}


def _artist_summary(row: tuple[Artist, int, int, object]) -> ArtistSummary:
    art = row[3]
    return ArtistSummary(row[0], int(row[1]), int(row[2]), uuid.UUID(str(art)) if art else None)


def list_artists(
    db: Session, *, limit: int, cursor: str | None, ids: list[uuid.UUID] | None = None
) -> tuple[list[ArtistSummary], str | None]:
    stmt = _artist_stats_query().order_by(Artist.sort_name, Artist.id)
    if ids is not None:
        stmt = stmt.where(Artist.id.in_(ids))
    if cursor:
        name, last_id = decode_cursor(cursor, 2)
        stmt = stmt.where(
            or_(Artist.sort_name > str(name), and_(Artist.sort_name == str(name), Artist.id > _uuid(last_id)))
        )
    rows = db.execute(stmt.limit(limit + 1)).all()
    items = [_artist_summary(tuple(r)) for r in rows[:limit]]
    next_cursor = None
    if len(rows) > limit:
        last = items[-1].artist
        next_cursor = encode_cursor([last.sort_name, str(last.id)])
    return items, next_cursor


def get_artist(db: Session, artist_id: uuid.UUID) -> ArtistSummary:
    row = db.execute(_artist_stats_query().where(Artist.id == artist_id)).first()
    if row is None:
        raise NotFound("Artist not found.")
    return _artist_summary(tuple(row))


# --- search -------------------------------------------------------------------------------------------------

_TOKEN = re.compile(r"[\w]+", re.UNICODE)


@dataclass(slots=True)
class SearchResults:
    tracks: list[Track]
    albums: list[AlbumSummary]
    artists: list[ArtistSummary]


def _prefix_tsquery(query: str) -> str | None:
    tokens = _TOKEN.findall(search_key(query))[:12]
    if not tokens:
        return None
    return " & ".join(f"{token}:*" for token in tokens)


def _version_order(prefs: Any, rank: Any) -> list[Any]:
    from sqlalchemy import case

    from sonara.models import RecordingVersionAssignment

    def has(slugs: list[str]) -> Any:
        return select(RecordingVersionAssignment.track_id).where(
            RecordingVersionAssignment.track_id == Track.id, RecordingVersionAssignment.version_slug.in_(slugs),
            RecordingVersionAssignment.status != "rejected").exists()  # fmt: skip

    order: list[Any] = []
    if prefs.excluded_types:
        order.append(case((has(prefs.excluded_types), 1), else_=0))
    # Postgres rounds to decimal places only as numeric (there is no round(double precision, integer)).
    order.append(func.round(rank.cast(Numeric), 2).desc())
    if prefs.mode == "prefer_types" and prefs.preferred_types:
        order.append(case((has(prefs.preferred_types), 0), else_=1))
    elif prefs.mode == "prefer_original":
        derived = [
            "cover",
            "nightcore",
            "daycore",
            "sped_up",
            "slowed",
            "slowed_reverb",
            "remix",
            "mashup",
            "live",
            "karaoke",
            "instrumental",
            "8d_audio",
        ]
        order.append(case((has(derived), 1), else_=0))
    if prefs.explicit in ("explicit", "clean"):
        order.append(case((Track.explicit.is_(prefs.explicit == "explicit"), 0), else_=1))
    return [*order, Track.id]


def search(db: Session, query: str, *, limit: int = 10, prefs: Any = None) -> SearchResults:
    """Full-text prefix search with trigram typo tolerance, grouped by type.

    With recording version preferences (``prefs``), excluded versions rank last and, among equally relevant
    results, preferred versions come first."""
    normalized = search_key(query)
    if not normalized:
        return SearchResults([], [], [])
    tsquery = _prefix_tsquery(query)
    ts = func.to_tsquery(text("'simple'::regconfig"), tsquery) if tsquery else None

    similarity = func.word_similarity(normalized, Track.search_text)
    conditions = [Track.search_text.op("%>")(normalized)]  # word similarity, typo tolerant
    if ts is not None:
        conditions.append(Track.search_vector.op("@@")(ts))
    rank = func.greatest(func.ts_rank(Track.search_vector, ts), similarity) if ts is not None else similarity
    order: list[Any] = [rank.desc(), Track.id]
    if prefs is not None and not prefs.neutral:
        order = _version_order(prefs, rank)
    tracks = list(db.scalars(_track_query().where(or_(*conditions)).order_by(*order).limit(limit)).unique())

    folded = fold(query)
    album_sim = func.word_similarity(folded, Album.title_normalized)
    track_count, duration, added_at, has_tracks = _album_stats()
    album_rows = db.execute(
        select(Album, track_count, duration, added_at)
        .where(
            has_tracks,
            or_(Album.title_normalized.op("%>")(folded), Album.title_normalized.startswith(folded)),
        )
        .order_by(album_sim.desc(), Album.title_normalized)
        .limit(limit)
    ).all()
    albums = [AlbumSummary(r[0], int(r[1]), int(r[2]), r[3]) for r in album_rows]

    artist_sim = func.word_similarity(folded, Artist.name_normalized)
    artist_rows = db.execute(
        _artist_stats_query()
        .where(or_(Artist.name_normalized.op("%>")(folded), Artist.name_normalized.startswith(folded)))
        .order_by(artist_sim.desc(), Artist.sort_name)
        .limit(limit)
    ).all()
    artists = [_artist_summary(tuple(r)) for r in artist_rows]
    return SearchResults(tracks, albums, artists)


# --- stats --------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class LibraryStats:
    tracks: int
    albums: int
    artists: int
    duration_ms: int
    size_bytes: int
    missing_files: int
    unreadable_files: int


def library_stats(db: Session) -> LibraryStats:
    tracks, duration = db.execute(
        select(func.count(Track.id), func.coalesce(func.sum(Track.duration_ms), 0)).where(
            Track.available.is_(True)
        )
    ).one()
    albums = db.scalar(
        select(func.count(func.distinct(Track.album_id))).where(
            Track.available.is_(True), Track.album_id.isnot(None)
        )
    )
    artists = db.scalar(
        select(func.count(func.distinct(TrackArtist.artist_id)))
        .join(Track, Track.id == TrackArtist.track_id)
        .where(Track.available.is_(True))
    )
    size = db.scalar(
        select(func.coalesce(func.sum(AudioFile.size_bytes), 0)).where(AudioFile.status == "present")
    )
    missing = db.scalar(select(func.count(AudioFile.id)).where(AudioFile.status == "missing"))
    unreadable = db.scalar(select(func.count(AudioFile.id)).where(AudioFile.status == "unreadable"))
    return LibraryStats(
        int(tracks or 0), int(albums or 0), int(artists or 0), int(duration or 0), int(size or 0), int(missing or 0),
        int(unreadable or 0),
    )  # fmt: skip
