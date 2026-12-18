"""Artists and albums that may be in the library twice (spec 58.23). Candidates only: a person compares them and uses the
merge dialog the library has had for long (``POST /artists/{id}/merge``, ``POST /albums/{id}/merge``).

Artists: two with the same name (Sonara keeps them apart because MusicBrainz knows them as different people, or knows
only one of them), an artist whose other name is another artist's name, and names that differ only in punctuation,
spaces or a leading "the". Albums: the same title by the same artist, spelled the same or nearly. Albums MusicBrainz knows as two releases
are editions, not duplicates, and are left out."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session, aliased

from sonara.core.sql import in_values
from sonara.models import Album, Artist, ArtistAlias, Track, TrackArtist

__all__ = ["REASONS", "Group", "albums", "artists", "components", "described"]

REASONS = {
    "same_name": "The same name",
    "alias": "One artist's other name is the other one's name",
    "spelling": "The names differ only in punctuation, spaces or “the”",
    "same_title": "The same title by the same artist",
}
MAX_PAIRS = 20_000  # a library that has more than this many has another problem; the list says it is cut off
_PUNCTUATION = " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~" + "\u2018\u2019\u201c\u201d\u2013\u2014\u00b7"


@dataclass
class Group:
    """Artists or albums that may be one. ``different_ids``: MusicBrainz knows at least two of them as different."""

    reason: str
    ids: list[uuid.UUID]
    different_ids: bool = False
    entries: list[dict[str, Any]] = field(default_factory=list)


def _squeezed(name: Any) -> Any:
    """A name without spaces, punctuation and a leading article. Only ASCII signs and a few quotes are dropped, so names
    in other scripts stay whole whatever the database's locale is."""
    plain = case((name.like("the %"), func.substr(name, 5)), else_=name)
    return func.translate(plain, _PUNCTUATION, "")


def artists(db: Session) -> list[Group]:
    a, b = aliased(Artist), aliased(Artist)
    other = ArtistAlias.__table__
    pairs: list[tuple[uuid.UUID, uuid.UUID, str, bool]] = []
    differ = and_(a.musicbrainz_id.is_not(None), b.musicbrainz_id.is_not(None))
    named = select(a.id, b.id, differ).join(b, and_(b.name_normalized == a.name_normalized, b.id > a.id)).where(
        a.name_normalized != "").limit(MAX_PAIRS)  # fmt: skip
    pairs += [(x, y, "same_name", bool(d)) for x, y, d in db.execute(named)]
    known_as = (
        select(a.id, b.id, differ)
        .join(other, other.c.artist_id == a.id)
        .join(b, and_(b.name_normalized == other.c.name_normalized, b.id != a.id))
        .where(other.c.name_normalized != "", b.name_normalized != a.name_normalized)
        .distinct()
        .limit(MAX_PAIRS)
    )
    pairs += [(x, y, "alias", bool(d)) for x, y, d in db.execute(known_as)]
    ids_of = select(Artist.id.label("id"), Artist.name_normalized.label("name"), Artist.musicbrainz_id.label("mbid"),
                    _squeezed(Artist.name_normalized).label("key")).cte("squeezed")  # fmt: skip
    first, second = ids_of.alias("first"), ids_of.alias("second")
    spelled = (
        select(first.c.id, second.c.id, and_(first.c.mbid.is_not(None), second.c.mbid.is_not(None)))
        .join(second, and_(second.c.key == first.c.key, second.c.id > first.c.id))
        .where(func.length(first.c.key) >= 2, first.c.name != second.c.name)
        .limit(MAX_PAIRS)
    )
    pairs += [(x, y, "spelling", bool(d)) for x, y, d in db.execute(spelled)]
    return _grouped(pairs)


def albums(db: Session) -> list[Group]:
    titles = select(
        Album.id.label("id"),
        Album.album_artist_id.label("artist"),
        Album.title_normalized.label("title"),
        Album.musicbrainz_release_id.label("mbid"),
        _squeezed(Album.title_normalized).label("key"),
    )
    known = titles.where(Album.title_normalized != "", _filled(Album)).cte("titles")  # fmt: skip
    a, b = known.alias("a"), known.alias("b")
    found = (
        select(a.c.id, b.c.id, a.c.title == b.c.title)
        .join(b, and_(b.c.artist == a.c.artist, b.c.key == a.c.key, b.c.id > a.c.id))
        .where(func.length(a.c.key) >= 2, or_(a.c.mbid.is_(None), b.c.mbid.is_(None)))
        .limit(MAX_PAIRS)
    )
    pairs = [(x, y, "same_title" if same else "spelling", False) for x, y, same in db.execute(found)]
    return _grouped(sorted(pairs, key=lambda p: p[2] != "same_title"))


