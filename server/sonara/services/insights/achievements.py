"""Achievements (§58.19, decisions §15): what somebody's listening reached, dated by the plays that reached it.
**Owned by IF.**

A fact about the past, nothing to work for: nobody is reminded, nothing says how far the next one is, nobody is compared with
others, and everything can be turned off (preferences ``achievements`` and ``achievement_notifications``).

**Counted again, not counted up.** The job ``achievements`` works out the whole list from the history every time
(:func:`compute`) and compares it with what is stored, so an import that moves a date, deleted plays and a corrected history
all end in the same list as if it had always been so. What no longer holds is deleted without a word; what a smaller library
would take away stays as long as the plays do (:func:`_reconcile`).

**When.** After every rebuild of somebody's counts; every hour for who has played since, where only what plays and hours reach
is looked at (``QUICK``), and once a day everything. ``insights_achievement_states`` remembers when.

**Told** (signal ``milestone``: real time, hook event, notification if they want one) is only what plays of today and yesterday
reached, in Sonara: never the first count, never because of an import, at most :data:`MAX_TOLD` at once. Time Machine tells
about anniversaries of the first listen itself, so it isn't said twice. The job also notices a streak, another favorite
artist and a new genre (signals ``streak``, ``favorite_artist``, ``genre_discovered``), each once.

**Time Machine's milestones stay** and are something else (:data:`DIFFERENCE`).

**Public** achievements (:func:`public`) aren't these rows: the few that are plain counts are worked out from what others may see.
"""

from __future__ import annotations

import calendar
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cached_property
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Text, cast, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    InsightsAchievement,
    InsightsAchievementState,
    ListeningEvent,
    Track,
    User,
)
from sonara.services import statistics
from sonara.services.insights import jobs, ledger, merges, outside, preferences, scope, signals, tick
from sonara.services.insights.query import engine, periods, refs
from sonara.services.insights.query.datasets import Label
from sonara.services.timemachine import aggregates, history, keys
from sonara.services.timemachine import config as timemachine_config
from sonara.services.timemachine import preferences as timemachine_preferences
from sonara.services.timemachine.history import HistoryScope

__all__ = ["COUNTS", "DIFFERENCE", "FAMILIES", "KEYS", "About", "Family", "Found", "compute", "count_again", "describe", "for_card",
           "history_deleted", "listing", "mark_seen", "out", "public", "ready", "summary"]  # fmt: skip


@dataclass(frozen=True)
class Family:
    """``outside``: others may see it (it is a count of everything, and names nothing)."""

    label: str
    description: str
    outside: bool = False


FAMILIES: dict[str, Family] = {
    "hours": Family("Listening time", "The day your listening time added up to this many hours.", True),
    "plays": Family("Plays", "The day of this play, counted from the first one Sonara knows.", True),
    "artists": Family("Artists", "The day you first played this many different artists from your library.", True),
    "decades": Family("Decades", "The day the music you had played came from this many decades.", True),
    "first_album": Family("First album in full", "The day you had played every track of an album for the first time. Albums with fewer "
                          "than four tracks, compilations and albums with missing tracks don't count."),
    "discography": Family("All albums of an artist", "The day you had played every album by an artist that is in your library, three "
                          "albums or more."),
    "new_genre": Family("New genres", "The day you first played a genre, once your history was a month old."),
    "favorite_again": Family("Favorites from before", "The day you played a track again after at least half a year, that you had "
                             "played on eight days or more before."),
    "anniversary": Family("Years of listening", "Each year since the first play Sonara knows, if you listened after that day."),
}  # fmt: skip

#: What plays, hours, artists and decades are looked at for
COUNTS: dict[str, tuple[int, ...]] = {
    "hours": (10, 50, 100, 500, 1_000),
    "plays": (100, 1_000, 10_000),
    "artists": (100,),
    "decades": (5,),
}
KEYS: dict[str, str] = {
    **{f"{family}_{n}": family for family, steps in COUNTS.items() for n in steps},
    **{family: family for family in FAMILIES if family not in COUNTS},
}
#: Read from the days alone: cheap enough for every hour
QUICK = frozenset({"hours", "plays", "anniversary"})

