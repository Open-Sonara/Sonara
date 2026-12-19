"""Personal listening statistics and Sonara Wrapped, computed from the listener's own history.

Everything about a period is read through :class:`Reading`, which counts with ``timemachine/history.py``: the same reader,
rollups and definitions (``timemachine/counting.py``) as Time Machine, Rewind and Insights, so their numbers agree.

Definitions used throughout:
* **listening time** is the sum of ``played_ms`` of every listening event in the period, counted or not: an artist's
  or album's time includes recordings that were started and skipped;
* a **play** is an event that passed the play-counting rule (see :mod:`sonara.services.playback`); a play that went on
  on another device counts once;
* **tracks** are the different recordings played, those that aren't in the library included (``unmatched_tracks``);
  top lists, artists, albums and genres are of library recordings the person may see;
* days, hours and weekdays are in the person's saved time zone (``tz`` only counts for people who never saved one);
* equal values rank by the other measure (plays, then listening time, or the other way round), then by name;
* artists are the ones credited with the performance (:func:`credited_artists`), so a duet counts for both, a
  cover counts for whoever performed it and a nightcore edit for the original performers, never its editor;
* a composition's plays are the plays of every recording with a **confirmed** link to it (suggested links wait for
  review and don't count); a recording performing several compositions (a mashup, a medley) counts for each;
* imported listening history (Phase 38) counts like native plays unless the person's ``history.imported``
  preference leaves it out (:mod:`sonara.services.imported_history`; Time Machine's exclusions are Time Machine's
  own and don't apply here); plays whose recording isn't in the library count in totals but not in top lists; plays without a known
  duration add no listening time (:func:`coverage` says how many, with an estimate labelled as such); plays known
  only to the day are left out of hour-of-day buckets.
"""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import cached_property
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import ColumnElement, distinct, exists, func, select, union
from sqlalchemy.orm import Session, aliased, object_session

from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    ImportedPlayStatistic,
    ListeningEvent,
    RecordingArtistCredit,
    RecordingRelationship,
    RecordingVersionAssignment,
    RecordingVersionType,
    Track,
    TrackArtist,
    User,
)
from sonara.services import imported_history
from sonara.services.library.text import search_key
from sonara.services.timemachine import history as reader
from sonara.services.timemachine import keys, preferences
from sonara.services.timemachine.history import EntityCount, HistoryScope, RecordingRow

RANGES = {"7d": 7, "30d": 30, "90d": 90, "365d": 365}
ARTIST_ROLES = ("primary", "featured")
# Credits that name who performed a recording (a cover's performer is its cover artist).
PERFORMER_ROLES = ("performer", "cover_artist")
MAX_DAY_BUCKETS = 731
MIN_YEAR, MAX_YEAR = 1970, 2100  # imported history reaches back before Sonara existed (MD26)


@dataclass(frozen=True, slots=True)
class Period:
    key: str  # 7d | 30d | 90d | 365d | all | 2026 | 2026-11
    start: datetime | None  # inclusive, UTC; None for all time
    end: datetime  # exclusive, UTC
    tz: ZoneInfo
    first_day: date  # local
    last_day: date  # local, inclusive

    @property
    def days(self) -> int:
        return (self.last_day - self.first_day).days + 1

    def out(self) -> dict[str, Any]:
        return {"key": self.key, "start": self.start, "end": self.end, "first_day": self.first_day.isoformat(),
                "last_day": self.last_day.isoformat(), "days": self.days, "tz": self.tz.key}  # fmt: skip


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValidationFailed({"tz": ["unknown time zone"]}) from exc


def zone_for(db: Session, user: User, tz: str | None = None) -> ZoneInfo:
    """The time zone a person's days are in: the one they saved, else ``tz`` (what an app sends), else UTC. One zone per
    person, so every page agrees and the stored counts can be used. Raises ValidationFailed for an unknown ``tz``."""
    given = zone(tz)
    prefs = user.preferences
    if prefs is None or not prefs.timezone:
        return given
    return ZoneInfo(preferences.zone_name(db, user))


def _local_midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz)


def period(db: Session, user: User, *, range_: str = "30d", year: int | None = None, month: int | None = None,
           tz: str | None = None, now: datetime | None = None) -> Period:  # fmt: skip
    """Resolve ``range_`` (7d, 30d, 90d, 365d, all) or an explicit ``year`` [+ ``month``] in the person's time zone
    (:func:`zone_for`)."""
    zone_info = zone_for(db, user, tz)
    now = now or utcnow()
    today = now.astimezone(zone_info).date()
    if month is not None and year is None:
        raise ValidationFailed({"month": ["needs a year"]})
    if year is not None:
        if not MIN_YEAR <= year <= MAX_YEAR:
            raise ValidationFailed({"year": ["out of range"]})
        if month is None:
            first, after = date(year, 1, 1), date(year + 1, 1, 1)
            key = f"{year}"
        else:
            if not 1 <= month <= 12:
                raise ValidationFailed({"month": ["must be 1-12"]})
            first = date(year, month, 1)
            after = date(year + (month == 12), month % 12 + 1, 1)
            key = f"{year}-{month:02d}"
        last = min(after - timedelta(days=1), max(today, first))
        return Period(key, _local_midnight(first, zone_info).astimezone(ZoneInfo("UTC")),
                      _local_midnight(after, zone_info).astimezone(ZoneInfo("UTC")), zone_info, first, last)  # fmt: skip
    if range_ == "all":
        bounds = reader.first_last(db, scope(db, user, zone_info, now=now))
        first = bounds[0] if bounds is not None else today
        return Period("all", None, now + timedelta(minutes=5), zone_info, min(first, today), today)
    if range_ not in RANGES:
        raise ValidationFailed({"range": [f"must be one of {', '.join([*RANGES, 'all'])}"]})
    first = today - timedelta(days=RANGES[range_] - 1)
    return Period(range_, _local_midnight(first, zone_info).astimezone(ZoneInfo("UTC")),
                  now + timedelta(minutes=5), zone_info, first, today)  # fmt: skip


