"""The listening history as a file: the ``sonara-history`` format, version 1 (``docs/API.md``, "The history file").

One play a line (JSON Lines), a row (CSV) or an entry of ``plays`` (JSON), the oldest first, with the fields of
:data:`FIELDS`. The format is stable: fields may be added, none changes its meaning or goes away within a version. Sonara
Migration reads it (``migrate/adapters/sonara_history.py``), here or on another server.

What isn't known is empty, never 0: ``played_ms`` of an import that didn't say how long. ``id`` is the play's identity,
``<server>:<play>``: the one it had where it was recorded, so a file that goes around comes back as the same plays.

It is written a month at a time (:func:`months`, :func:`write_month`), a thousand plays in memory at once, so that a history
of a million plays takes no more than a small one, and a job that has to stop goes on with the next month.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import batched
from operator import itemgetter
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.csv import csv_line, json_document, json_lines
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso
from sonara.models import (
    Album,
    Artist,
    Device,
    ListeningEvent,
    ListeningEventSource,
    MigrationSource,
    Track,
    TrackArtist,
)
from sonara.services import restrictions
from sonara.services.migrate import instance
from sonara.services.timemachine import history
from sonara.services.timemachine.history import EventRow, HistoryScope

__all__ = ["ADAPTER", "ARTIST_SEPARATOR", "FIELDS", "FORMAT", "VERSION", "Writer", "count", "months"]

FORMAT, VERSION = "sonara-history", 1
ADAPTER = "sonara_history"
ARTIST_SEPARATOR = "; "  # between the artists in a CSV file; JSON has a list
FIELDS = (
    "v", "id", "started_at", "ended_at", "time_precision", "local_date", "played_ms", "duration_ms", "counted", "completed",
    "skipped", "title", "artists", "album", "isrc", "musicbrainz_recording_id", "origin", "imported_with", "device", "client",
    "source", "offline", "continued_in", "hidden",
)  # fmt: skip
FORMATS = ("csv", "json", "jsonl")
_IN_ORDER = itemgetter(*FIELDS)
BATCH = 1000
MAX_TRACKS = 20_000  # names kept while writing
_ORIGINS = ("sonara_bundle", ADAPTER)  # sources whose event ids say where a play was recorded


def months(first: date, last: date) -> list[tuple[date, date]]:
    """The period in months, the first and the last as far as they're in it."""
    out, start = [], first
    while start <= last:
        following = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
        out.append((start, min(last, following - timedelta(days=1))))
        start = following
    return out


def count(db: Session, sc: HistoryScope, first: date, last: date, most: int) -> int:
    """How many plays there are, counted up to ``most``: whether they can be written while somebody waits."""
    lo, hi = history.event_bounds(first, last)
    stmt = text("SELECT count(*) FROM (SELECT 1 FROM listening_events WHERE user_id = :user AND started_at >= :lo "
                "AND started_at < :hi LIMIT :most) found")  # fmt: skip
    return int(db.scalar(stmt, {"user": sc.user_id, "lo": lo, "hi": hi, "most": most}) or 0)


@dataclass(slots=True)
class _Names:
    title: str
    artists: list[str]
    album: str | None
    isrc: str | None
    mbid: str | None


