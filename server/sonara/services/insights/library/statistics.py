"""What the library holds (spec 58.21): recordings, songs, artists, albums, files, what is incomplete and what is there
twice. Plays have nothing to do with it (``utilization.py``).

:func:`count` reads with the session's restrictions, so the daily job counts the whole library and a restricted person
gets their part of it. Numbers that only exist for the whole library (stored album completeness, groups of duplicates)
are None for them, never the whole library's.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from sonara.models import (
    AudioFile,
    DuplicateGroup,
    DuplicateMember,
    RecordingRelationship,
    Track,
    TrackGenre,
    VirtualTrack,
)
from sonara.services import restrictions
from sonara.services.insights import registry
from sonara.services.insights.library import twins
from sonara.services.insights.library.checks import Reader
from sonara.services.insights.registry import Definition

__all__ = ["ADDED_DAYS", "count"]

ADDED_DAYS = (7, 30, 365)

registry.define(
    Definition("library_tracks", "Tracks", "count",
               "The tracks of the library that can be played. A track whose files are all missing doesn't count.",
               group="library"),
    Definition("different_recordings", "Different recordings", "count",
               "Tracks without the extra copies: of several tracks with the same file contents or fingerprint, one counts.",
               "Fingerprints. Copies of files without one aren't known.", group="library"),
    Definition("works", "Songs", "count",
               "Different compositions the library's tracks are known to perform. A cover and its original are one song.",
               "A confirmed link between the track and its song.", group="library"),
    Definition("library_size", "Size", "bytes", "The size of all files that are there, also of second files of a track.",
               group="library"),
    Definition("still_here", "Tracks still here", "count",
               "Today's tracks by the day they were added. Tracks that were removed since aren't in it, so it can be less "
               "than the library had then.", group="library"),
)  # fmt: skip


def count(reader: Reader) -> dict[str, Any]:
    db = reader.db
    current = restrictions.current(db)
    restricted = current is not None and current.active
    tracks = _tracks(reader)
    copies = _copies(db)
    found: dict[str, Any] = {
        **tracks,
        "files": _files(db),
        "different": tracks["tracks"] - copies,
        "copies": copies,
        "works": _works(db),
        "genres": int(db.scalar(select(func.count(distinct(TrackGenre.genre_id)))
                                .join(Track, Track.id == TrackGenre.track_id).where(Track.available.is_(True))) or 0),
        "album_completeness": None,
        "duplicate_groups": None,
    }  # fmt: skip
    if not restricted:
        from sonara.services.collections import completeness
        from sonara.services.library import duplicates

        tiers = duplicates.tier_counts(db, status="open")
        found["album_completeness"] = completeness.album_totals(db)
        found["duplicate_groups"] = {"files": tiers["1"] + tiers["2"], "possible": tiers["3"]}
    return found


def _tracks(reader: Reader) -> dict[str, Any]:
    from sonara.services.library import browse

    db = reader.db
    totals = asdict(browse.library_stats(db))
    added = [func.count().filter(Track.added_at >= reader.since(days)) for days in ADDED_DAYS]
    timed, *recent = db.execute(select(func.count(Track.duration_ms), *added).select_from(Track)
                                .where(Track.available.is_(True))).one()  # fmt: skip
    # each in a statement of its own: as a condition of a sum they would be looked up track by track
    parts, fingerprinted = (
        db.scalar(select(func.count(Track.id)).where(Track.available.is_(True), there)) or 0
        for there in (
            select(VirtualTrack.track_id).where(VirtualTrack.track_id == Track.id).exists(),
            _fingerprinted(),
        )
    )
    return {"tracks": totals["tracks"], "albums": totals["albums"], "artists": totals["artists"],
            "duration_ms": totals["duration_ms"], "timed": int(timed), "compilation_parts": int(parts), "fingerprinted": int(fingerprinted),
            "added": {str(days): int(n) for days, n in zip(ADDED_DAYS, recent, strict=True)}}  # fmt: skip


def _fingerprinted() -> Any:
    from sonara.services.analysis import service

    return service.fingerprinted()


def _files(db: Session) -> dict[str, int]:
    """Files, not tracks. A restricted person's are those of the tracks they may see (``library_stats`` counts them
    all)."""
    from sonara.services.quality.analysis import seen_files

    present = AudioFile.status == "present"
    files, size, missing, unreadable = db.execute(seen_files(db, select(
        func.count().filter(present), func.coalesce(func.sum(AudioFile.size_bytes).filter(present), 0),
        func.count().filter(AudioFile.status == "missing"), func.count().filter(AudioFile.status == "unreadable"),
    ).select_from(AudioFile))).one()  # fmt: skip
    return {"count": int(files), "bytes": int(size), "missing": int(missing), "unreadable": int(unreadable)}


def _copies(db: Session) -> int:
    """Tracks beyond the first in each group of the same recording (identical files or fingerprints)."""
    member, group = DuplicateMember, DuplicateGroup
    rows = db.execute(
        select(member.group_id, member.track_id)
        .join(group, group.id == member.group_id)
        .join(Track, Track.id == member.track_id)
        .where(group.status == "open", group.tier <= 2, Track.available.is_(True))
    ).all()
    first: dict[Any, Any] = {}
    same = twins.components((first.setdefault(of, track), track) for of, track in rows)
    return len(same) - len(set(same.values()))


def _works(db: Session) -> dict[str, int]:
    link = RecordingRelationship
    known = (
        select(link.track_id, link.composition_id)
        .join(Track, Track.id == link.track_id)
        .where(link.kind == "recording_of", link.status == "confirmed", Track.available.is_(True))
        .subquery()
    )
    works, tracks = db.execute(
        select(func.count(distinct(known.c.composition_id)), func.count(distinct(known.c.track_id))).select_from(known)
    ).one()  # fmt: skip
    total = db.scalar(select(func.count(Track.id)).where(Track.available.is_(True))) or 0
    return {"count": int(works), "tracks": int(tracks), "without": int(total) - int(tracks)}