def _imported(user: User) -> list[ColumnElement[bool]]:
    """What the person's ``history.imported`` preference leaves out for the current use
    (``imported_history.current_scope``: statistics, or Rewind inside its entry points)."""
    db = object_session(user)
    if db is None:
        return []
    return imported_history.conditions(db, user, imported_history.current_scope())


def _ever(user: User) -> list[ColumnElement[bool]]:
    """The person's events of all time that count (the preference applied)."""
    return [ListeningEvent.user_id == user.id, *_imported(user)]


# --- who a play is credited to ----------------------------------------------------------------------------------


def credited_artists(scope: Any | None = None) -> Any:
    """``(track_id, artist_id)`` pairs: the artists a play of each track is credited to (the actual performance).

    1. The recording's own performer or cover-artist credits (from a person, the file or MusicBrainz), with its
       featured credits. Credits Sonara derived from a link (``origin = 'derived'``) don't count here: rule 2
       decides those, so they stop counting when the link is rejected.
    2. Otherwise, for a same-performance edit (nightcore, sped up, slowed, remaster…: every version type it has keeps
       the original performance) with a **confirmed** ``derived_from`` link: the primary and featured artists of the
       recording it was made from. Whoever the file credits instead (the edit's channel) is its editor, never a
       performer, so the editor isn't counted.
    3. Otherwise the track's primary and featured artists.

    ``scope`` (a select of track ids) limits the pairs to those tracks, so callers only pay for what they read.
    """
    credit, performer = RecordingArtistCredit, aliased(RecordingArtistCredit)
    performer_tracks = select(performer.track_id).where(
        performer.role.in_(PERFORMER_ROLES), performer.artist_id.isnot(None), performer.origin != "derived")  # fmt: skip
    explicit = select(credit.track_id.label("track_id"), credit.artist_id.label("artist_id")).where(
        credit.role.in_((*PERFORMER_ROLES, "featured")), credit.artist_id.isnot(None), credit.origin != "derived",
        credit.track_id.in_(performer_tracks))  # fmt: skip

    link = aliased(RecordingRelationship)
    assignment, kind = aliased(RecordingVersionAssignment), aliased(RecordingVersionType)

    def typed(same: bool) -> Any:
        return exists(select(assignment.track_id).join(kind, kind.slug == assignment.version_slug).where(
            assignment.track_id == link.track_id, assignment.status != "rejected",
            kind.same_performance.is_(same)))  # fmt: skip

    edit_links = (link.kind == "derived_from", link.status == "confirmed", typed(True), ~typed(False),
                  link.track_id.notin_(performer_tracks))  # fmt: skip
    edits = select(link.track_id).where(*edit_links)
    derived = (
        select(link.track_id.label("track_id"), TrackArtist.artist_id.label("artist_id"))
        .join(TrackArtist, TrackArtist.track_id == link.related_track_id)
        .where(*edit_links, TrackArtist.role.in_(ARTIST_ROLES))
    )
    own = select(TrackArtist.track_id.label("track_id"), TrackArtist.artist_id.label("artist_id")).where(
        TrackArtist.role.in_(ARTIST_ROLES), TrackArtist.track_id.notin_(performer_tracks),
        TrackArtist.track_id.notin_(edits))  # fmt: skip
    if scope is not None:
        explicit = explicit.where(credit.track_id.in_(scope))
        derived = derived.where(link.track_id.in_(scope))
        own = own.where(TrackArtist.track_id.in_(scope))
    return explicit.union_all(derived, own).subquery()


def artist_track_ids(artist_id: uuid.UUID) -> Any:
    """A select of the tracks whose plays are credited to ``artist_id`` (see :func:`credited_artists`)."""
    credited = credited_artists()
    return select(credited.c.track_id).where(credited.c.artist_id == artist_id)


