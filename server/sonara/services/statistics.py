"""Personal listening statistics and Sonara Wrapped, computed from the listener's own history.

Definitions used throughout:
* **listening time** is the sum of ``played_ms`` of every listening event in the period, counted or not;
* a **play** is an event that passed the play-counting rule (see :mod:`sonara.services.playback`);
* days, hours and weekdays are in the listener's time zone (``tz``, an IANA name; UTC by default);
* artists are the ones credited with the performance (:func:`credited_artists`), so a duet counts for both, a
  cover counts for whoever performed it and a nightcore edit for the original performers, never its editor;
* a composition's plays are the plays of every recording with a **confirmed** link to it (suggested links wait for
  review and don't count); a recording performing several compositions (a mashup, a medley) counts for each;
* imported listening history (Phase 38) counts like native plays unless the person's ``history.imported``
  preference leaves it out (:mod:`sonara.services.imported_history`, applied in :func:`_where` and every query
  here); plays whose recording isn't in the library count in totals but not in top lists; plays without a known
  duration add no listening time (:func:`coverage` says how many, with an estimate labelled as such); plays known
  only to the day are left out of hour-of-day buckets.
"""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import (
    ColumnElement,
    Date,
    and_,
    case,
    cast,
    distinct,
    exists,
    extract,
    false,
    func,
    not_,
    or_,
    select,
    true,
)
from sqlalchemy.orm import Session, aliased, object_session

from sonara.core.errors import ValidationFailed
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
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationFailed({"tz": ["unknown time zone"]}) from exc


def _local_midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz)


def period(db: Session, user: User, *, range_: str = "30d", year: int | None = None, month: int | None = None,
           tz: str | None = None, now: datetime | None = None) -> Period:  # fmt: skip
    """Resolve ``range_`` (7d, 30d, 90d, 365d, all) or an explicit ``year`` [+ ``month``] in ``tz``."""
    zone_info = zone(tz)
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
        first_at = db.scalar(select(func.min(ListeningEvent.started_at)).where(*_ever(user)))
        first = first_at.astimezone(zone_info).date() if first_at else today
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


def _where(user: User, p: Period) -> list[ColumnElement[bool]]:
    """The period's events. Events known only to the day (stored at midnight UTC of their date) belong to the period
    holding that date, wherever the person lives (Phase 41, TD5), not to the one holding the UTC instant."""
    utc = ZoneInfo("UTC")
    precise = [ListeningEvent.started_at < p.end]
    by_date = [ListeningEvent.started_at < _local_midnight(p.last_day + timedelta(days=1), utc)]
    if p.start is not None:
        precise.append(ListeningEvent.started_at >= p.start)
        by_date.append(ListeningEvent.started_at >= _local_midnight(p.first_day, utc))
    return [*_ever(user), or_(
        and_(ListeningEvent.time_precision.is_distinct_from("day"), *precise),
        and_(ListeningEvent.time_precision == "day", *by_date),
    )]  # fmt: skip


def local_time(tz: str) -> Any:
    """An event's local wall-clock time in ``tz`` (an IANA name). Events known only to the day
    (``time_precision = 'day'``) keep their stored calendar date (midnight UTC) and are never shifted into another
    day (Phase 41, TD5): their hour means nothing and hour buckets leave them out."""
    return case(
        (ListeningEvent.time_precision == "day", func.timezone("UTC", ListeningEvent.started_at)),
        else_=func.timezone(tz, ListeningEvent.started_at),
    )


def _local(p: Period) -> Any:
    return local_time(p.tz.key)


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


def _played(user: User, p: Period | None = None) -> Any:
    """A select of the track ids of the user's listening events (in ``p``, or ever)."""
    conds = _where(user, p) if p is not None else _ever(user)
    return select(ListeningEvent.track_id).where(*conds, ListeningEvent.track_id.isnot(None))


# --- building blocks ---------------------------------------------------------------------------------------------


