"""Recordings as the rules of a Blend see them (builder BV): which keys mean the same recording, which ones a Blend knows,
what a recording is (artists, song, genres, languages, version types, explicit) and what keeps it out of the playlist.

Nothing here depends on who asks: the caller's own library restrictions don't change what is left out, so every query on
tracks and artists goes to the tables, past the restrictions of a request. What people see goes through ``items.resolve``.

An outside recording (``x:``) that is in the library by now and its track (``t:``) are the same recording:
:func:`canonical` gives the track's key. Votes, vetoes and exclusions count for both.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import (
    Artist,
    Blend,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendSnapshot,
    BlendSuggestion,
    ExternalRecording,
    RecordingRelationship,
    Track,
    User,
)
from sonara.services.blend import config, items
from sonara.services.blend.naming import People
from sonara.services.library.text import search_key
from sonara.services.timemachine import keys as tm_keys

if TYPE_CHECKING:
    from sonara.services.blend.voting import Blocked

__all__ = [
    "EMPTY",
    "Recording",
    "Sieve",
    "Traits",
    "canonical",
    "check_key",
    "find",
    "known",
    "require_there",
    "same_song",
    "traits",
    "variants",
    "visible_keys",
    "with_subgenres",
]

_TRACKS = Track.__table__
_ARTISTS = Artist.__table__
_OUTSIDE = ExternalRecording.__table__


@dataclass(frozen=True)
class Recording:
    """The recording columns of a Blend's tables."""

    recording_key: str
    track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_ms: int | None = None

    @classmethod
    def of(cls, row: Any) -> Recording:
        return cls(row.recording_key, row.track_id, row.external_recording_id, row.title, row.artist, row.album,
                   row.duration_ms)  # fmt: skip

    def columns(self) -> dict[str, Any]:
        return asdict(self)


def check_key(key: str) -> str:
    """``key`` when it is a recording key; NotFound otherwise (a recording nobody has)."""
    try:
        if len(key) > 80:
            raise ValueError(key)
        tm_keys.parse(key)
    except ValueError as exc:
        raise NotFound("This recording isn't in this Blend.") from exc
    return key


# --- the same recording under two keys ------------------------------------------------------------------------------


def canonical(db: Session, keys: Iterable[str]) -> dict[str, str]:
    """``{key: the key that stands for it}``: the track's for an outside recording that is in the library by now."""
    out = {key: key for key in keys}
    outside = {i: key for key in out if (i := tm_keys.external_id(key)) is not None}
    if outside:
        rows = db.execute(
            select(_OUTSIDE.c.id, _OUTSIDE.c.local_track_id).where(
                in_values(_OUTSIDE.c.id, list(outside)), _OUTSIDE.c.local_track_id.is_not(None)
            )
        )
        for external_id, track_id in rows:
            out[outside[external_id]] = f"t:{track_id}"
    return out


def variants(db: Session, keys: Iterable[str]) -> set[str]:
    """``keys`` with every other key of the same recordings."""
    found = canonical(db, keys)
    out = set(found) | set(found.values())
    tracks = [i for key in out if (i := tm_keys.track_id(key)) is not None]
    if tracks:
        out |= {
            f"x:{i}"
            for i in db.scalars(select(_OUTSIDE.c.id).where(in_values(_OUTSIDE.c.local_track_id, tracks)))
        }
    return out


# --- recordings a Blend knows ---------------------------------------------------------------------------------------


def known(db: Session, blend: Blend, keys: Collection[str]) -> dict[str, Recording]:
    """Those of ``keys`` that are or were in this Blend (its playlists, discoveries, suggestions, added tracks), with
    what is stored about them, the newest first."""
    if not keys:
        return {}
    wanted = list(keys)
    out: dict[str, Recording] = {}
    queries = [
        select(BlendEntry)
        .join(BlendSnapshot, BlendSnapshot.id == BlendEntry.snapshot_id)
        .where(BlendSnapshot.blend_id == blend.id, in_values(BlendEntry.recording_key, wanted))
        .ext(distinct_on(BlendEntry.recording_key))
        .order_by(BlendEntry.recording_key, BlendSnapshot.number.desc())
    ]
    for model in (BlendCurated, BlendDiscovery, BlendSuggestion):
        queries.append(
            select(model).where(model.blend_id == blend.id, in_values(model.recording_key, wanted))  # type: ignore[arg-type]
        )
    for query in queries:
        for row in db.scalars(query):
            out.setdefault(row.recording_key, Recording.of(row))
    return out


def find(db: Session, user: User, blend: Blend, key: str, *, library: bool = False) -> Recording:
    """The recording ``key`` for something ``user`` does with it. NotFound when this Blend doesn't know it or they may not
    see it, with the same words. ``library``: any track of the library they may see will do as well."""
    check_key(key)
    found = known(db, blend, [key]).get(key)
    if found is None and library and (track_id := tm_keys.track_id(key)) is not None:
        track = db.scalar(  # in the caller's restrictions
            select(Track).where(Track.id == track_id, Track.deleted_at.is_(None))
        )
        if track is not None:
            return Recording(key, track.id, None, track.title[:500],
                             ", ".join(a.name for a in track.display_artists)[:500] or None,
                             track.album.title[:500] if track.album is not None else None, track.duration_ms)  # fmt: skip
    if found is None or not visible_keys(db, user, blend, [found]):
        raise NotFound("This recording isn't in this Blend.")
    return found