def confirmed_compositions(db: Session, track_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    """The compositions each track has a confirmed ``recording_of`` link to (several for a mashup or medley)."""
    if not track_ids:
        return {}
    from sonara.core.sql import in_values

    out: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    rows = db.execute(select(RecordingRelationship.track_id, RecordingRelationship.composition_id).where(
        in_values(RecordingRelationship.track_id, list(track_ids)), RecordingRelationship.kind == "recording_of",
        RecordingRelationship.status == "confirmed").order_by(RecordingRelationship.track_id,
                                                              RecordingRelationship.confidence.desc()))  # fmt: skip
    for track_id, composition_id in rows:
        if composition_id is not None and composition_id not in out[track_id]:
            out[track_id].append(composition_id)
    return dict(out)


# What a day belongs to, for each kind of bucket but the hours
_BUCKETS: dict[str, Callable[[date], str]] = {
    "weekday": lambda d: str(d.isoweekday()),
    "day": lambda d: d.isoformat(),
    "month": lambda d: f"{d.year}-{d.month:02d}",
    "year": lambda d: str(d.year),
}


# --- reading a period -------------------------------------------------------------------------------------------


def scope(db: Session, user: User, tz: ZoneInfo, *, now: datetime | None = None) -> HistoryScope:
    """What the readers here see of the person's history: the imported history the current use may have
    (``imported_history.current_scope``: statistics, or Rewind inside its entry points), in the days of ``tz``."""
    found = reader.scope(db, user, now=now, imported=imported_history.current_scope())
    return reader.in_zone(found, tz.key, now=now)


@dataclass(frozen=True, slots=True)
class Edge:
    """The first or last play of a period. ``timed``: its time of day is known (an import may only know the day)."""

    track_id: uuid.UUID
    at: datetime
    day: date  # local
    timed: bool


class Reading:
    """One period of somebody's listening, for everything shown about it: what is needed of it is read once, through
    ``timemachine/history.py`` (rollups where months are counted, plays elsewhere), so a page's numbers agree with each
    other and with Time Machine's and Insights'. ``sc``: a scope to share between periods. :meth:`narrowed` gives the
    same period for some tracks only (an artist's, a genre's)."""

    def __init__(self, db: Session, user: User, p: Period, *, sc: HistoryScope | None = None) -> None:
        self.db, self.user, self.period = db, user, p
        self.sc = sc if sc is not None else scope(db, user, p.tz)
        self.first, self.last = p.first_day, p.last_day
        self.only: reader.Only | None = None

    def narrowed(self, track_ids: Collection[uuid.UUID]) -> Reading:
        """This period, for these tracks alone (of those the person may see)."""
        wanted = {t for t in track_ids if t in self.visible.tracks}
        part = Reading(self.db, self.user, self.period, sc=self.sc)
        part.only = reader.Only(keys=sorted(_key(t) for t in wanted))
        rows = [self.visible.tracks[t] for t in wanted]
        part.rows = rows
        part.visible = reader.VisibleRows({r.track_id: r for r in rows if r.track_id}, 0, 0)
        part.credits = [(t, a) for t, a in self.credits if t in wanted]
        part.album_of = {t: a for t, a in self.album_of.items() if t in wanted}
        return part

    # what was read

    @cached_property
    def _all_days(self) -> list[reader.DayTotals]:
        """Days of every source, those the person left out included (:func:`coverage` counts them)."""
        sc = replace(self.sc, sources=reader.SourceFilter())
        return reader.days(self.db, sc, self.first, self.last, only=self.only)

    @cached_property
    def days(self) -> dict[date, reader.Counts]:
        """The period's local days with listening."""
        out: dict[date, reader.Counts] = {}
        for d in self._all_days:
            if not self.sc.sources.allows(d.source_key):
                continue
            before = out.get(d.day)
            if before is None:  # most days have one source: its row is the day
                out[d.day] = d
            else:
                both = out[d.day] = reader.Counts()
                both.add(before.counts())
                both.add(d.counts())
        return out

    @cached_property
    def counts(self) -> reader.Counts:
        """The whole period."""
        out = reader.Counts()
        for d in self.days.values():
            out.add(d.counts())
        return out

    @cached_property
    def rows(self) -> list[RecordingRow]:
        """Every recording of the period, started or played, in the library or not (``brief``: without labels, time at the
        clock and the parts heard, which no page made of this shows)."""
        return reader.recordings(self.db, self.sc, self.first, self.last, played_only=False, only=self.only,
                                 brief=True)  # fmt: skip

    @cached_property
    def played(self) -> list[RecordingRow]:
        return [r for r in self.rows if r.plays > 0]

    @cached_property
    def visible(self) -> reader.VisibleRows:
        """The library recordings the person may see: lists and their counts are made of these."""
        return reader.visible_rows(self.db, self.sc, self.rows)

    @cached_property
    def credits(self) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """(track, artist) for each artist a play of the visible tracks counts for."""
        return reader.credited(self.db, list(self.visible.tracks))

    @cached_property
    def album_of(self) -> dict[uuid.UUID, uuid.UUID]:
        """The album of each visible track that has one."""
        return dict(_albums_of(self.db, Track.id, list(self.visible.tracks)))

    def genre_tracks(self, genre_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        """The visible tracks with one of these genres."""
        tracks = list(self.visible.tracks)
        if not tracks or not genre_ids:
            return set()
        table = Track.__table__
        effective = effective_genres(select(table.c.id).where(in_values(table.c.id, tracks)))
        return set(
            self.db.scalars(
                select(effective.c.track_id).where(in_values(effective.c.genre_id, list(genre_ids)))
            )
        )

    @cached_property
    def artists(self) -> reader.Ranked:
        return reader.artists(self.db, self.sc, self.first, self.last, limit=None, rows=self.visible,
                              credits=self.credits)  # fmt: skip

    @cached_property
    def albums(self) -> reader.Ranked:
        return reader.albums(self.db, self.sc, self.first, self.last, limit=None, rows=self.visible)

    @cached_property
    def genres(self) -> reader.Ranked:
        return reader.genres(self.db, self.sc, self.first, self.last, limit=None, rows=self.visible)

    @cached_property
    def hours(self) -> dict[int, reader.Counts]:
        """Plays and listening time by local hour of the day; plays known only to the day have none and are left out."""
        found = reader.hours(self.db, self.sc, self.first, self.last, by=("hour",), only=self.only,
                             names=("plays", "listened_ms"))  # fmt: skip
        return {g.by[0]: g for g in found if g.by[0] != reader.NO_HOUR}

    @cached_property
    def starts_at(self) -> datetime | None:
        """When the person's history begins (its first event of any kind). Of plays that are only left in sums the day is
        known."""
        at = self.db.scalar(select(func.min(ListeningEvent.started_at)).where(*_ever(self.user)))
        bounds = reader.first_last(self.db, self.sc) if self.sc.sealed_before is not None else None
        if bounds is None or (at is not None and at.astimezone(ZoneInfo(self.sc.tz)).date() <= bounds[0]):
            return at
        return datetime.combine(bounds[0], time.min, tzinfo=ZoneInfo(self.sc.tz)).astimezone(UTC)

    # answers

    def totals(self) -> dict[str, int]:
        c = self.counts
        return {"listening_ms": c.listened_ms, "plays": c.plays, "completed": c.completed, "skips": c.skipped,
                "tracks": len(self.played), "unmatched_tracks": sum(1 for r in self.played if r.track_id is None),
                "active_days": sum(1 for d in self.days.values() if d.plays > 0),
                "artists": self.artists.total, "albums": self.albums.total}  # fmt: skip

    def top_tracks(self, order: str = "plays", limit: int | None = 50) -> list[TrackStat]:
        if limit is not None and order != "skips" and "rows" not in self.__dict__:
            found = self._leading_tracks("listened" if order == "time" else "plays", limit)
            if found is not None:
                return [_track_stat(r) for r in found]
        tracks = self.visible.tracks.values()
        if order == "skips":
            found = sorted((r for r in tracks if r.skipped > 0),
                           key=lambda r: (-r.skipped, r.plays, -r.listened_ms, r.key))[:limit]  # fmt: skip
        elif order == "time":
            found = reader.in_order(
                self.db, (r for r in tracks if r.listened_ms > 0), "listened", limit=limit
            )
        else:
            found = reader.in_order(self.db, (r for r in tracks if r.plays > 0), limit=limit)
        return [_track_stat(r) for r in found]

    def _leading_tracks(self, order: Literal["plays", "listened"], limit: int) -> list[RecordingRow] | None:
        """The first ``limit`` tracks when nothing else is asked of the period: only the leading recordings are read, with
        some to spare for those not in the library or hidden. None when that wasn't enough."""
        wanted = limit * 2 + 20
        rows = reader.recordings(self.db, self.sc, self.first, self.last, order=order, limit=wanted, only=self.only,
                                 played_only=order == "plays", names=True, brief=True)  # fmt: skip
        shown = reader.visible_tracks(self.db, self.sc, [r.track_id for r in rows if r.track_id is not None])
        found = [r for r in rows if r.track_id in shown and (r.plays or r.listened_ms)]
        return found[:limit] if len(found) >= limit or len(rows) < wanted else None

    def top_artists(self, limit: int | None = 50) -> list[dict[str, Any]]:
        items = self.artists.items[:limit]
        found = _rows_by_id(self.db, Artist, [i.id for i in items])
        return [{"artist": found[i.id], "plays": i.plays, "listening_ms": i.listened_ms, "tracks": i.recordings}
                for i in items if i.id in found]  # fmt: skip

    def top_albums(self, limit: int | None = 50) -> list[dict[str, Any]]:
        items = self.albums.items[:limit]
        found = _rows_by_id(self.db, Album, [i.id for i in items])
        return [{"album": found[i.id], "plays": i.plays, "listening_ms": i.listened_ms}
                for i in items if i.id in found]  # fmt: skip

    def top_genres(self, limit: int | None = 50) -> dict[str, Any]:
        from sonara.models import Genre

        items = self.genres.items[:limit]
        found = _rows_by_id(self.db, Genre, [i.id for i in items])
        return {"items": [{"genre": found[i.id], "plays": i.plays, "listening_ms": i.listened_ms, "share": i.share}
                          for i in items if i.id in found],
                "genre_count": self.genres.total, "diversity": self.genres.diversity}  # fmt: skip

    def series(self, bucket: str) -> list[dict[str, Any]]:
        """Plays and listening time per hour of day, ISO weekday, day, month or year (zero-filled)."""
        p = self.period
        if bucket == "day" and p.days > MAX_DAY_BUCKETS:
            raise ValidationFailed({"bucket": ["too many days for daily buckets; use month"]})
        if bucket != "hour" and bucket not in _BUCKETS:
            raise ValidationFailed({"bucket": ["must be hour, weekday, day, month or year"]})
        found: dict[str, reader.Counts] = {}
        if bucket == "hour":
            found = {str(h): c for h, c in self.hours.items()}
            wanted = [str(h) for h in range(24)]
        else:
            for day, counts in self.days.items():
                found.setdefault(_BUCKETS[bucket](day), reader.Counts()).add(counts.counts())
            if bucket == "weekday":
                wanted = [str(d) for d in range(1, 8)]
            elif bucket == "day":
                wanted = [(p.first_day + timedelta(days=i)).isoformat() for i in range(p.days)]
            elif bucket == "month":
                wanted = [f"{m.year}-{m.month:02d}" for m in reader.months_between(p.first_day, p.last_day)]
            else:
                wanted = [str(y) for y in range(p.first_day.year, p.last_day.year + 1)]
        none = reader.Counts()
        return [{"key": k, "plays": found.get(k, none).plays, "listening_ms": found.get(k, none).listened_ms}
                for k in wanted]  # fmt: skip

    def busiest_day(self) -> dict[str, Any] | None:
        day = reader.busiest(self.days)
        if day is None:
            return None
        return {
            "key": day.isoformat(),
            "plays": self.days[day].plays,
            "listening_ms": self.days[day].listened_ms,
        }

    def streaks(self) -> dict[str, Any]:
        inside = reader.streaks_of((d for d, c in self.days.items() if c.plays > 0), self.sc.today)
        bounds = reader.first_last(self.db, self.sc)
        everything = bounds is not None and self.first <= bounds[0] and self.last >= self.sc.today
        ever = inside if everything else reader.streaks(self.db, self.sc, only=self.only)
        return {"longest_streak": _streak(inside.longest, inside.longest_start, inside.longest_end),
                "current_streak": _streak(ever.current, ever.current_start, ever.current_end)}  # fmt: skip

    @cached_property
    def known_before(self) -> set[uuid.UUID]:
        """The period's tracks that were played before it too."""
        tracks = {r.key: t for t, r in self.visible.tracks.items() if r.plays > 0}
        return {tracks[k] for k in reader.played_before(self.db, self.sc, list(tracks), self.first)}

    def _first_known(self, owners: Iterable[tuple[uuid.UUID, uuid.UUID]], played: Iterable[EntityCount],
                     tracks_of: Callable[[set[uuid.UUID]], Iterable[tuple[uuid.UUID, uuid.UUID]]]
                     ) -> list[EntityCount]:  # fmt: skip
        """Those of ``played`` (artists or albums) none of whose recordings was played before the period. ``owners``:
        (track, artist or album) of the period's tracks; ``tracks_of`` finds all their tracks."""
        heard = {owner for track, owner in owners if track in self.known_before}
        fresh = {e.id: e for e in played if e.id not in heard}
        if fresh:
            bounds = reader.first_last(self.db, self.sc)
            if bounds is not None and bounds[0] < self.first:  # else nothing at all was played before it
                others: dict[str, list[uuid.UUID]] = defaultdict(list)
                for track, owner in tracks_of(set(fresh)):
                    others[_key(track)].append(owner)
                for key in reader.played_before(self.db, self.sc, list(others), self.first):
                    for owner in others[key]:
                        fresh.pop(owner, None)
        return list(fresh.values())

    def first_known_play(self, artist_id: uuid.UUID) -> tuple[uuid.UUID, date] | None:
        """The first play of an artist the person's history knows, whenever it was: the track and its day."""
        tracks = {_key(t): t for t, _ in tracks_of_artists(self.db, {artist_id})}
        shown = reader.visible_tracks(self.db, self.sc, list(tracks.values()))
        rows = reader.recording_totals(self.db, self.sc, [k for k, t in tracks.items() if t in shown])
        found = min(((r.first_at, k) for k, r in rows.items() if r.first_at is not None), default=None)
        if found is None:
            return None
        return tracks[found[1]], reader.first_days(self.db, self.sc, [found[1]])[found[1]]

    @cached_property
    def new_artists(self) -> list[EntityCount]:
        """Artists whose first known play is in the period: no recording credited to them was played on an earlier
        day, going by the days of plays known only to the day too."""
        return self._first_known(
            self.credits, self.artists.items, lambda ids: tracks_of_artists(self.db, ids)
        )

    @cached_property
    def new_albums(self) -> list[EntityCount]:
        """Albums whose first known play is in the period."""
        return self._first_known(self.album_of.items(), self.albums.items,
                                 lambda ids: _albums_of(self.db, Track.album_id, list(ids)))  # fmt: skip

    def repeats(self, limit: int = 1) -> list[reader.DayRepeat]:
        """The visible tracks played most often in a single day (twice or more), with the day."""
        spare = 20 if self.sc.restrictions.active else 0  # some may be of recordings the person may not see
        found = reader.most_in_a_day(self.db, self.sc, self.first, self.last, limit=limit + spare,
                                     keys=list(self.only.keys) if self.only and self.only.keys is not None else None)  # fmt: skip
        shown = {r.key for r in self.visible.tracks.values()}
        return [d for d in found if d.key in shown][:limit]

    def discoveries(self, limit: int | None = 50) -> list[dict[str, Any]]:
        """The new artists, the latest first, with their plays in the period."""
        found = _rows_by_id(self.db, Artist, [e.id for e in self.new_artists])
        items = [
            (e.first_at, found[e.id], e.plays)
            for e in self.new_artists
            if e.id in found and e.first_at is not None
        ]
        items.sort(key=lambda i: (-i[0].timestamp(), search_key(i[1].name), str(i[1].id)))
        return [{"artist": a, "first_played_at": at, "plays": plays} for at, a, plays in items[:limit]]

    def edge(self, *, last: bool = False) -> Edge | None:
        """The first (last) play of the period whose track is in the library."""
        found = [(at, str(t), t) for t, r in self.visible.tracks.items()
                 if (at := r.last_at if last else r.first_at) is not None]  # fmt: skip
        if not found:
            return None
        at, _, track = max(found) if last else min(found)
        day_only = self.db.scalar(select(ListeningEvent.time_precision == "day").where(
            ListeningEvent.user_id == self.user.id, ListeningEvent.track_id == track, ListeningEvent.started_at == at,
            ListeningEvent.counted.is_(True)).limit(1))  # fmt: skip
        if (
            day_only is None
        ):  # the play is only left in sums: midnight stands for a day whose hour isn't known
            utc, local = at.astimezone(UTC).time(), at.astimezone(ZoneInfo(self.sc.tz)).time()
            day = reader.local_day(at, "day" if utc == time.min else None, self.sc.tz)
            return Edge(track, at, day, timed=time.min not in (utc, local))
        day = reader.local_day(at, "day" if day_only else None, self.sc.tz)
        return Edge(track, at, day, timed=not day_only)

    def coverage(self) -> dict[str, Any]:
        """How complete the period's numbers are: see :func:`coverage`."""
        prefs = imported_history.get(self.db, self.user)
        kind = imported_history.current_scope()
        native = imported = excluded = 0
        for d in self._all_days:
            if d.source_key == keys.NATIVE:
                native += d.events
            elif self.sc.sources.allows(d.source_key):
                imported += d.events
            else:
                excluded += d.events
        c = self.counts
        starts = self.starts_at
        aggregates = _aggregate_coverage(self.db, self.user, prefs, kind)
        bounds = reader.first_last(self.db, self.sc) if self.period.start is not None else None
        notes: list[str] = []
        if bounds is not None and bounds[0] > self.first:
            notes.append("starts_mid_period")  # the person's history begins after this period began
        if c.unknown_duration:
            notes.append("unknown_durations")
        if aggregates and aggregates["counted"] and aggregates["plays"]:
            notes.append("undated_plays")
        if c.day_precision:
            notes.append("day_precision")
        if excluded or (aggregates and not aggregates["counted"]):
            notes.append("imported_excluded")
        return {
            "native_events": native,
            "imported_events": imported,
            "excluded_events": excluded,
            "unknown_duration_events": c.unknown_duration,
            "unknown_duration_plays": c.unknown_plays,
            "day_precision_events": c.day_precision,
            "unmatched_events": c.unmatched,
            "estimated_listening_ms": c.listened_ms + c.estimate_ms if c.estimate_ms else None,
            "imported_aggregates": aggregates,
            "history_starts_at": starts,
            "imported_included": prefs.includes(kind),
            "incomplete": any(
                n in notes for n in ("starts_mid_period", "unknown_durations", "undated_plays")
            ),
            "notes": notes,
        }


def _key(track_id: uuid.UUID) -> str:
    return keys.recording_key(track_id, None, None, None)


def _albums_of(db: Session, column: Any, ids: Sequence[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(track, album) of tracks found by ``column`` (their id, or their album's)."""
    if not ids:
        return []
    table = Track.__table__
    stmt = select(table.c.id, table.c.album_id).where(
        in_values(table.c[column.key], ids), table.c.album_id.isnot(None)
    )
    return [(track, album) for track, album in db.execute(stmt)]


def _rows_by_id(db: Session, model: Any, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Any]:
    return {r.id: r for r in db.scalars(select(model).where(in_values(model.id, list(ids))))} if ids else {}


def tracks_of_artists(db: Session, artist_ids: Collection[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(track, artist) for every track of the library whose plays count for one of these artists
    (:func:`credited_artists`)."""
    if not artist_ids:
        return []
    ids = list(artist_ids)
    link = aliased(RecordingRelationship)
    # whatever names them, or was made from a recording that does: the rules then decide who it counts for
    named = union(
        select(TrackArtist.track_id).where(in_values(TrackArtist.artist_id, ids)),
        select(RecordingArtistCredit.track_id).where(in_values(RecordingArtistCredit.artist_id, ids)),
        select(link.track_id).join(TrackArtist, TrackArtist.track_id == link.related_track_id).where(
            link.kind == "derived_from", link.status == "confirmed", in_values(TrackArtist.artist_id, ids)),
    ).subquery()  # fmt: skip
    credited = credited_artists(select(named.c.track_id))
    found = db.execute(select(credited.c.track_id, credited.c.artist_id)
                       .where(in_values(credited.c.artist_id, ids)).distinct())  # fmt: skip
    return [(t, a) for t, a in found]


# --- building blocks ---------------------------------------------------------------------------------------------


def totals(db: Session, user: User, p: Period) -> dict[str, int]:
    """``listening_ms``, ``plays``, ``completed``, ``skips``, ``tracks`` (different recordings played;
    ``unmatched_tracks`` of them aren't in the library), ``active_days``, and the ``artists`` and ``albums`` played."""
    return Reading(db, user, p).totals()


@dataclass(frozen=True, slots=True)
class TrackStat:
    track_id: uuid.UUID
    plays: int
    listening_ms: int
    skips: int
    last_played_at: datetime | None


def _track_stat(r: RecordingRow) -> TrackStat:
    assert r.track_id is not None
    return TrackStat(r.track_id, r.plays, r.listened_ms, r.skipped, r.last_at)


def per_track(db: Session, user: User, p: Period) -> list[TrackStat]:
    return [_track_stat(r) for r in Reading(db, user, p).visible.tracks.values()]


def top_tracks(
    db: Session, user: User, p: Period, *, order: str = "plays", limit: int = 50
) -> list[TrackStat]:
    """Library tracks by ``plays`` (then listening time), ``time`` (then plays) or ``skips``; ties by title."""
    return Reading(db, user, p).top_tracks(order, limit)


def top_artists(db: Session, user: User, p: Period, *, limit: int = 50) -> list[dict[str, Any]]:
    """Artists by plays, then listening time (time with their recordings, those that were skipped included), then
    name; a duet counts for both."""
    return Reading(db, user, p).top_artists(limit)


def top_albums(db: Session, user: User, p: Period, *, limit: int = 50) -> list[dict[str, Any]]:
    return Reading(db, user, p).top_albums(limit)


def effective_genres(scope: Any) -> Any:
    """``(track_id, genre_id)`` pairs: each track's effective genres (the person's choice when there is one,
    otherwise every automatic source), for the tracks in ``scope`` (a select of track ids)."""
    from sonara.models import TrackGenre
    from sonara.services.metadata.genres import USER_SOURCE

    chosen = aliased(TrackGenre)
    override = (
        select(chosen.track_id)
        .where(chosen.track_id == TrackGenre.track_id, chosen.source == USER_SOURCE)
        .exists()
    )
    return (
        select(TrackGenre.track_id.label("track_id"), TrackGenre.genre_id.label("genre_id"))
        .where(TrackGenre.track_id.in_(scope), (TrackGenre.source == USER_SOURCE) | ~override)
        .distinct()
        .subquery()
    )


def genres(db: Session, user: User, p: Period, *, limit: int = 50) -> dict[str, Any]:
    """Top genres (a track counts for each of its effective genres: shares are of those counts together) and genre
    diversity."""
    return Reading(db, user, p).top_genres(limit)


def diversity(counts: Sequence[int]) -> float | None:
    """Normalized Shannon entropy of play counts: 0 = one genre only, 1 = perfectly even across genres."""
    values = [c for c in counts if c > 0]
    if not values:
        return None
    if len(values) == 1:
        return 0.0
    total = sum(values)
    entropy = -sum((c / total) * math.log(c / total) for c in values)
    return round(entropy / math.log(len(values)), 4)


def history(db: Session, user: User, p: Period, bucket: str) -> list[dict[str, Any]]:
    """Plays and listening time per hour of day, ISO weekday, day, month or year (zero-filled). A play known only to
    the day has no hour (imported from a daily history)."""
    return Reading(db, user, p).series(bucket)


def busiest_day(db: Session, user: User, p: Period) -> dict[str, Any] | None:
    """The local day with the most listening time (then plays; the earliest on a tie), for a period of any
    length. None without any listening."""
    return Reading(db, user, p).busiest_day()


def _streak(days: int, start: date | None, end: date | None) -> dict[str, Any]:
    return {
        "days": days,
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
    }


def streaks(db: Session, user: User, p: Period) -> dict[str, Any]:
    """The longest run of consecutive listening days in the period (the first of equally long ones), and the current
    run (all time), which is still alive if it ended yesterday."""
    return Reading(db, user, p).streaks()


def discoveries(db: Session, user: User, p: Period, *, limit: int = 50) -> list[dict[str, Any]]:
    """Artists first played (ever) during the period, newest first, with their plays in the period."""
    return Reading(db, user, p).discoveries(limit)


def new_artist_count(db: Session, user: User, p: Period) -> int:
    return len(Reading(db, user, p).new_artists)


def _peak(series: list[dict[str, Any]]) -> str | None:
    best = max(series, key=lambda b: (b["listening_ms"], b["plays"]), default=None)
    return best["key"] if best and best["listening_ms"] > 0 else None


# --- views -------------------------------------------------------------------------------------------------------


def overview(db: Session, user: User, p: Period) -> dict[str, Any]:
    r = Reading(db, user, p)
    t = r.totals()
    g = r.top_genres(1)
    return {
        "period": p.out(),
        **t,
        "daily_average_ms": t["listening_ms"] // max(p.days, 1),  # all its days up to today, silent ones too
        **r.streaks(),
        "top_hour": int(h) if (h := _peak(r.series("hour"))) is not None else None,
        "genre_count": g["genre_count"],
        "genre_diversity": g["diversity"],
        "new_artists": len(r.new_artists),
        "first_played_at": r.starts_at,
        "history_enabled": user.history_enabled,
        "coverage": r.coverage(),
    }


def wrapped(db: Session, user: User, p: Period) -> dict[str, Any]:
    """A summary of a year or month: totals, top five of everything, habits and highlights. While it is running,
    ``previous_listening_ms`` is the same part of the year or month before (:func:`same_part`)."""
    r = Reading(db, user, p)
    t = r.totals()
    g = r.top_genres(5)
    first_play = r.edge()
    previous = _previous(p)
    before = Reading(db, user, same_part(p, previous, r.sc.today), sc=r.sc) if previous is not None else None
    return {
        "period": p.out(),
        "available": t["plays"] > 0,
        **t,
        "minutes": t["listening_ms"] // 60_000,
        "new_artists": len(r.new_artists),
        "top_tracks": r.top_tracks(limit=5),
        "top_artists": r.top_artists(5),
        "top_albums": r.top_albums(5),
        "top_genres": g["items"],
        "genre_count": g["genre_count"],
        "genre_diversity": g["diversity"],
        "top_hour": int(h) if (h := _peak(r.series("hour"))) is not None else None,
        "top_weekday": int(w) if (w := _peak(r.series("weekday"))) is not None else None,
        "busiest_day": r.busiest_day(),
        "longest_streak": r.streaks()["longest_streak"],
        "first_play": {"track_id": first_play.track_id, "played_at": first_play.at} if first_play else None,
        "months": r.series("month") if len(p.key) == 4 else [],
        "previous_listening_ms": before.counts.listened_ms if before is not None else None,
        "coverage": r.coverage(),
    }


def days_period(key: str, first: date, last: date, tz: ZoneInfo) -> Period:
    """The local days ``first`` to ``last`` (inclusive)."""
    utc = ZoneInfo("UTC")
    return Period(key, _local_midnight(first, tz).astimezone(utc),
                  _local_midnight(last + timedelta(days=1), tz).astimezone(utc), tz, first, last)  # fmt: skip


def _previous(p: Period) -> Period | None:
    if len(p.key) == 4:
        year = int(p.key) - 1
        return days_period("previous", date(year, 1, 1), date(year, 12, 31), p.tz)
    if len(p.key) == 7:
        before = date(int(p.key[:4]), int(p.key[5:]), 1) - timedelta(days=1)
        return days_period("previous", before.replace(day=1), before, p.tz)
    return None


def same_part(p: Period, previous: Period, today: date) -> Period:
    """``previous`` up to the day that corresponds to today, while ``p`` is still running (a year in June is compared
    with January to June of the year before); all of it once ``p`` is over."""
    ends = p.end.astimezone(p.tz).date() - timedelta(days=1)
    if p.start is None or ends <= today:
        return previous
    if (p.first_day.month, p.first_day.day) == (previous.first_day.month, previous.first_day.day):
        month = reader.month_end(
            date(today.year - p.first_day.year + previous.first_day.year, today.month, 1)
        )
        last = min(
            month, month.replace(day=min(today.day, month.day))
        )  # the same date (28 February for the 29th)
    else:
        last = previous.first_day + (today - p.first_day)
    return days_period(previous.key, previous.first_day, min(last, previous.last_day), p.tz)


def wrapped_periods(db: Session, user: User, tz: str | None) -> list[dict[str, Any]]:
    """Years and months that have plays, newest first."""
    sc = scope(db, user, zone_for(db, user, tz))
    bounds = reader.first_last(db, sc)
    years: dict[int, dict[int, int]] = defaultdict(dict)
    for month, counts in (reader.months(db, sc, *bounds) if bounds is not None else {}).items():
        if counts.plays > 0:
            years[month.year][month.month] = counts.plays
    return [{"year": year, "plays": sum(months.values()),
             "months": [{"month": mo, "plays": months[mo]} for mo in sorted(months, reverse=True)]}
            for year, months in sorted(years.items(), reverse=True)]  # fmt: skip


# --- coverage (Phase 38): what the numbers are made of ------------------------------------------------------------

COVERAGE_NOTES = (
    "starts_mid_period",
    "unknown_durations",
    "undated_plays",
    "day_precision",
    "imported_excluded",
)


def coverage(db: Session, user: User, p: Period) -> dict[str, Any]:
    """How complete a period's numbers are (spec §54.24): native and imported events, imported events the
    preference leaves out, events without a known duration (they count as plays but add no listening time; an
    estimate from the tracks' lengths is given separately, labelled), events known only to the day, unmatched
    events (in totals, not in top lists), imported play counts (totals without dates: never in a period's numbers),
    when the person's history starts, and ``incomplete`` with the reasons (``notes``, see
    :data:`COVERAGE_NOTES`)."""
    return Reading(db, user, p).coverage()


def _aggregate_coverage(db: Session, user: User, prefs: imported_history.ImportedHistoryPreferences,
                        scope: imported_history.Scope) -> dict[str, Any] | None:  # fmt: skip
    """Imported play counts (``imported_play_statistics``): plays, tracks and sources, and whether they count here
    (they're in per-track totals; a period's numbers never include them: they have no dates)."""
    conds = [ImportedPlayStatistic.user_id == user.id]
    row = db.execute(select(func.coalesce(func.sum(ImportedPlayStatistic.play_count), 0), func.count(),
                            func.count(distinct(ImportedPlayStatistic.source_id))).where(*conds)).one()  # fmt: skip
    if not row[1]:
        return None
    excluded = list(prefs.excluded_source_ids)
    counted = prefs.includes(scope)
    if counted and excluded:
        row = db.execute(select(func.coalesce(func.sum(ImportedPlayStatistic.play_count), 0), func.count(),
                                func.count(distinct(ImportedPlayStatistic.source_id)))
                         .where(*conds, ImportedPlayStatistic.source_id.notin_(excluded))).one()  # fmt: skip
    return {"plays": int(row[0]), "tracks": int(row[1]), "sources": int(row[2]), "counted": counted}