DIFFERENCE = (
    "Time Machine has milestones of its own: the first time you are known to have played an artist or a genre, your most active day "
    "and round numbers of plays, without what you left out of Time Machine. Achievements count like Statistics and Insights do."
)

MIN_ALBUM_TRACKS = 4
MIN_ALBUMS = 3  # of an artist
SETTLED = timedelta(days=30)  # in the first month every genre is new
FAVORITE_DAYS, AWAY = 8, timedelta(days=182)
MOST_EACH = 100  # of those there can be many of: the latest
TOLD_DAYS = 2  # today and yesterday
MAX_TOLD = 3
# what is told first when more was reached at once
_ORDER = ("hours", "plays", "discography", "first_album", "artists", "decades", "favorite_again", "new_genre", "anniversary")  # fmt: skip
STREAKS = (7, 30, 100, 365)
FAVORITE_WINDOW = 90  # days
FAVORITE_PLAYS = 10
EVERY_FULL = timedelta(hours=20)
MAX_DUE = 500


# --- working it out -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Found:
    """``imported``: the day has imported plays, or some came before it: the basis is then ``history``."""

    key: str
    day: date
    subject: str = ""
    value: float | None = None
    imported: bool = False
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def family(self) -> str:
        return KEYS[self.key]


@dataclass(slots=True)
class _Day:
    plays: int = 0
    listened_ms: int = 0
    imported: int = 0  # plays


class _History:
    """Everything the achievements are read from, each part once. ``sc``: whose view of it."""

    def __init__(self, db: Session, sc: HistoryScope) -> None:
        self.db, self.sc = db, sc
        bounds = history.first_last(db, sc)
        self.span = (bounds[0], min(bounds[1], sc.today)) if bounds and bounds[0] <= sc.today else None

    @cached_property
    def days(self) -> dict[date, _Day]:
        out: dict[date, _Day] = {}
        for row in history.days(self.db, self.sc, *self.span) if self.span else ():
            day = out.setdefault(row.day, _Day())
            day.plays += row.plays
            day.listened_ms += row.listened_ms
            day.imported += row.plays if row.source_key != keys.NATIVE else 0
        return dict(sorted(out.items()))

    @cached_property
    def played(self) -> list[date]:
        return [day for day, row in self.days.items() if row.plays]

    @cached_property
    def imported_from(self) -> date | None:
        """The first day with an imported play: from then on, what is reached rests on imported history too."""
        return next((day for day, row in self.days.items() if row.imported), None)

    def imported(self, day: date) -> bool:
        return self.imported_from is not None and self.imported_from <= day

    @cached_property
    def on_days(self) -> dict[uuid.UUID, list[date]]:
        """The days each library track the person may see was played on."""
        if self.span is None:
            return {}
        masks = history.unique_days(self.db, self.sc, *self.span)
        tracks = {track: key for key in masks if (track := keys.track_id(key)) is not None}
        seen = history.visible_tracks(self.db, self.sc, list(tracks))
        return {track: history.days_in([masks[key]]) for track, key in tracks.items() if track in seen}

    @cached_property
    def first(self) -> dict[uuid.UUID, date]:
        return {track: days[0] for track, days in self.on_days.items()}


def _reached(days: Mapping[Any, date], wanted: int) -> date | None:
    """The day the ``wanted``-th of these things was there."""
    found = sorted(days.values())
    return found[wanted - 1] if len(found) >= wanted else None


def _earliest(pairs: Iterable[tuple[Any, date]]) -> dict[Any, date]:
    out: dict[Any, date] = {}
    for what, day in pairs:
        if what not in out or day < out[what]:
            out[what] = day
    return out


def _added_up(h: _History) -> list[Found]:
    """Hours and plays: the day a sum passed each step."""
    out, plays, listened_ms = [], 0, 0
    steps = [("plays", n) for n in COUNTS["plays"]] + [("hours", n) for n in COUNTS["hours"]]
    for day, row in h.days.items():
        plays += row.plays
        listened_ms += row.listened_ms
        for family, n in list(steps):
            if (plays if family == "plays" else listened_ms / 3_600_000) >= n:
                steps.remove((family, n))
                out.append(Found(f"{family}_{n}", day, value=n, imported=h.imported(day)))
        if not steps:
            break
    return out