def totals(db: Session, user: User, p: Period) -> dict[str, int]:
    counted = ListeningEvent.counted.is_(True)
    row = db.execute(
        select(
            func.coalesce(func.sum(ListeningEvent.played_ms), 0),
            func.count().filter(counted),
            func.count().filter(ListeningEvent.completed.is_(True)),
            func.count().filter(ListeningEvent.skipped.is_(True)),
            func.count(distinct(ListeningEvent.track_id)).filter(counted),
            func.count(distinct(cast(_local(p), Date))).filter(counted),
        ).where(*_where(user, p))
    ).one()
    credited = credited_artists(_played(user, p))
    artists = db.scalar(
        select(func.count(distinct(credited.c.artist_id)))
        .select_from(ListeningEvent)
        .join(credited, credited.c.track_id == ListeningEvent.track_id)
        .where(*_where(user, p), counted)
    )
    albums = db.scalar(
        select(func.count(distinct(Track.album_id)))
        .select_from(ListeningEvent)
        .join(Track, Track.id == ListeningEvent.track_id)
        .where(*_where(user, p), counted)
    )
    return {"listening_ms": int(row[0]), "plays": int(row[1]), "completed": int(row[2]), "skips": int(row[3]),
            "tracks": int(row[4]), "active_days": int(row[5]), "artists": int(artists or 0),
            "albums": int(albums or 0)}  # fmt: skip


@dataclass(frozen=True, slots=True)
class TrackStat:
    track_id: uuid.UUID
    plays: int
    listening_ms: int
    skips: int
    last_played_at: datetime | None


def per_track(db: Session, user: User, p: Period) -> list[TrackStat]:
    counted = ListeningEvent.counted.is_(True)
    rows = db.execute(
        select(
            ListeningEvent.track_id,
            func.count().filter(counted),
            func.coalesce(func.sum(ListeningEvent.played_ms), 0),
            func.count().filter(ListeningEvent.skipped.is_(True)),
            func.max(ListeningEvent.started_at).filter(counted),
        )
        .where(*_where(user, p), ListeningEvent.track_id.isnot(None))
        .group_by(ListeningEvent.track_id)
    ).all()
    return [TrackStat(r[0], int(r[1]), int(r[2]), int(r[3]), r[4]) for r in rows if r[0] is not None]


def top_tracks(
    db: Session, user: User, p: Period, *, order: str = "plays", limit: int = 50
) -> list[TrackStat]:
    stats = per_track(db, user, p)
    if order == "skips":
        stats = [s for s in stats if s.skips > 0]
        key = lambda s: (s.skips, -s.plays, s.listening_ms)  # noqa: E731
    elif order == "time":
        stats = [s for s in stats if s.listening_ms > 0]
        key = lambda s: (s.listening_ms, s.plays, 0)  # noqa: E731
    else:
        stats = [s for s in stats if s.plays > 0]
        key = lambda s: (s.plays, s.listening_ms, 0)  # noqa: E731
    stats.sort(key=key, reverse=True)
    return stats[:limit]


def top_artists(db: Session, user: User, p: Period, *, limit: int = 50) -> list[dict[str, Any]]:
    credited = credited_artists(_played(user, p))
    pairs = (
        select(ListeningEvent.id.label("event_id"), credited.c.artist_id.label("artist_id"),
               ListeningEvent.track_id.label("track_id"), ListeningEvent.played_ms.label("played_ms"),
               ListeningEvent.counted.label("counted"))
        .join(credited, credited.c.track_id == ListeningEvent.track_id)
        .where(*_where(user, p))
        .distinct()
        .subquery()
    )  # fmt: skip
    plays = func.count().filter(pairs.c.counted.is_(True))
    listening = func.coalesce(func.sum(pairs.c.played_ms), 0)
    rows = db.execute(
        select(
            Artist, plays, listening, func.count(distinct(pairs.c.track_id)).filter(pairs.c.counted.is_(True))
        )
        .join(Artist, Artist.id == pairs.c.artist_id)
        .group_by(Artist.id)
        .having(plays > 0)
        .order_by(plays.desc(), listening.desc(), Artist.sort_name)
        .limit(limit)
    ).all()
    return [
        {"artist": r[0], "plays": int(r[1]), "listening_ms": int(r[2]), "tracks": int(r[3])} for r in rows
    ]


