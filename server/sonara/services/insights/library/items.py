"""The tracks behind a check, a page at a time (spec 58.21 to 58.24: every number can be opened).

The list is always read now, also when the number beside it was stored this morning: something repaired since is gone from
it. ``total`` is counted with it.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import ColumnElement, String, cast, func, select
from sqlalchemy.orm import aliased

from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Album, Artist, Track, TrackArtist, TrackSource
from sonara.services.insights.library import checks
from sonara.services.insights.library.checks import Check, Reader
from sonara.services.insights.library.source import Tracks

__all__ = ["SORTS", "Found", "Page", "listing", "page"]

SORTS = {
    "added": "Newest first",
    "title": "Title",
    "album": "Album and track number",
    "plays": "Most played first",
    "size": "Largest first",
    "spread": "Taking turns between artists",
}


@dataclass(frozen=True)
class Found:
    """A track of a list: what the list is about, beside the track itself. ``plays`` and ``last_played_at`` are the
    person's own; ``notes`` say what is wrong, for checks where the track alone doesn't show it."""

    id: uuid.UUID
    size_bytes: int | None = None
    plays: int | None = None
    last_played_at: datetime | None = None
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Page:
    found: Sequence[Found]
    total: int


def _order(tracks: Tracks, sort: str) -> list[Any]:
    """Ends with the id, so pages never overlap."""
    if sort == "title":
        return [Track.title_normalized, Track.id]
    if sort == "album":
        return [func.lower(tracks.album.title).nulls_last(), Track.album_id, Track.disc_number.nulls_first(),
                Track.track_number.nulls_last(), Track.id]  # fmt: skip
    if sort == "plays":
        return [tracks.plays.plays.desc().nulls_last(), Track.added_at.desc(), Track.id]
    if sort == "size":
        return [tracks.file.size_bytes.desc().nulls_last(), Track.id]
    if sort == "spread":
        return _taking_turns(tracks.reader.now.date())
    return [Track.added_at.desc(), Track.id]


def _taking_turns(day: date) -> list[Any]:
    """One track of every artist, then a second one of each… in an order that is another one tomorrow, so a playlist made
    of it again doesn't begin with the same songs."""
    link = TrackArtist.__table__
    artist = (select(func.min(cast(link.c.artist_id, String))).where(link.c.track_id == Track.id,
                                                                    link.c.role == "primary").scalar_subquery())  # fmt: skip
    shuffled = func.md5(func.concat(cast(Track.id, String), day.isoformat()))
    turn = func.row_number().over(partition_by=artist, order_by=shuffled)
    return [turn, func.md5(func.concat(artist, day.isoformat())), Track.id]


def listing(
    reader: Reader, where: ColumnElement[bool] | Callable[[Tracks], ColumnElement[bool]], *, sort: str = "added",
    limit: int = 50, offset: int = 0, playable: bool = True,
) -> Page:  # fmt: skip
    """Tracks that meet a condition. ``playable`` false: also those whose files are gone."""
    tracks = Tracks(reader)
    condition = where(tracks) if callable(where) else where
    count = tracks.select(func.count(), playable=playable).where(condition)
    total = int(reader.db.scalar(count) or 0)
    if offset >= total:
        return Page([], total)
    order = _order(tracks, sort)
    columns = [Track.id, tracks.file.size_bytes]
    if reader.user is not None:
        columns += [tracks.plays.plays, tracks.plays.last_at]
    rows = reader.db.execute(
        tracks.select(*columns, playable=playable)
        .where(condition)
        .order_by(*order)
        .limit(limit)
        .offset(offset)
    ).all()
    own = reader.user is not None
    return Page(
        [Found(r[0], r[1], int(r[2] or 0) if own else None, r[3] if own else None) for r in rows], total
    )


def page(
    reader: Reader, check: Check, *, filters: dict[str, Any] | None = None, sort: str | None = None, limit: int = 50,
    offset: int = 0,
) -> Page:  # fmt: skip
    """What a check finds. ``filters``: a filter tree of the dataset ``usage``, checked already."""
    order = sort or check.sort
    if order not in SORTS:
        raise ValidationFailed({"sort": [f"one of {', '.join(SORTS)}"]})
    if order == "plays" and reader.user is None:
        order = "added"
    found = listing(reader, lambda tracks: checks.condition(reader, check) & tracks.where(filters), sort=order,
                    limit=limit, offset=offset, playable=check.only_playable)  # fmt: skip
    explain = _NOTES.get(check.key)
    if explain is None or not found.found:
        return found
    notes = explain(reader, [f.id for f in found.found])
    return Page([Found(f.id, f.size_bytes, f.plays, f.last_played_at, tuple(notes.get(f.id, ()))) for f in found.found],
                found.total)  # fmt: skip