def visible_keys(db: Session, user: User, blend: Blend, rows: Iterable[Recording]) -> set[str]:
    """The keys of those recordings ``user`` may see (everyone without library restrictions sees all)."""
    from sonara.services import restrictions

    given = list(rows)
    if not restrictions.of(user).active:
        return {row.recording_key for row in given}
    resolved = items.resolve(db, user, blend, [items.EntryRow.of(row) for row in given], people=People())
    return {item.row.key for item in resolved.items}


def same_song(db: Session, key: str, other: str) -> bool:
    """Whether two library tracks are recordings of one song by **confirmed** links: a composition they share, or one
    made from the other."""
    a, b = (tm_keys.track_id(k) for k in (canonical(db, [key])[key], canonical(db, [other])[other]))
    if a is None or b is None or a == b:
        return False
    found = traits(db, [f"t:{a}", f"t:{b}"])
    if found[f"t:{a}"].works & found[f"t:{b}"].works:
        return True
    link = RecordingRelationship
    return db.scalar(
        select(link.id).where(link.kind == "derived_from", link.status == "confirmed",
                              ((link.track_id == a) & (link.related_track_id == b))
                              | ((link.track_id == b) & (link.related_track_id == a))).limit(1)
    ) is not None  # fmt: skip


# --- what a recording is ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Traits:
    """What the rules look at. Only what is known: nothing is guessed for a track without a genre, a year or a
    language. ``names``: folded artist names of something outside the library, which has no artist ids."""

    artists: frozenset[uuid.UUID] = frozenset()
    names: frozenset[str] = frozenset()
    works: frozenset[uuid.UUID] = frozenset()
    genres: frozenset[uuid.UUID] = frozenset()
    languages: frozenset[str] = frozenset()
    version_types: frozenset[str] = frozenset()
    explicit: bool = False
    year: int | None = None


EMPTY = Traits()


def traits(db: Session, keys: Iterable[str]) -> dict[str, Traits]:
    """:class:`Traits` by key, in a fixed number of queries. Keys of things that are gone get empty ones."""
    stands_for = canonical(db, keys)
    tracks = {i: key for key in set(stands_for.values()) if (i := tm_keys.track_id(key)) is not None}
    outside = {i: key for key in set(stands_for.values()) if (i := tm_keys.external_id(key)) is not None}
    found = {**_of_tracks(db, tracks), **_of_outside(db, outside)}
    return {key: found.get(stand, EMPTY) for key, stand in stands_for.items()}


def _of_tracks(db: Session, tracks: Mapping[uuid.UUID, str]) -> dict[str, Traits]:
    from sonara.models import TrackArtist
    from sonara.services import statistics
    from sonara.services.metadata import categories
    from sonara.services.versions import service as versions

    if not tracks:
        return {}
    ids = list(tracks)
    scope = select(_TRACKS.c.id).where(in_values(_TRACKS.c.id, ids))
    artists: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    credited = statistics.credited_artists(scope)
    for track_id, artist_id in db.execute(select(credited.c.track_id, credited.c.artist_id)):
        artists[track_id].add(artist_id)
    for track_id, artist_id in db.execute(
        select(TrackArtist.track_id, TrackArtist.artist_id).where(
            in_values(TrackArtist.track_id, ids), TrackArtist.role.in_(("primary", "featured")))
    ):  # fmt: skip
        artists[track_id].add(artist_id)

    # An edit (nightcore, slowed…) is a recording of the song it was made from.
    links = db.execute(
        select(RecordingRelationship.track_id, RecordingRelationship.related_track_id).where(
            in_values(RecordingRelationship.track_id, ids), RecordingRelationship.kind == "derived_from",
            RecordingRelationship.status == "confirmed", RecordingRelationship.related_track_id.is_not(None))
    ).all()  # fmt: skip
    parents = [(track_id, parent) for track_id, parent in links if parent is not None]
    composed = statistics.confirmed_compositions(db, list({*ids, *(parent for _, parent in parents)}))
    works = {i: set(composed.get(i, [])) for i in ids}
    for track_id, parent in parents:
        works[track_id].update(composed.get(parent, []))

    genres: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    effective = statistics.effective_genres(scope)
    for track_id, genre_id in db.execute(select(effective.c.track_id, effective.c.genre_id)):
        genres[track_id].add(genre_id)
    languages = categories.effective_languages(db, ids)
    types = versions.active_types(db, ids)
    out = {}
    for track_id, explicit, year in db.execute(
        select(_TRACKS.c.id, _TRACKS.c.explicit, _TRACKS.c.release_year).where(in_values(_TRACKS.c.id, ids))
    ):
        out[tracks[track_id]] = Traits(
            artists=frozenset(artists[track_id]), works=frozenset(works[track_id]),
            genres=frozenset(genres[track_id]), languages=frozenset(i[0] for i in languages.get(track_id, [])),
            version_types=frozenset(types.get(track_id, [])), explicit=explicit is True, year=year,
        )  # fmt: skip
    return out