def top_albums(db: Session, user: User, p: Period, *, limit: int = 50) -> list[dict[str, Any]]:
    counted = ListeningEvent.counted.is_(True)
    plays = func.count().filter(counted)
    listening = func.coalesce(func.sum(ListeningEvent.played_ms), 0)
    rows = db.execute(
        select(Album, plays, listening)
        .select_from(ListeningEvent)
        .join(Track, Track.id == ListeningEvent.track_id)
        .join(Album, Album.id == Track.album_id)
        .where(*_where(user, p))
        .group_by(Album.id)
        .having(plays > 0)
        .order_by(plays.desc(), listening.desc(), Album.title)
        .limit(limit)
    ).all()
    return [{"album": r[0], "plays": int(r[1]), "listening_ms": int(r[2])} for r in rows]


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
    """Top genres (a track counts for each of its effective genres) and genre diversity, aggregated in SQL."""
    from sonara.models import Genre

    counted = ListeningEvent.counted.is_(True)
    plays_by_track = (
        select(ListeningEvent.track_id.label("track_id"), func.count().filter(counted).label("plays"),
               func.coalesce(func.sum(ListeningEvent.played_ms), 0).label("ms"))
        .where(*_where(user, p), ListeningEvent.track_id.isnot(None))
        .group_by(ListeningEvent.track_id)
        .subquery()
    )  # fmt: skip
    effective = effective_genres(select(plays_by_track.c.track_id))
    plays = func.sum(plays_by_track.c.plays)
    listening = func.sum(plays_by_track.c.ms)
    rows = db.execute(
        select(Genre, plays, listening)
        .select_from(effective)
        .join(plays_by_track, plays_by_track.c.track_id == effective.c.track_id)
        .join(Genre, Genre.id == effective.c.genre_id)
        .where(plays_by_track.c.plays > 0)
        .group_by(Genre.id)
        .order_by(plays.desc(), listening.desc(), Genre.name)
    ).all()
    total = sum(int(r[1]) for r in rows)
    items = [{"genre": r[0], "plays": int(r[1]), "listening_ms": int(r[2]),
              "share": round(int(r[1]) / total, 4) if total else 0.0} for r in rows[:limit]]  # fmt: skip
    return {"items": items, "genre_count": len(rows), "diversity": diversity([int(r[1]) for r in rows])}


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
    """Plays and listening time per hour of day, ISO weekday, day, month or year (zero-filled)."""
    local = _local(p)
    if bucket == "hour":
        key: Any = extract("hour", local)
    elif bucket == "weekday":
        key = extract("isodow", local)
    elif bucket == "day":
        if p.days > MAX_DAY_BUCKETS:
            raise ValidationFailed({"bucket": ["too many days for daily buckets; use month"]})
        key = func.to_char(local, "YYYY-MM-DD")
    elif bucket == "month":
        key = func.to_char(local, "YYYY-MM")
    elif bucket == "year":
        key = func.to_char(local, "YYYY")
    else:
        raise ValidationFailed({"bucket": ["must be hour, weekday, day, month or year"]})
    # a play known only to the day has no hour (imported from a daily history)
    precise = [ListeningEvent.time_precision.is_distinct_from("day")] if bucket == "hour" else []
    rows = db.execute(
        select(key, func.count().filter(ListeningEvent.counted.is_(True)),
               func.coalesce(func.sum(ListeningEvent.played_ms), 0))
        .where(*_where(user, p), *precise)
        .group_by(key)
    ).all()  # fmt: skip
    found = {
        (str(int(r[0])) if bucket in ("hour", "weekday") else str(r[0])): (int(r[1]), int(r[2])) for r in rows
    }
    keys: list[str]
    if bucket == "hour":
        keys = [str(h) for h in range(24)]
    elif bucket == "weekday":
        keys = [str(d) for d in range(1, 8)]
    elif bucket == "day":
        keys = [(p.first_day + timedelta(days=i)).isoformat() for i in range(p.days)]
    elif bucket == "month":
        keys = []
        y, m = p.first_day.year, p.first_day.month
        while (y, m) <= (p.last_day.year, p.last_day.month):
            keys.append(f"{y}-{m:02d}")
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    else:
        keys = [str(y) for y in range(p.first_day.year, p.last_day.year + 1)]
    return [
        {"key": k, "plays": found.get(k, (0, 0))[0], "listening_ms": found.get(k, (0, 0))[1]} for k in keys
    ]


