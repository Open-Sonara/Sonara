"""Era (decade) classification from release years.

A track's era year is the album's original release year when known (so a 2011 remaster of a 1973 album
stays in the 1970s), otherwise the track's own year, otherwise the album's release year. Decades are
derived from the data, so future decades appear automatically.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Integer, case, cast, func, literal, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import Album, Track

BEFORE = "before-1950"
UNKNOWN = "unknown"
_DECADE = re.compile(r"^(\d{4})s$")


def era_year(album: type[Album] = Album) -> ColumnElement[int | None]:
    return func.coalesce(album.original_year, Track.release_year, album.release_year)


def era_label(era_id: str) -> str:
    if era_id == BEFORE:
        return "Before 1950"
    if era_id == UNKNOWN:
        return "Unknown year"
    return era_id


def parse_era(era_id: str) -> tuple[int | None, int | None] | None:
    """(first year, last year) of an era; None for the unknown bucket."""
    if era_id == UNKNOWN:
        return None
    if era_id == BEFORE:
        return (None, 1949)
    match = _DECADE.match(era_id)
    if not match or int(match.group(1)) % 10 or int(match.group(1)) < 1950:
        raise ValidationFailed({"era": ["use before-1950, a decade such as 1990s, or unknown"]})
    start = int(match.group(1))
    return (start, start + 9)


def era_condition(era_id: str, year: ColumnElement[int | None]) -> ColumnElement[bool]:
    bounds = parse_era(era_id)
    if bounds is None:
        return year.is_(None)
    start, end = bounds
    if start is None:
        return year <= end
    return year.between(start, end)


@dataclass(slots=True)
class EraSummary:
    id: str
    label: str
    start_year: int | None
    end_year: int | None
    track_count: int
    album_count: int


def list_eras(db: Session) -> list[EraSummary]:
    year = era_year()
    bucket = case(
        (year.is_(None), literal(UNKNOWN)),
        (year < 1950, literal(BEFORE)),
        else_=func.concat(cast(year // 10 * 10, Integer), "s"),
    )
    rows = db.execute(
        select(bucket.label("era"), func.count(Track.id), func.count(func.distinct(Track.album_id)))
        .select_from(Track)
        .outerjoin(Album, Album.id == Track.album_id)
        .where(Track.available.is_(True))
        .group_by("era")
    ).all()
    out = []
    for era_id, tracks, albums in rows:
        bounds = parse_era(str(era_id))
        start, end = bounds if bounds else (None, None)
        out.append(EraSummary(str(era_id), era_label(str(era_id)), start, end, int(tracks), int(albums)))

    def order(e: EraSummary) -> tuple[int, int]:
        if e.id == BEFORE:
            return (0, 0)
        if e.id == UNKNOWN:
            return (2, 0)
        return (1, e.start_year or 0)

    return sorted(out, key=order)