def _of_outside(db: Session, outside: Mapping[uuid.UUID, str]) -> dict[str, Traits]:
    from sonara.services.metadata.genres import GenreIndex, genre_key
    from sonara.services.versions import detect

    if not outside:
        return {}
    rows = list(db.scalars(select(ExternalRecording).where(in_values(ExternalRecording.id, list(outside)))))
    index = GenreIndex.load(db) if any(row.genres for row in rows) else GenreIndex()
    return {
        outside[row.id]: Traits(
            names=frozenset(search_key(name) for name in row.artists),
            genres=frozenset(g for name in row.genres or [] if (g := index.keys.get(genre_key(name))) is not None),
            version_types=frozenset(detect.parse(row.title).slugs), explicit=row.explicit is True,
            year=row.release_year,
        )
        for row in rows
    }  # fmt: skip


# --- what keeps it out ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Sieve:
    """What may not be in the playlist: ``blocked`` (votes and exclusions) and, when given, the content rules of the
    Blend's settings. :meth:`of` loads what the comparisons need once."""

    blocked: Blocked
    content: config.Content | None = None
    excluded_types: frozenset[str] = frozenset()
    artist_names: frozenset[str] = frozenset()  # folded names of the blocked artists, for outside recordings
    content_artist_names: frozenset[str] = frozenset()
    wanted_genres: frozenset[uuid.UUID] = frozenset()  # with everything below them
    unwanted_genres: frozenset[uuid.UUID] = frozenset()

    @classmethod
    def of(cls, db: Session, blocked: Blocked, settings: config.BlendConfig | None = None) -> Sieve:
        out = cls(blocked, artist_names=_names(db, blocked.artists))
        if settings is None:
            return out
        content = settings.rules.content
        return replace(
            out, content=content, excluded_types=frozenset(settings.rules.versions.exclude),
            content_artist_names=_names(db, content.artists_exclude),
            wanted_genres=with_subgenres(db, content.genres.include),
            unwanted_genres=with_subgenres(db, content.genres.exclude),
        )  # fmt: skip

    def left_out(self, key: str, it: Traits) -> bool:
        """Whether a vote or an exclusion keeps it out."""
        b = self.blocked
        return bool(
            key in b.recordings
            or it.works & b.works
            or it.artists & b.artists
            or it.names & self.artist_names
            or it.genres & b.genres
            or it.languages & b.languages
            or it.version_types & b.version_types
            or (b.explicit and it.explicit)
        )

    def against_settings(self, it: Traits) -> str | None:
        """Which content rule of the Blend it goes against, in words (None: none). What isn't known about a track is
        never held against it."""
        rules = self.content
        if rules is None:
            return None
        languages, kinds = rules.languages, it.version_types
        if rules.explicit == "clean_only" and it.explicit:
            return "This Blend only takes clean music."
        if it.artists & set(rules.artists_exclude) or it.names & self.content_artist_names:
            return "This Blend leaves this artist out."
        if it.genres & self.unwanted_genres:
            return "This Blend leaves this genre out."
        if self.wanted_genres and it.genres and not it.genres & self.wanted_genres:
            return "This track isn't in this Blend's genres."
        if it.languages & set(languages.exclude):
            return "This Blend leaves this language out."
        if languages.include and it.languages and not it.languages & set(languages.include):
            return "This track isn't in this Blend's languages."
        if kinds & self.excluded_types:
            return "This Blend leaves this kind of version out."
        if rules.decades and it.year is not None and it.year // 10 * 10 not in rules.decades:
            return "This track isn't from this Blend's decades."
        return None

    def keeps(self, key: str, it: Traits) -> bool:
        return not self.left_out(key, it) and self.against_settings(it) is None


def _names(db: Session, artist_ids: Iterable[uuid.UUID]) -> frozenset[str]:
    ids = list(artist_ids)
    if not ids:
        return frozenset()
    names = db.scalars(select(_ARTISTS.c.name).where(in_values(_ARTISTS.c.id, ids)))
    return frozenset(search_key(name) for name in names)


def with_subgenres(db: Session, genre_ids: Iterable[uuid.UUID]) -> frozenset[uuid.UUID]:
    """Genres with everything below them."""
    from sonara.services.metadata.genres import GenreIndex

    ids = list(genre_ids)
    if not ids:
        return frozenset()
    index = GenreIndex.load(db)
    return frozenset().union(*(index.descendants(i) for i in ids))


def require_there(db: Session, recording: Recording) -> None:
    """Raise when the recording behind a ``t:`` key is gone from the library."""
    if recording.track_id is None:
        return
    there = db.scalar(
        select(_TRACKS.c.id).where(_TRACKS.c.id == recording.track_id, _TRACKS.c.deleted_at.is_(None))
    )
    if there is None:
        raise ValidationFailed({"recording_key": ["this track isn't in the library anymore"]})