def busiest_day(db: Session, user: User, p: Period) -> dict[str, Any] | None:
    """The local day with the most listening time (then plays; the earliest on a tie), for a period of any
    length (no zero-filled day buckets, so lifetime and long ranges work too). None without listening time."""
    day = cast(_local(p), Date)
    listening = func.coalesce(func.sum(ListeningEvent.played_ms), 0)
    plays = func.count().filter(ListeningEvent.counted.is_(True))
    row = db.execute(
        select(day, plays, listening).where(*_where(user, p)).group_by(day)
        .order_by(listening.desc(), plays.desc(), day).limit(1)
    ).first()  # fmt: skip
    if row is None or row[0] is None or int(row[2]) <= 0:
        return None
    return {"key": row[0].isoformat(), "plays": int(row[1]), "listening_ms": int(row[2])}


def _play_days(db: Session, user: User, p: Period | None, tz: ZoneInfo) -> list[date]:
    local = local_time(tz.key)
    stmt = select(cast(local, Date)).where(*_ever(user), ListeningEvent.counted.is_(True)).distinct()
    if p is not None:
        stmt = stmt.where(*_where(user, p))
    return sorted(d for d in db.scalars(stmt) if d is not None)


def _runs(days: Sequence[date]) -> list[tuple[date, date]]:
    runs: list[tuple[date, date]] = []
    for d in days:
        if runs and d - runs[-1][1] == timedelta(days=1):
            runs[-1] = (runs[-1][0], d)
        else:
            runs.append((d, d))
    return runs


def _streak(run: tuple[date, date] | None) -> dict[str, Any]:
    if run is None:
        return {"days": 0, "start": None, "end": None}
    return {"days": (run[1] - run[0]).days + 1, "start": run[0].isoformat(), "end": run[1].isoformat()}


def streaks(db: Session, user: User, p: Period, *, now: datetime | None = None) -> dict[str, Any]:
    """The longest run of consecutive listening days in the period, and the current run (all time), which
    is still alive if it ended yesterday."""
    in_period = _runs(_play_days(db, user, p, p.tz))
    longest = max(in_period, key=lambda r: ((r[1] - r[0]).days, r[1]), default=None)
    today = (now or utcnow()).astimezone(p.tz).date()
    all_runs = _runs(_play_days(db, user, None, p.tz))
    current = all_runs[-1] if all_runs and all_runs[-1][1] >= today - timedelta(days=1) else None
    return {"longest_streak": _streak(longest), "current_streak": _streak(current)}


def discoveries(db: Session, user: User, p: Period, *, limit: int = 50) -> list[dict[str, Any]]:
    """Artists first played (ever) during the period, newest first, with their plays in the period."""
    counted = ListeningEvent.counted.is_(True)
    ever = credited_artists(_played(user))
    first = (
        select(ever.c.artist_id.label("artist_id"), func.min(ListeningEvent.started_at).label("first_at"))
        .join(ever, ever.c.track_id == ListeningEvent.track_id)
        .where(*_ever(user), counted)
        .group_by(ever.c.artist_id)
        .subquery()
    )
    conds = [first.c.first_at < p.end] + ([first.c.first_at >= p.start] if p.start is not None else [])
    credited = credited_artists(_played(user, p))
    in_period = (
        select(
            credited.c.artist_id.label("artist_id"), func.count(distinct(ListeningEvent.id)).label("plays")
        )
        .join(credited, credited.c.track_id == ListeningEvent.track_id)
        .where(*_where(user, p), counted)
        .group_by(credited.c.artist_id)
        .subquery()
    )
    rows = db.execute(
        select(Artist, first.c.first_at, func.coalesce(in_period.c.plays, 0))
        .join(first, first.c.artist_id == Artist.id)
        .outerjoin(in_period, in_period.c.artist_id == Artist.id)
        .where(*conds)
        .order_by(first.c.first_at.desc())
        .limit(limit)
    ).all()
    return [{"artist": r[0], "first_played_at": r[1], "plays": int(r[2])} for r in rows]