def _anniversaries(h: _History) -> list[Found]:
    """A year after the first play is reached by somebody who plays something on that day or later."""
    if not h.played:
        return []
    first, last = h.played[0], h.played[-1]
    out = []
    for years in range(1, last.year - first.year + 1):
        day = periods.shift_years(first, years)
        if day <= last:
            data = {"first_day": first.isoformat()}
            out.append(Found("anniversary", day, str(years), years, h.imported(day), data))
    return out


def _variety(h: _History) -> list[Found]:
    """Different artists and decades."""
    out = []
    artists = _earliest((artist, h.first[track]) for track, artist in history.credited(h.db, list(h.first)))
    decades = _earliest((year // 10, h.first[track]) for track, year in _years(h.db, list(h.first)))
    for family, found in (("artists", artists), ("decades", decades)):
        for n in COUNTS[family]:
            if (day := _reached(found, n)) is not None:
                out.append(Found(f"{family}_{n}", day, value=n, imported=h.imported(day)))
    return out


def _years(db: Session, tracks: Sequence[uuid.UUID]) -> list[tuple[uuid.UUID, int]]:
    from sonara.services.metadata.eras import era_year

    if not tracks:
        return []
    year = era_year()
    stmt = (
        select(Track.id, year).outerjoin(Album, Album.id == Track.album_id)
        .where(in_values(Track.id, list(tracks)), year.is_not(None), year > 0)
    )  # fmt: skip
    return [(track, int(found)) for track, found in db.execute(stmt) if found]


def _albums(h: _History) -> list[Found]:
    """The first album heard in full, and artists all of whose albums were."""
    if not h.first:
        return []
    table, albums = Track.__table__, Album.__table__
    played = select(table.c.album_id).where(
        in_values(table.c.id, list(h.first)), table.c.album_id.is_not(None)
    )
    artists = select(albums.c.album_artist_id).where(albums.c.id.in_(played))
    stmt = (
        select(albums.c.id, albums.c.album_artist_id, albums.c.album_type, albums.c.total_tracks, albums.c.total_discs, table.c.id)
        .join(table, table.c.album_id == albums.c.id)
        .where(albums.c.album_artist_id.in_(artists), albums.c.compilation.is_(False))
    )  # fmt: skip
    about: dict[uuid.UUID, tuple[uuid.UUID, str, int | None]] = {}
    tracks: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for album, artist, kind, total, discs, track in h.db.execute(stmt):
        # with several discs the number is often that of one of them: it says nothing about the whole
        about[album] = (artist, kind, total if (discs or 1) == 1 else None)
        tracks[album].append(track)
    heard: dict[uuid.UUID, date] = {}
    theirs: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for album, (artist, kind, total) in about.items():
        if len(tracks[album]) < MIN_ALBUM_TRACKS:
            continue
        if kind == "album":
            theirs[artist].append(album)
        if (total or 0) <= len(tracks[album]) and all(t in h.first for t in tracks[album]):
            heard[album] = max(h.first[t] for t in tracks[album])
    out = []
    if heard:
        album, day = min(heard.items(), key=lambda item: (item[1], str(item[0])))
        out.append(Found("first_album", day, imported=h.imported(day), data={"album_id": str(album)}))
    for artist, found in theirs.items():
        if len(found) >= MIN_ALBUMS and all(a in heard for a in found):
            day = max(heard[a] for a in found)
            out.append(Found("discography", day, str(artist), len(found), h.imported(day), {"artist_id": str(artist)}))  # fmt: skip
    return out


def _genres(h: _History) -> list[Found]:
    """Genres first played when the history was a month old."""
    if not h.first or not h.played:
        return []
    from sonara.services.analytics.genres import GenreTree

    table = Track.__table__
    tree = GenreTree(h.db)
    effective = statistics.effective_genres(select(table.c.id).where(in_values(table.c.id, list(h.first))))
    firsts: dict[uuid.UUID, tuple[date, str]] = {}
    for track, genre in h.db.execute(select(effective.c.track_id, effective.c.genre_id)):
        top = tree.root(genre)
        moment = (h.first[track], str(track))
        if top not in firsts or moment < firsts[top]:
            firsts[top] = moment
    settled = h.played[0] + SETTLED
    return [
        Found(
            "new_genre", day, str(genre), None, h.imported(day), {"genre_id": str(genre), "track_id": track}
        )
        for genre, (day, track) in firsts.items()
        if day >= settled
    ]


def _again(h: _History) -> list[Found]:
    """Tracks played on many days, then for a long time not, then again (the first time that happened)."""
    out = []
    for track, days in h.on_days.items():
        if len(days) <= FAVORITE_DAYS or days[-1] - days[0] < AWAY:
            continue
        for n in range(FAVORITE_DAYS, len(days)):
            away = days[n] - days[n - 1]
            if away >= AWAY:
                data = {"track_id": str(track), "days_away": away.days, "last_day": days[n - 1].isoformat()}
                out.append(Found("favorite_again", days[n], str(track), away.days, h.imported(days[n]), data))
                break
    return out


def compute(db: Session, sc: HistoryScope, *, full: bool = True) -> list[Found]:
    """Everything this history reached (``full=False``: only :data:`QUICK`). Read inside ``scope.as_person``."""
    return _compute(_History(db, sc), full=full)


def _compute(h: _History, *, full: bool) -> list[Found]:
    if h.span is None:
        return []
    found = [*_added_up(h), *_anniversaries(h)]
    if full:
        for family in (_variety, _albums, _genres, _again):
            some = family(h)
            some.sort(key=lambda f: (f.day, f.key, f.subject), reverse=True)
            found += some[:MOST_EACH]
    return sorted(found, key=lambda f: (f.day, f.key, f.subject))


# --- what is stored ---------------------------------------------------------------------------------------------------------


def _state(db: Session, user_id: uuid.UUID, *, lock: bool = False) -> InsightsAchievementState | None:
    stmt = select(InsightsAchievementState).where(InsightsAchievementState.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalar(stmt)


def ready(db: Session, user: User) -> bool:
    """Whether they were counted at least once."""
    state = _state(db, user.id)
    return state is not None and state.checked_at is not None


def count_again(db: Session, user_id: uuid.UUID, *, strict: bool = False) -> None:
    """Have everything worked out again (a job). ``strict``: the history itself changed, so what no longer holds goes,
    whatever it is."""
    stmt = insert(InsightsAchievementState).values(user_id=user_id, data={"strict": True} if strict else {})
    changes: dict[str, Any] = {"full_at": None}
    if strict:
        changes["data"] = InsightsAchievementState.data.concat(stmt.excluded.data)
    db.execute(stmt.on_conflict_do_update(index_elements=["user_id"], set_=changes))
    _queue(db, user_id)


def _queue(db: Session, user_id: uuid.UUID) -> bool:
    return jobs.create_or_get(db, "achievements", user_id=user_id, job_key=f"achievements:{user_id}")[1]


def _reconcile(
    db: Session, user: User, found: Sequence[Found], families: frozenset[str], *, strict: bool, quiet: bool, today: date
) -> list[tuple[InsightsAchievement, Found]]:  # fmt: skip
    """Make the stored achievements of ``families`` those ``found``, and return the new ones. Rows keep their id when only
    the date moves. Missing ones are deleted when they rest on plays alone or when the history changed (``strict``);
    otherwise only the library did, and they stay reached."""
    there = {
        (row.key, row.subject_key): row
        for row in db.scalars(select(InsightsAchievement).where(InsightsAchievement.user_id == user.id))
        if KEYS.get(row.key) in families
    }
    new = []
    for one in found:
        row = there.pop((one.key, one.subject), None)
        values = {"reached_on": one.day, "value": one.value, "basis": "history" if one.imported else "native", "data": one.data}  # fmt: skip
        if row is not None:
            for name, value in values.items():
                if getattr(row, name) != value:
                    setattr(row, name, value)
            continue
        recent = not quiet and _recent(one.day, today)
        row = InsightsAchievement(user_id=user.id, key=one.key, subject_key=one.subject,
                                  seen_at=None if recent else utcnow(), **values)  # fmt: skip
        db.add(row)
        new.append((row, one))
    for (key, _), row in there.items():
        if strict or KEYS[key] in QUICK:
            db.delete(row)
    db.flush()
    return new


def _recent(day: date, today: date) -> bool:
    return today - timedelta(days=TOLD_DAYS) < day <= today


def _tell(db: Session, user: User, h: _History, new: Sequence[tuple[InsightsAchievement, Found]]) -> int:
    """Say what was reached just now (see the module). An achievement is told once, also when it comes back later."""
    tm = timemachine_config.enabled(db) and timemachine_preferences.get(db, user).enabled
    told = 0
    for row, one in sorted(new, key=lambda item: _ORDER.index(item[1].family)):
        if not _recent(one.day, h.sc.today) or h.days.get(one.day, _Day()).imported:
            continue
        if told >= MAX_TOLD or (one.family == "anniversary" and tm):
            continue
        if not ledger.once(db, user.id, "achievement", f"{one.key}:{one.subject}"):
            continue
        signals.send(db, "milestone", user, achievement_id=row.id, key=one.key, day=one.day,
                     value=int(one.value) if one.value is not None else None)  # fmt: skip
        told += 1
    return told


# --- what else happened --------------------------------------------------------------------------------------------------------


def _streak(db: Session, user: User, h: _History, *, quiet: bool) -> None:
    """So many days in a row, when the last of them is today or yesterday: once per streak and length."""
    current = history.streaks_of(h.played, h.sc.today)
    if current.current_start is None:
        return
    for days in STREAKS:
        day = current.current_start + timedelta(days=days - 1)
        if current.current < days or not _recent(day, h.sc.today) or h.days[day].imported:
            continue
        if ledger.once(db, user.id, "streak", current.current_start.isoformat(), days) and not quiet:
            signals.send(db, "streak", user, days=days, day=day)


def _favorite(db: Session, user: User, h: _History, before: str | None, *, quiet: bool) -> str | None:
    """The most played artist of the last 90 days; another one than ``before`` is told at most once a month."""
    today = h.sc.today
    window = statistics.days_period("custom", today - timedelta(days=FAVORITE_WINDOW - 1), today, ZoneInfo(h.sc.tz))  # fmt: skip
    ranked = statistics.Reading(db, user, window, sc=h.sc).artists.items
    if not ranked or ranked[0].plays < FAVORITE_PLAYS:
        return before
    now = ranked[0]
    if str(now.id) == before:
        return before
    had = next((a.plays for a in ranked if str(a.id) == before), 0)
    if before is not None and had >= now.plays:
        return before  # the same number of plays, another order: nothing changed
    if before is not None and not quiet and now.last_at is not None:
        day = history.local_day(now.last_at, None, h.sc.tz)
        if _recent(day, today) and ledger.once(db, user.id, "favorite_artist", now.id, f"{today:%Y-%m}"):
            signals.send(db, "favorite_artist", user, artist_id=now.id, previous_artist_id=uuid.UUID(before), plays=now.plays)  # fmt: skip
    return str(now.id)


def _new_genres(db: Session, user: User, h: _History, found: Sequence[Found], *, quiet: bool) -> None:
    for one in found:
        if one.key != "new_genre" or not _recent(one.day, h.sc.today) or h.days[one.day].imported:
            continue
        if ledger.once(db, user.id, "genre", one.subject) and not quiet:
            signals.send(db, "genre_discovered", user, genre_id=uuid.UUID(one.subject),
                         track_id=uuid.UUID(one.data["track_id"]), day=one.day)  # fmt: skip


# --- the job ------------------------------------------------------------------------------------------------------------------


@jobs.handler("achievements")
def _job(ctx: jobs.JobContext) -> dict[str, Any]:
    return check(ctx.db, ctx.user)


def check(db: Session, user: User, *, now: datetime | None = None) -> dict[str, Any]:
    """Work them out and say what is new. Everything once a day or when :func:`count_again` asked for it."""
    now = now or utcnow()
    db.execute(insert(InsightsAchievementState).values(user_id=user.id, data={}).on_conflict_do_nothing())
    state = _state(db, user.id, lock=True)
    assert state is not None
    first_time = state.checked_at is None
    full = state.full_at is None or now - state.full_at > EVERY_FULL
    with scope.as_person(db, user):
        h = _History(db, scope.listening_scope(db, user, now=now))
        imported = sum(day.imported for day in h.days.values())
        # plays up to the day they were last counted: fewer than then means some were deleted or aren't plays any more
        through = date.fromisoformat(state.data["through"]) if state.data.get("through") else None
        plays = sum(row.plays for day, row in h.days.items() if through is None or day < through)
        strict = bool(state.data.get("strict")) or (
            through is not None and plays < state.data.get("plays", 0)
        )
        full = full or strict
        found = _compute(h, full=full)
        quiet = first_time or imported != state.data.get("imported", 0)
        new: list[tuple[InsightsAchievement, Found]] = []
        told = 0
        if preferences.get(db, user).achievements:
            families = frozenset(FAMILIES) if full else QUICK
            new = _reconcile(db, user, found, families, strict=strict, quiet=quiet, today=h.sc.today)
            told = 0 if quiet else _tell(db, user, h, new)
        _streak(db, user, h, quiet=quiet)
        _new_genres(db, user, h, found, quiet=quiet)
        favorite = _favorite(db, user, h, state.data.get("favorite_artist"), quiet=quiet)
    state.checked_at = now
    if full:
        state.full_at = now
    state.data = {
        "imported": imported, "through": h.sc.today.isoformat(), "favorite_artist": favorite,
        "plays": sum(row.plays for day, row in h.days.items() if day < h.sc.today),
    }  # fmt: skip
    db.flush()
    return {"reached": len(found), "new": len(new), "told": told, "full": full}


def _after_rebuild(db: Session, user: User) -> None:
    if preferences.get(db, user).enabled:
        count_again(db, user.id)


aggregates.after_rebuild.register("insights.achievements", _after_rebuild, order=600)


@tick.step("achievements.due", every=timedelta(hours=1), order=400)
def _due(db: Session, now: datetime) -> int:
    """People who played since their achievements were looked at. A play made offline arrives up to days later."""
    state = InsightsAchievementState
    event = ListeningEvent.__table__
    since = (
        select(event.c.id)
        .where(
            event.c.user_id == User.id,
            or_(state.checked_at.is_(None), (event.c.started_at > state.checked_at - timedelta(days=3))
                & (event.c.created_at > state.checked_at - timedelta(minutes=5))),
        )
        .exists()
    )  # fmt: skip
    stmt = (
        select(User).outerjoin(state, state.user_id == User.id).where(User.is_active.is_(True), since)
        .order_by(state.checked_at.asc().nulls_first(), User.id).limit(MAX_DUE)
    )  # fmt: skip
    return sum(
        1 for user in db.scalars(stmt).all() if preferences.get(db, user).enabled and _queue(db, user.id)
    )


def history_deleted(
    db: Session, user_id: uuid.UUID, *, since: date | None = None, until: date | None = None
) -> None:
    """Listening between these days (both included; None: open) was deleted: what was reached then goes at once, the rest is
    worked out again."""
    stmt = delete(InsightsAchievement).where(InsightsAchievement.user_id == user_id)
    if since is not None:
        stmt = stmt.where(InsightsAchievement.reached_on >= since)
    if until is not None:
        stmt = stmt.where(InsightsAchievement.reached_on <= until)
    db.execute(stmt)
    count_again(db, user_id, strict=True)


_SUBJECTS = {"artist": ("discography",), "genre": ("new_genre",), "track": ("favorite_again",)}


@merges.on_merge
def _merged(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """What names the merged track, artist, album or genre names the other one."""
    old, new = str(source_id), str(target_id)
    rows = db.scalars(select(InsightsAchievement).where(cast(InsightsAchievement.data, Text).contains(old)))
    for row in rows.all():
        if row.key in _SUBJECTS.get(kind, ()) and row.subject_key == old:
            taken = select(InsightsAchievement.id).where(InsightsAchievement.user_id == row.user_id, InsightsAchievement.key == row.key,
                                                         InsightsAchievement.subject_key == new)  # fmt: skip
            if db.scalar(taken) is not None:
                db.delete(row)
                db.flush()
                continue
            row.subject_key = new
        row.data = merges.renamed(row.data, old, new)
    if kind == "artist":
        data = InsightsAchievementState.data
        for state in db.scalars(select(InsightsAchievementState).where(data["favorite_artist"].astext == old)).all():  # fmt: skip
            state.data = {**state.data, "favorite_artist": new}


# --- in words -------------------------------------------------------------------------------------------------------------------
# A card carries these words to other people, so they say "you" to nobody.


@dataclass(frozen=True)
class About:
    """``subject``: what it names (``{"kind", "id", "label", "image"}``), None for a plain count or when it isn't in the
    person's library any more."""

    title: str
    detail: str
    reached: str
    reached_on: date
    subject: dict[str, Any] | None = None


def _day(day: date) -> str:
    return f"{day.day} {calendar.month_name[day.month]} {day.year}"


def _count_title(family: str, n: int) -> str:
    return {
        "hours": f"{n:,} hours of listening",
        "plays": f"{n:,} plays",
        "artists": f"{n:,} different artists",
        "decades": f"Music from {n} decades",
    }[family]


_NAMES = {"first_album": "album", "discography": "artist", "new_genre": "genre", "favorite_again": "track"}
GONE = "Not in the library any more"


def _span_text(days: int) -> str:
    months = round(days / 30.44)
    return f"{months} months" if months < 24 else f"{months // 12} years"


def _about(row: InsightsAchievement, names: Mapping[tuple[str, str], Label]) -> About:
    family = KEYS.get(row.key, "")
    said: dict[str, Any] = {"reached": _day(row.reached_on), "reached_on": row.reached_on}
    if family in COUNTS:
        return About(_count_title(family, int(row.value or 0)), "", **said)
    if family == "anniversary":
        years = int(row.value or 0)
        first = date.fromisoformat(row.data["first_day"])
        return About(f"{years} year{'' if years == 1 else 's'} since the first play", f"First play on {_day(first)}", **said)  # fmt: skip
    kind = _NAMES[family]
    ident = str(row.data.get(f"{kind}_id"))
    label = names.get((kind, ident))
    if label is not None:
        said["subject"] = {"kind": kind, "id": ident, "label": label.label, "image": label.image}
    called = label.label if label is not None else GONE
    by = f"{called} by {label.detail}" if label is not None and label.detail else called
    if family == "first_album":
        return About("First album heard in full", by, **said)
    if family == "discography":
        albums = int(row.value or 0)
        title = f"Every album by {called} in the library" if label is not None else "Every album of an artist"
        return About(title, f"{albums} albums" if label is not None else GONE, **said)
    if family == "new_genre":
        return About("A genre not played before", called, **said)
    away = _span_text(int(row.value or 0))
    return About(
        "A favorite from before, played again", f"{by}, after {away}" if label is not None else GONE, **said
    )


def describe(db: Session, user: User, rows: Sequence[InsightsAchievement]) -> dict[uuid.UUID, About]:
    """What each is called, with the names this person may see."""
    wanted: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        kind = _NAMES.get(KEYS.get(row.key, ""))
        if kind is not None and row.data.get(f"{kind}_id"):
            wanted[kind].add(str(row.data[f"{kind}_id"]))
    names: dict[tuple[str, str], Label] = {}
    with scope.as_person(db, user):
        ctx = engine.context(db, user)
        for kind, ids in wanted.items():
            names.update({(kind, i): label for i, label in refs.describe(ctx, kind, sorted(ids)).items()})
    return {row.id: _about(row, names) for row in rows}


def listing(
    db: Session,
    user: User,
    *,
    family: str | None = None,
    before: tuple[date, uuid.UUID] | None = None,
    limit: int = 50,
) -> list[InsightsAchievement]:
    """The latest first."""
    stmt = select(InsightsAchievement).where(
        InsightsAchievement.user_id == user.id, InsightsAchievement.key.in_([k for k, f in KEYS.items() if family in (None, f)])
    )  # fmt: skip
    if before is not None:
        day, last = before
        stmt = stmt.where(or_(InsightsAchievement.reached_on < day,
                              (InsightsAchievement.reached_on == day) & (InsightsAchievement.id < last)))  # fmt: skip
    return list(
        db.scalars(
            stmt.order_by(InsightsAchievement.reached_on.desc(), InsightsAchievement.id.desc()).limit(limit)
        )
    )


def out(db: Session, user: User, rows: Sequence[InsightsAchievement]) -> list[dict[str, Any]]:
    """Achievements for the person themselves. ``drill`` opens the plays of the day (``query.schema.ItemsRequest``)."""
    said = describe(db, user, rows)
    return [
        {
            "id": row.id, "key": row.key, "family": KEYS[row.key], "title": (about := said[row.id]).title, "detail": about.detail,
            "reached_on": row.reached_on, "value": row.value, "basis": row.basis, "seen": row.seen_at is not None,
            "subject": about.subject, "outside": FAMILIES[KEYS[row.key]].outside,
            "drill": {"dataset": "history_days",
                      "period": {"from": row.reached_on.isoformat(), "to": row.reached_on.isoformat()}},
        }
        for row in rows
    ]  # fmt: skip


def summary(db: Session, user: User) -> dict[str, Any]:
    """``{families: {key: how many}, unseen}``."""
    rows = db.execute(
        select(InsightsAchievement.key, func.count(), func.count().filter(InsightsAchievement.seen_at.is_(None)))
        .where(InsightsAchievement.user_id == user.id).group_by(InsightsAchievement.key)
    ).all()  # fmt: skip
    counts = dict.fromkeys(FAMILIES, 0)
    unseen = 0
    for key, n, fresh in rows:
        if key in KEYS:
            counts[KEYS[key]] += n
            unseen += fresh
    return {"families": counts, "unseen": unseen}


def mark_seen(db: Session, user: User, ids: Sequence[uuid.UUID] | None = None) -> int:
    """The person has seen these (None: all of them)."""
    stmt = update(InsightsAchievement).where(InsightsAchievement.user_id == user.id, InsightsAchievement.seen_at.is_(None))  # fmt: skip
    if ids is not None:
        stmt = stmt.where(InsightsAchievement.id.in_(list(ids)))
    result = db.execute(stmt.values(seen_at=utcnow()))
    return int(getattr(result, "rowcount", 0) or 0)


# --- for others ---------------------------------------------------------------------------------------------------------------------


def public(db: Session, sc: HistoryScope) -> list[About]:
    """The counts that what others may see adds up to (``outside.scope_for``), the latest first, dated by the month."""
    h = _History(db, sc)
    if h.span is None or sum(d.plays for d in h.days.values()) < outside.MIN_PLAYS:
        return []
    found = [f for f in (*_added_up(h), *_variety(h)) if FAMILIES[f.family].outside]
    found.sort(key=lambda f: (f.day, f.value or 0, f.key), reverse=True)
    return [About(_count_title(f.family, int(f.value or 0)), "", f"{calendar.month_name[f.day.month]} {f.day.year}", f.day.replace(day=1))
            for f in found]  # fmt: skip


def for_card(
    db: Session, user: User, achievement_id: uuid.UUID, *, outside_only: bool = False, sc: HistoryScope | None = None
) -> About | None:  # fmt: skip
    """What a card about one says (NotFound when it isn't theirs). ``outside_only`` with ``sc``, what others may see: None
    when that doesn't reach it."""
    row = db.get(InsightsAchievement, achievement_id)
    if row is None or row.user_id != user.id or row.key not in KEYS:
        raise NotFound("Achievement not found.")
    about = describe(db, user, [row])[row.id]
    if not outside_only:
        return about
    assert sc is not None
    return next((a for a in public(db, sc) if a.title == about.title), None)
