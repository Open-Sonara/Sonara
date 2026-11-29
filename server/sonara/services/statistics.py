"""Personal listening statistics and Sonara Wrapped, computed from the listener's own history.

Definitions used throughout:
* **listening time** is the sum of ``played_ms`` of every listening event in the period, counted or not;
* a **play** is an event that passed the play-counting rule (see :mod:`sonara.services.playback`);
* days, hours and weekdays are in the listener's time zone (``tz``, an IANA name; UTC by default);
* artists are the credited primary and featured artists of a track, so a duet counts for both.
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

from sqlalchemy import ColumnElement, Date, cast, distinct, extract, func, select
from sqlalchemy.orm import Session, aliased

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Album, Artist, ListeningEvent, Track, TrackArtist, User

RANGES = {"7d": 7, "30d": 30, "90d": 90, "365d": 365}
ARTIST_ROLES = ("primary", "featured")
MAX_DAY_BUCKETS = 731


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
        if not 2000 <= year <= 2100:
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
        first_at = db.scalar(
            select(func.min(ListeningEvent.started_at)).where(ListeningEvent.user_id == user.id)
        )
        first = first_at.astimezone(zone_info).date() if first_at else today
        return Period("all", None, now + timedelta(minutes=5), zone_info, min(first, today), today)
    if range_ not in RANGES:
        raise ValidationFailed({"range": [f"must be one of {', '.join([*RANGES, 'all'])}"]})
    first = today - timedelta(days=RANGES[range_] - 1)
    return Period(range_, _local_midnight(first, zone_info).astimezone(ZoneInfo("UTC")),
                  now + timedelta(minutes=5), zone_info, first, today)  # fmt: skip


def _where(user: User, p: Period) -> list[ColumnElement[bool]]:
    conds: list[ColumnElement[bool]] = [ListeningEvent.user_id == user.id, ListeningEvent.started_at < p.end]
    if p.start is not None:
        conds.append(ListeningEvent.started_at >= p.start)
    return conds


def _local(p: Period) -> Any:
    return func.timezone(p.tz.key, ListeningEvent.started_at)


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
    artists = db.scalar(
        select(func.count(distinct(TrackArtist.artist_id)))
        .select_from(ListeningEvent)
        .join(TrackArtist, TrackArtist.track_id == ListeningEvent.track_id)
        .where(*_where(user, p), counted, TrackArtist.role.in_(ARTIST_ROLES))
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
    pairs = (
        select(ListeningEvent.id.label("event_id"), TrackArtist.artist_id.label("artist_id"),
               ListeningEvent.track_id.label("track_id"), ListeningEvent.played_ms.label("played_ms"),
               ListeningEvent.counted.label("counted"))
        .join(TrackArtist, TrackArtist.track_id == ListeningEvent.track_id)
        .where(*_where(user, p), TrackArtist.role.in_(ARTIST_ROLES))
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


def genres(db: Session, user: User, p: Period, *, limit: int = 50) -> dict[str, Any]:
    """Top genres (a track counts for each of its effective genres) and genre diversity, aggregated in SQL."""
    from sonara.models import Genre, TrackGenre
    from sonara.services.metadata.genres import USER_SOURCE

    counted = ListeningEvent.counted.is_(True)
    plays_by_track = (
        select(ListeningEvent.track_id.label("track_id"), func.count().filter(counted).label("plays"),
               func.coalesce(func.sum(ListeningEvent.played_ms), 0).label("ms"))
        .where(*_where(user, p), ListeningEvent.track_id.isnot(None))
        .group_by(ListeningEvent.track_id)
        .subquery()
    )  # fmt: skip
    # Effective genres: the user's choice when there is one, otherwise every automatic source.
    chosen = aliased(TrackGenre)
    override = (
        select(chosen.track_id)
        .where(chosen.track_id == TrackGenre.track_id, chosen.source == USER_SOURCE)
        .exists()
    )
    effective = (
        select(TrackGenre.track_id, TrackGenre.genre_id)
        .join(plays_by_track, plays_by_track.c.track_id == TrackGenre.track_id)
        .where((TrackGenre.source == USER_SOURCE) | ~override)
        .distinct()
        .subquery()
    )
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
    rows = db.execute(
        select(key, func.count().filter(ListeningEvent.counted.is_(True)),
               func.coalesce(func.sum(ListeningEvent.played_ms), 0))
        .where(*_where(user, p))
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
    local = func.timezone(tz.key, ListeningEvent.started_at)
    stmt = (
        select(cast(local, Date))
        .where(ListeningEvent.user_id == user.id, ListeningEvent.counted.is_(True))
        .distinct()
    )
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
    first = (
        select(
            TrackArtist.artist_id.label("artist_id"), func.min(ListeningEvent.started_at).label("first_at")
        )
        .join(TrackArtist, TrackArtist.track_id == ListeningEvent.track_id)
        .where(ListeningEvent.user_id == user.id, counted, TrackArtist.role.in_(ARTIST_ROLES))
        .group_by(TrackArtist.artist_id)
        .subquery()
    )
    conds = [first.c.first_at < p.end] + ([first.c.first_at >= p.start] if p.start is not None else [])
    in_period = (
        select(
            TrackArtist.artist_id.label("artist_id"), func.count(distinct(ListeningEvent.id)).label("plays")
        )
        .join(TrackArtist, TrackArtist.track_id == ListeningEvent.track_id)
        .where(*_where(user, p), counted, TrackArtist.role.in_(ARTIST_ROLES))
        .group_by(TrackArtist.artist_id)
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
    first = (
        select(func.min(ListeningEvent.started_at).label("first_at"))
        .join(TrackArtist, TrackArtist.track_id == ListeningEvent.track_id)
        .where(ListeningEvent.user_id == user.id, ListeningEvent.counted.is_(True),
               TrackArtist.role.in_(ARTIST_ROLES))
        .group_by(TrackArtist.artist_id)
        .subquery()
    )  # fmt: skip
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
    first_at = db.scalar(select(func.min(ListeningEvent.started_at)).where(ListeningEvent.user_id == user.id))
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
    local = func.timezone(zone_info.key, ListeningEvent.started_at)
    y, m = extract("year", local), extract("month", local)
    rows = db.execute(
        select(y, m, func.count())
        .where(ListeningEvent.user_id == user.id, ListeningEvent.counted.is_(True))
        .group_by(y, m)
    ).all()
    years: dict[int, dict[int, int]] = defaultdict(dict)
    for year, month, plays in rows:
        years[int(year)][int(month)] = int(plays)
    return [{"year": year, "plays": sum(months.values()),
             "months": [{"month": mo, "plays": months[mo]} for mo in sorted(months, reverse=True)]}
            for year, months in sorted(years.items(), reverse=True)]  # fmt: skip