def new_artist_count(db: Session, user: User, p: Period) -> int:
    ever = credited_artists(_played(user))
    first = (
        select(func.min(ListeningEvent.started_at).label("first_at"))
        .join(ever, ever.c.track_id == ListeningEvent.track_id)
        .where(*_ever(user), ListeningEvent.counted.is_(True))
        .group_by(ever.c.artist_id)
        .subquery()
    )
    conds = [first.c.first_at < p.end] + ([first.c.first_at >= p.start] if p.start is not None else [])
    return int(db.scalar(select(func.count()).select_from(first).where(*conds)) or 0)


def _peak(series: list[dict[str, Any]]) -> str | None:
    best = max(series, key=lambda b: (b["listening_ms"], b["plays"]), default=None)
    return best["key"] if best and best["listening_ms"] > 0 else None


# --- views -------------------------------------------------------------------------------------------------------


def overview(db: Session, user: User, p: Period) -> dict[str, Any]:
    t = totals(db, user, p)
    g = genres(db, user, p, limit=1)
    hours = history(db, user, p, "hour")
    first_at = db.scalar(select(func.min(ListeningEvent.started_at)).where(*_ever(user)))
    return {
        "period": p.out(),
        **t,
        "daily_average_ms": t["listening_ms"] // max(p.days, 1),
        **streaks(db, user, p),
        "top_hour": int(h) if (h := _peak(hours)) is not None else None,
        "genre_count": g["genre_count"],
        "genre_diversity": g["diversity"],
        "new_artists": new_artist_count(db, user, p),
        "first_played_at": first_at,
        "history_enabled": user.history_enabled,
        "coverage": coverage(db, user, p, listening_ms=t["listening_ms"]),
    }


def wrapped(db: Session, user: User, p: Period) -> dict[str, Any]:
    """A summary of a year or month: totals, top five of everything, habits and highlights."""
    t = totals(db, user, p)
    g = genres(db, user, p, limit=5)
    hours = history(db, user, p, "hour")
    weekdays = history(db, user, p, "weekday")
    days = history(db, user, p, "day")
    busiest = max(days, key=lambda b: (b["listening_ms"], b["plays"]), default=None)
    first = db.execute(
        select(ListeningEvent.track_id, ListeningEvent.started_at)
        .where(*_where(user, p), ListeningEvent.counted.is_(True), ListeningEvent.track_id.isnot(None))
        .order_by(ListeningEvent.started_at)
        .limit(1)
    ).first()
    months = history(db, user, p, "month") if len(p.key) == 4 else []
    previous = _previous(p)
    previous_ms = totals(db, user, previous)["listening_ms"] if previous is not None else None
    return {
        "period": p.out(),
        "available": t["plays"] > 0,
        **t,
        "minutes": t["listening_ms"] // 60_000,
        "new_artists": new_artist_count(db, user, p),
        "top_tracks": top_tracks(db, user, p, limit=5),
        "top_artists": top_artists(db, user, p, limit=5),
        "top_albums": top_albums(db, user, p, limit=5),
        "top_genres": g["items"],
        "genre_count": g["genre_count"],
        "genre_diversity": g["diversity"],
        "top_hour": int(h) if (h := _peak(hours)) is not None else None,
        "top_weekday": int(w) if (w := _peak(weekdays)) is not None else None,
        "busiest_day": busiest if busiest and busiest["listening_ms"] > 0 else None,
        "longest_streak": streaks(db, user, p)["longest_streak"],
        "first_play": {"track_id": first[0], "played_at": first[1]} if first else None,
        "months": months,
        "previous_listening_ms": previous_ms,
        "coverage": coverage(db, user, p, listening_ms=t["listening_ms"]),
    }


def _previous(p: Period) -> Period | None:
    if len(p.key) == 4:
        year = int(p.key) - 1
        first, after = date(year, 1, 1), date(year + 1, 1, 1)
    elif len(p.key) == 7:
        year, month = int(p.key[:4]), int(p.key[5:])
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
        first = date(year, month, 1)
        after = date(year + (month == 12), month % 12 + 1, 1)
    else:
        return None
    utc = ZoneInfo("UTC")
    return Period("previous", _local_midnight(first, p.tz).astimezone(utc), _local_midnight(after, p.tz).astimezone(utc),
                  p.tz, first, after - timedelta(days=1))  # fmt: skip