def _filled(album: Any) -> Any:
    """An album without tracks is cleaned up by the next scan; it is nobody's duplicate."""
    tracks = Track.__table__.alias()
    return select(tracks.c.id).where(tracks.c.album_id == album.id, tracks.c.available).exists()


def components(pairs: Iterable[tuple[uuid.UUID, uuid.UUID]]) -> dict[uuid.UUID, uuid.UUID]:
    """What is connected belongs together: every id with the one that stands for its group."""
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def root(of: uuid.UUID) -> uuid.UUID:
        while parent.setdefault(of, of) != of:
            parent[of] = parent[parent[of]]
            of = parent[of]
        return of

    for x, y in pairs:
        parent[root(y)] = root(x)
    return {i: root(i) for i in list(parent)}


def _grouped(pairs: list[tuple[uuid.UUID, uuid.UUID, str, bool]]) -> list[Group]:
    """A group's reason is the one given first."""
    group_of = components((x, y) for x, y, _, _ in pairs)
    members: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    reasons: dict[uuid.UUID, str] = {}
    differ: dict[uuid.UUID, bool] = defaultdict(bool)
    for x, y, reason, different in pairs:
        group = group_of[x]
        members[group] |= {x, y}
        reasons.setdefault(group, reason)
        differ[group] |= different
    found = [Group(reasons[g], sorted(ids), differ[g]) for g, ids in members.items()]
    return sorted(found, key=lambda g: (-len(g.ids), g.ids[0]))


def described(db: Session, kind: Literal["artists", "albums"], groups: list[Group]) -> list[Group]:
    """The same groups with what a person needs to compare them: names, pictures, tracks in the library. The one with
    the most tracks comes first: it is the one to keep, usually."""
    ids = [i for g in groups for i in g.ids]
    known = _artists(db, ids) if kind == "artists" else _albums(db, ids)
    for group in groups:
        group.entries = sorted(
            (known[i] for i in group.ids if i in known), key=lambda e: (-e["tracks"], e["name"])
        )
    return [g for g in groups if len(g.entries) > 1]


def _artists(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    counted = (
        select(TrackArtist.artist_id, func.count(func.distinct(Track.id)).label("tracks"),
               func.count(func.distinct(Track.album_id)).label("albums"))
        .join(Track, Track.id == TrackArtist.track_id)
        .where(Track.available.is_(True), in_values(TrackArtist.artist_id, ids))
        .group_by(TrackArtist.artist_id).subquery()
    )  # fmt: skip
    rows = db.execute(select(Artist.id, Artist.name, Artist.musicbrainz_id, Artist.artwork_id, counted.c.tracks,
                             counted.c.albums).outerjoin(counted, counted.c.artist_id == Artist.id)
                      .where(in_values(Artist.id, ids)))  # fmt: skip
    return {i: {"id": i, "name": name, "detail": None, "musicbrainz_id": mbid, "artwork_id": art, "year": None,
                "tracks": int(tracks or 0), "albums": int(albums or 0)}
            for i, name, mbid, art, tracks, albums in rows}  # fmt: skip


def _albums(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    counted = (
        select(Track.album_id, func.count(Track.id).label("tracks"))
        .where(Track.available.is_(True), in_values(Track.album_id, ids))
        .group_by(Track.album_id)
        .subquery()
    )
    artist = Artist.__table__
    rows = db.execute(select(Album.id, Album.title, artist.c.name, Album.musicbrainz_release_id, Album.artwork_id,
                             func.coalesce(Album.release_year, Album.original_year), counted.c.tracks)
                      .join(artist, artist.c.id == Album.album_artist_id)
                      .outerjoin(counted, counted.c.album_id == Album.id).where(in_values(Album.id, ids)))  # fmt: skip
    return {i: {"id": i, "name": title, "detail": by, "musicbrainz_id": mbid, "artwork_id": art, "year": year,
                "tracks": int(tracks or 0), "albums": None}
            for i, title, by, mbid, art, year, tracks in rows}  # fmt: skip