# --- what is wrong, where the track alone doesn't show it --------------------------------------------------------------------

Notes = dict[uuid.UUID, list[str]]


def _same_number(reader: Reader, ids: list[uuid.UUID]) -> Notes:
    other = aliased(Track)
    rows = reader.db.execute(
        select(Track.id, Track.track_number, other.title)
        .join(other, (other.album_id == Track.album_id) & (other.track_number == Track.track_number)
              & (func.coalesce(other.disc_number, 1) == func.coalesce(Track.disc_number, 1)) & (other.id != Track.id))
        .where(in_values(Track.id, ids), other.available.is_(True)).order_by(other.title)
    )  # fmt: skip
    notes: Notes = {}
    for track_id, number, title in rows:
        notes.setdefault(track_id, []).append(f"“{title}” is number {number}, too")
    return notes


def _dates(reader: Reader, ids: list[uuid.UUID]) -> Notes:
    album, latest = Album.__table__, reader.now.year + 1
    rows = reader.db.execute(
        select(Track.id, Track.release_year, album.c.original_year, album.c.release_year, album.c.release_date)
        .outerjoin(album, album.c.id == Track.album_id).where(in_values(Track.id, ids))
    )  # fmt: skip

    def impossible(year: int | None) -> bool:
        return year is not None and not checks.OLDEST_YEAR <= year <= latest

    notes: Notes = {}
    for track_id, year, original, release, day in rows:
        said = notes.setdefault(track_id, [])
        if impossible(year):
            said.append(f"The track's year is {year}")
        if original is not None and release is not None and original > release:
            said.append(f"The album's original year is {original}, and it came out in {release}")
        elif impossible(original):
            said.append(f"The album's original year is {original}")
        if day is not None and release is not None and day.year != release:
            said.append(f"The album's release date is {day.isoformat()}, and its release year {release}")
        elif impossible(release):
            said.append(f"The album's release year is {release}")
    return notes


_NUMBERS = (("isrc", "ISRC"), ("mb_recording_id", "MusicBrainz recording"))


def _sources(reader: Reader, ids: list[uuid.UUID]) -> Notes:
    rows = reader.db.execute(
        select(TrackSource.track_id, TrackSource.source, TrackSource.values)
        .where(in_values(TrackSource.track_id, ids), TrackSource.source.in_(("embedded", "musicbrainz")))
    )  # fmt: skip
    said: dict[uuid.UUID, dict[str, dict[str, Any]]] = {}
    for track_id, source, values in rows:
        said.setdefault(track_id, {})[source] = values
    notes: Notes = {}
    for track_id, by in said.items():
        for key, name in _NUMBERS:
            tags, found = (str(by.get(s, {}).get(key) or "") for s in ("embedded", "musicbrainz"))
            if tags and found and tags.replace("-", "").lower() != found.replace("-", "").lower():
                notes.setdefault(track_id, []).append(f"{name}: {tags} in the file, {found} at MusicBrainz")
    return notes


def _shared(reader: Reader, ids: list[uuid.UUID]) -> Notes:
    other, artist = aliased(Track), Artist.__table__
    link = TrackArtist.__table__
    notes: Notes = {}
    for column, name in (("isrc", "ISRC"), ("musicbrainz_recording_id", "MusicBrainz recording")):
        mine, theirs = getattr(Track, column), getattr(other, column)
        by = (
            select(func.string_agg(artist.c.name, ", ")).select_from(link.join(artist, artist.c.id == link.c.artist_id))
            .where(link.c.track_id == other.id, link.c.role == "primary").scalar_subquery()
        )  # fmt: skip
        rows = reader.db.execute(
            select(Track.id, other.title, by).join(other, (theirs == mine) & (other.id != Track.id))
            .where(in_values(Track.id, ids), other.available.is_(True)).order_by(other.title)
        )  # fmt: skip
        for track_id, title, artists in rows:
            notes.setdefault(track_id, []).append(
                f"The same {name} as “{title}”{f' by {artists}' if artists else ''}"
            )
    return notes


_NOTES: dict[str, Callable[[Reader, list[uuid.UUID]], Notes]] = {
    "same_number": _same_number,
    "impossible_dates": _dates,
    "sources_disagree": _sources,
    "shared_identifier": _shared,
}