def wrapped_periods(db: Session, user: User, tz: str | None) -> list[dict[str, Any]]:
    """Years and months that have plays, newest first."""
    zone_info = zone(tz)
    local = local_time(zone_info.key)
    y, m = extract("year", local), extract("month", local)
    rows = db.execute(
        select(y, m, func.count()).where(*_ever(user), ListeningEvent.counted.is_(True)).group_by(y, m)
    ).all()
    years: dict[int, dict[int, int]] = defaultdict(dict)
    for year, month, plays in rows:
        years[int(year)][int(month)] = int(plays)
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


def coverage(db: Session, user: User, p: Period, *, listening_ms: int | None = None) -> dict[str, Any]:
    """How complete a period's numbers are (spec §54.24): native and imported events, imported events the
    preference leaves out, events without a known duration (they count as plays but add no listening time; an
    estimate from the tracks' lengths is given separately, labelled), events known only to the day, unmatched
    events (in totals, not in top lists), imported play counts (totals without dates: never in a period's numbers),
    when the person's history starts, and ``incomplete`` with the reasons (``notes``, see
    :data:`COVERAGE_NOTES`)."""
    scope = imported_history.current_scope()
    prefs = imported_history.get(db, user)
    included = _imported(user)
    counts = and_(*included) if included else true()
    imported = ListeningEvent.origin.isnot(None)
    unknown = ListeningEvent.duration_source == "unknown"
    in_period = [ListeningEvent.user_id == user.id, ListeningEvent.started_at < p.end,
                 *([ListeningEvent.started_at >= p.start] if p.start is not None else [])]  # fmt: skip
    row = db.execute(select(
        func.count().filter(ListeningEvent.origin.is_(None)),
        func.count().filter(imported, counts),
        func.count().filter(imported, not_(counts)) if included else func.count().filter(false()),
        func.count().filter(unknown, counts),
        func.count().filter(unknown, counts, ListeningEvent.counted.is_(True)),
        func.count().filter(ListeningEvent.time_precision == "day", counts),
        func.count().filter(ListeningEvent.track_id.is_(None), counts),
        func.coalesce(func.sum(ListeningEvent.duration_ms).filter(unknown, counts, ListeningEvent.counted.is_(True)), 0),
    ).where(*in_period)).one()  # fmt: skip
    native, imported_n, excluded, unknown_n, unknown_plays, day_n, unmatched, estimate_extra = (
        int(v or 0) for v in row
    )
    starts = db.scalar(select(func.min(ListeningEvent.started_at)).where(*_ever(user)))
    aggregates = _aggregate_coverage(db, user, prefs, scope)
    notes: list[str] = []
    if p.start is not None and starts is not None and starts > p.start:
        notes.append("starts_mid_period")  # the person's history begins after this period began
    if unknown_n:
        notes.append("unknown_durations")
    if aggregates and aggregates["counted"] and aggregates["plays"]:
        notes.append("undated_plays")
    if day_n:
        notes.append("day_precision")
    if excluded or (aggregates and not aggregates["counted"]):
        notes.append("imported_excluded")
    if listening_ms is None:
        listening_ms = int(db.scalar(select(func.coalesce(func.sum(ListeningEvent.played_ms), 0))
                                     .where(*_where(user, p))) or 0)  # fmt: skip
    return {
        "native_events": native,
        "imported_events": imported_n,
        "excluded_events": excluded,
        "unknown_duration_events": unknown_n,
        "unknown_duration_plays": unknown_plays,
        "day_precision_events": day_n,
        "unmatched_events": unmatched,
        "estimated_listening_ms": listening_ms + estimate_extra if estimate_extra else None,
        "imported_aggregates": aggregates,
        "history_starts_at": starts,
        "imported_included": prefs.includes(scope),
        "incomplete": any(n in notes for n in ("starts_mid_period", "unknown_durations", "undated_plays")),
        "notes": notes,
    }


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
