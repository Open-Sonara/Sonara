"""What a person keeps out of Time Machine (``timemachine_exclusions``, decisions §4, §10): tracks, artists, albums,
recordings (by recording key) and date ranges, applied at read time by every experience (``history.scope`` carries
them, so nothing is rebuilt when they change).

Owner: **BP** (personal). The foundation implements the read side (:func:`list_for`), which ``history.scope`` needs.
BP adds the API (create, list, delete), ``missing_ignored`` from Missing recordings, and the ``delete_data`` job.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import TimeMachineExclusion, Track, User
from sonara.services.timemachine import keys

__all__ = ["ExclusionSet", "list_for"]


@dataclass(frozen=True)
class ExclusionSet:
    """A person's exclusions, ready for readers. ``track_ids`` holds every excluded library track: excluded tracks,
    the tracks of excluded albums and the tracks credited to excluded artists (``statistics.credited_artists``), plus
    the tracks of excluded ``t:`` recording keys. ``recording_keys`` holds the excluded ``x:`` and ``s:`` keys (and the
    ``t:`` keys of ``track_ids``). ``ranges`` are inclusive local-day ranges."""

    track_ids: frozenset[uuid.UUID] = frozenset()
    external_ids: frozenset[uuid.UUID] = frozenset()
    snapshot_keys: frozenset[str] = frozenset()
    ranges: tuple[tuple[date, date], ...] = ()
    artist_ids: frozenset[uuid.UUID] = frozenset()
    album_ids: frozenset[uuid.UUID] = frozenset()
    count: int = 0
    _keys: frozenset[str] = field(default=frozenset(), repr=False)

    @property
    def empty(self) -> bool:
        return self.count == 0

    @property
    def recordings(self) -> bool:
        """Whether any recording-level exclusion (track, artist, album, recording) exists."""
        return bool(self.track_ids or self.external_ids or self.snapshot_keys)

    @property
    def recording_keys(self) -> frozenset[str]:
        return self._keys

    def excludes_key(self, key: str) -> bool:
        return key in self._keys

    def excludes_day(self, day: date) -> bool:
        return any(a <= day <= b for a, b in self.ranges)

    def covers(self, first: date, last: date) -> bool:
        """Whether the ranges exclude every day of ``first``…``last``."""
        cursor = first
        for a, b in sorted(self.ranges):
            if a > cursor:
                break
            if b >= cursor:
                cursor = date.fromordinal(b.toordinal() + 1)
            if cursor > last:
                return True
        return cursor > last

    def overlaps(self, first: date, last: date) -> bool:
        return any(a <= last and b >= first for a, b in self.ranges)


def list_for(db: Session, user: User | uuid.UUID) -> ExclusionSet:
    """The person's exclusions with artists and albums expanded to their tracks (read-only). ``missing_ignored``
    rows only keep a recording out of Missing recordings (BR), so they aren't here: its plays still count."""
    user_id = user.id if isinstance(user, User) else user
    rows = list(
        db.scalars(
            select(TimeMachineExclusion).where(
                TimeMachineExclusion.user_id == user_id, TimeMachineExclusion.reason != "missing_ignored"
            )
        )
    )
    if not rows:
        return ExclusionSet()
    tracks: set[uuid.UUID] = set()
    external: set[uuid.UUID] = set()
    snapshots: set[str] = set()
    artists: set[uuid.UUID] = set()
    albums: set[uuid.UUID] = set()
    ranges: list[tuple[date, date]] = []
    for row in rows:
        if row.kind == "range" and row.range_start is not None and row.range_end is not None:
            ranges.append((row.range_start, row.range_end))
        elif row.kind == "track" and row.ref_id is not None:
            tracks.add(row.ref_id)
        elif row.kind == "artist" and row.ref_id is not None:
            artists.add(row.ref_id)
        elif row.kind == "album" and row.ref_id is not None:
            albums.add(row.ref_id)
        elif row.kind == "recording" and row.ref_key:
            try:
                kind, _ = keys.parse(row.ref_key)
            except ValueError:
                continue
            if kind == "t":
                tracks.add(uuid.UUID(row.ref_key[2:]))
            elif kind == "x":
                external.add(uuid.UUID(row.ref_key[2:]))
            else:
                snapshots.add(row.ref_key)
    table = Track.__table__  # Core: restrictions never narrow what a person excludes
    if albums:
        tracks.update(db.scalars(select(table.c.id).where(table.c.album_id.in_(albums))))
    if artists:
        from sonara.services import statistics

        credited = statistics.credited_artists()
        tracks.update(
            db.scalars(select(credited.c.track_id).where(credited.c.artist_id.in_(artists)).distinct())
        )
    all_keys = {f"t:{t}" for t in tracks} | {f"x:{x}" for x in external} | snapshots
    return ExclusionSet(track_ids=frozenset(tracks), external_ids=frozenset(external),
                        snapshot_keys=frozenset(snapshots), ranges=tuple(sorted(ranges)),
                        artist_ids=frozenset(artists), album_ids=frozenset(albums), count=len(rows),
                        _keys=frozenset(all_keys))  # fmt: skip