class Writer:
    """One file for one person. ``rows`` counts what was written (a job that goes on sets it). Use it inside
    ``scope.as_person``: what their account may not see has no name."""

    def __init__(self, db: Session, sc: HistoryScope, fmt: str, *, rows: int = 0) -> None:
        if fmt not in FORMATS:
            raise ValueError(f"a history isn't written as {fmt!r}")
        self.db, self.sc, self.fmt, self.rows = db, sc, fmt, rows
        self.instance = instance.instance_id(db)
        self.adapters = {row.id: row.adapter for row in db.execute(
            select(MigrationSource.id, MigrationSource.adapter).where(MigrationSource.owner_id == sc.user_id))}  # fmt: skip
        self.devices = {row.id: row.name for row in db.execute(
            select(Device.id, Device.name).where(Device.user_id == sc.user_id))}  # fmt: skip
        self._tracks: dict[uuid.UUID, _Names | None] = {}

    # --- text ---

    def head(self, period: dict[str, Any], exported_at: datetime) -> str:
        if self.fmt == "csv":
            return csv_line(FIELDS)
        if self.fmt == "jsonl":
            return ""
        whole = "".join(json_document({
            "format": FORMAT, "version": VERSION, "exported_at": utc_iso(exported_at), "instance": self.instance,
            "time_zone": self.sc.tz, "period": period,
        }, "plays", ()))  # fmt: skip
        return whole.removesuffix("]}")

    def tail(self) -> str:
        return "\n]}\n" if self.fmt == "json" else ""

    def month(self, first: date, last: date) -> Iterator[str]:
        """The plays of these days as text. Nothing may be committed while it is read."""
        for batch in batched(history.day_events(self.db, self.sc, first, last), BATCH):
            plays = list(self._plays(batch))
            if self.fmt == "csv":
                for play in plays:
                    play["artists"] = ARTIST_SEPARATOR.join(play["artists"] or ())
                lines = [csv_line(_IN_ORDER(play)) for play in plays]
            elif self.fmt == "jsonl":
                lines = list(json_lines(plays))
            else:
                lines = [f",\n{line.rstrip()}" for line in json_lines(plays)]
                if lines and not self.rows:
                    lines[0] = lines[0][1:]
            self.rows += len(plays)
            yield "".join(lines)

    # --- plays ---

    def _plays(self, batch: Sequence[EventRow]) -> Iterator[dict[str, Any]]:
        ids = [e.id for e in batch]
        self._look_up([e.track_id for e in batch if e.track_id is not None])
        event = ListeningEvent.__table__.c
        more = {row.id: row for row in self.db.execute(select(
            event.id, event.client, event.device_id, event.offline, event.source_kind, event.continued_by,
            event.migration_source_id, event.client_event_id, event.origin,
        ).where(in_values(event.id, ids)))}  # fmt: skip
        parts = self._parts([row.continued_by for row in more.values() if row.continued_by])
        origins = self._origins([i for i in ids if i in more and more[i].origin is not None])
        for e in batch:
            extra = more.get(e.id)
            if extra is None:
                continue  # it was deleted while this was being written
            names = self._tracks.get(e.track_id) if e.track_id is not None else None
            hidden = e.track_id is not None and names is None
            if names is None:
                named = [] if hidden or not e.artist_snapshot else [e.artist_snapshot]
                names = _Names(
                    "" if hidden else e.title_snapshot or "",
                    named,
                    None if hidden else e.album_snapshot,
                    None,
                    None,
                )
            following = parts.get(extra.continued_by) if extra.continued_by else None
            yield {
                "v": VERSION, "id": origins.get(e.id) or f"{self.instance}:{e.id}",
                "started_at": utc_iso(e.started_at), "ended_at": utc_iso(e.ended_at),
                "time_precision": e.time_precision, "local_date": e.local_day.isoformat(),
                "played_ms": e.played_ms if e.duration_known else None, "duration_ms": e.duration_ms,
                "counted": e.counted, "completed": e.completed, "skipped": e.skipped,
                "title": names.title or None, "artists": names.artists, "album": names.album, "isrc": names.isrc,
                "musicbrainz_recording_id": names.mbid, "origin": "import" if extra.origin is not None else "sonara",
                "imported_with": self.adapters.get(extra.migration_source_id),
                "device": e.device_label or self.devices.get(extra.device_id), "client": extra.client,
                "source": extra.source_kind or e.context_type, "offline": extra.offline,
                "continued_in": f"{self.instance}:{following}" if following else None, "hidden": hidden,
            }  # fmt: skip

    def _parts(self, client_ids: Sequence[str]) -> dict[str, uuid.UUID]:
        """The plays that went on with others, by the id their app gave them."""
        if not client_ids:
            return {}
        event = ListeningEvent.__table__.c
        stmt = select(event.client_event_id, event.id).where(
            event.user_id == self.sc.user_id, in_values(event.client_event_id, client_ids)
        )
        return {row[0]: row[1] for row in self.db.execute(stmt)}

    def _origins(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
        """The ids that plays had on the server they came from."""
        if not ids:
            return {}
        stmt = (
            select(ListeningEventSource.event_id, ListeningEventSource.source_event_id)
            .join(MigrationSource, MigrationSource.id == ListeningEventSource.source_id)
            .where(MigrationSource.adapter.in_(_ORIGINS), in_values(ListeningEventSource.event_id, ids))
            .order_by(ListeningEventSource.created_at, ListeningEventSource.id)
        )  # fmt: skip
        found: dict[uuid.UUID, str] = {}
        for event_id, source_event_id in self.db.execute(stmt):
            if ":" in source_event_id:
                found.setdefault(event_id, source_event_id)
        return found

    def _look_up(self, track_ids: Sequence[uuid.UUID]) -> None:
        """The names of these tracks as the library has them today (None: not visible to this person)."""
        if len(self._tracks) > MAX_TRACKS:
            self._tracks.clear()
        wanted = [i for i in dict.fromkeys(track_ids) if i not in self._tracks]
        if not wanted:
            return
        track, album = Track.__table__, Album.__table__
        stmt = (
            select(track.c.id, track.c.title, track.c.isrc, track.c.musicbrainz_recording_id, album.c.title.label("album"))
            .select_from(track.outerjoin(album, album.c.id == track.c.album_id)).where(in_values(track.c.id, wanted))
        )  # fmt: skip
        limits = restrictions.current(self.db)
        if limits is not None and limits.active:
            stmt = stmt.where(restrictions.track_clause(limits, track))
        self._tracks.update(dict.fromkeys(wanted))
        for row in self.db.execute(stmt):
            mbid = str(row.musicbrainz_recording_id) if row.musicbrainz_recording_id else None
            self._tracks[row.id] = _Names(row.title, [], row.album, row.isrc, mbid)
        credit, artist = TrackArtist.__table__, Artist.__table__
        credits = (
            select(credit.c.track_id, artist.c.name).join(artist, artist.c.id == credit.c.artist_id)
            .where(in_values(credit.c.track_id, wanted), credit.c.role.in_(("primary", "featured")))
            .order_by(credit.c.track_id, credit.c.role.desc(), credit.c.position, artist.c.name)
        )  # fmt: skip
        for track_id, name in self.db.execute(credits):
            found = self._tracks.get(track_id)
            if found is not None and name not in found.artists:
                found.artists.append(name)
