"""How much of the library is used (spec 58.22).

* :func:`own`: for the person asking, counted while they wait (their plays are theirs alone, so nothing is stored).
* :func:`everybody`: for holders of ``library.manage``, counted by the daily job: how much of the library anybody plays, as
  numbers without names, lists or a way to open them. Left out are people who turned their listening history or Insights
  off, and every play of a private session. With fewer than :data:`MIN_PEOPLE` listeners there is no number at all: with two,
  whoever asks could take their own plays off and be left with the other person's. Every number is rounded before it is kept:
  exact ones from before and after somebody opts out would tell how much only they play.

Nothing here deletes or suggests deleting anything. Suggestions are lists of tracks to play, made by the checks of the group
``suggestions``, which leave out what somebody hid and the versions they don't want suggested.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import Integer, and_, exists, func, or_, select, union_all
from sqlalchemy.orm import Session

from sonara.models import (
    AudioFile,
    DownloadJob,
    ListeningEvent,
    PrivateSession,
    TimeMachineMonth,
    TimeMachineState,
    Track,
    TrackArtist,
    User,
    UserPreferences,
    UserTrackStatistics,
)
from sonara.services import imported_history, private_sessions
from sonara.services.insights import registry
from sonara.services.insights.library import checks
from sonara.services.insights.library.checks import (
    FREQUENT_PLAYS,
    LARGE_BYTES,
    LONG_DAYS,
    NEW_DAYS,
    RARE_PLAYS,
    Reader,
)
from sonara.services.insights.registry import Definition
from sonara.services.timemachine import counting, sealing

__all__ = ["CONVERSION_DAYS", "FEWEST", "MIN_PEOPLE", "SUGGESTIONS", "elsewhere", "everybody", "own"]

MIN_PEOPLE = 3
FEWEST = 20  # of fewer things a rounded number says nothing, and an exact one too much
CONVERSION_DAYS = (1, 7, 30)
MISSING_SHOWN = 6
SUGGESTIONS = tuple(c.key for c in checks.CHECKS.values() if c.group == "suggestions")

registry.define(
    Definition("library_played", "Played tracks", "count",
               "The library's tracks you played at least once, in Sonara or, as far as you let Statistics use it, in an "
               "imported history.", group="library"),
    Definition("albums_opened", "Albums opened", "count",
               "Albums of which you played at least one track. Heard in full are those of which you played every track the "
               "library has.", group="library"),
    Definition("artists_heard", "Artists heard", "count",
               "Artists of whom you played at least one track, also when they are only featured on it.", group="library"),
    Definition("conversion", "Downloads played", "percent",
               "Of the tracks Sonara downloaded because you asked for them, the share you played within so many days. Only "
               "downloads that are at least that old count.",
               "Your listening history in Sonara: plays from before it was turned on, or that were deleted, aren't known.",
               group="library"),
    Definition("used_by_anybody", "Played by anybody", "count",
               "Tracks at least one person on this server played. People who turned their listening history or Insights off "
               f"aren't counted, private sessions neither, and it takes {MIN_PEOPLE} people for a number. Numbers are rounded "
               "to steps of 5 %, so that they don't tell what one person plays.",
               group="library"),
)  # fmt: skip


# --- what is used of the library, whoever played it -----------------------------------------------------------------------


def _used(reader: Reader, plays: Any) -> dict[str, Any]:
    """Tracks, albums and artists against ``plays`` (track_id, plays, last_at), in three reads."""
    db, file = reader.db, AudioFile.__table__
    heard, number = plays.c.track_id.is_not(None), func.coalesce(plays.c.plays, 0)
    old, new = Track.added_at < reader.since(NEW_DAYS), Track.added_at >= reader.since(NEW_DAYS)
    large = file.c.size_bytes >= LARGE_BYTES
    unused = and_(large, old, number <= RARE_PLAYS)

    def many(*where: Any) -> Any:
        return func.count().filter(*where)

    row = db.execute(
        select(
            func.count().label("total"), many(heard).label("played"), many(~heard).label("never_played"),
            many(heard, plays.c.last_at >= reader.since(LONG_DAYS)).label("played_lately"),
            many(heard, plays.c.last_at < reader.since(LONG_DAYS)).label("not_played_lately"),
            many(heard, number >= FREQUENT_PLAYS).label("frequently_played"),
            many(heard, number <= RARE_PLAYS, old).label("rarely_played"),
            many(new).label("new"), many(new, ~heard).label("new_never_played"),
            func.coalesce(func.sum(Track.duration_ms), 0).label("duration_ms"),
            func.coalesce(func.sum(Track.duration_ms).filter(heard), 0).label("played_duration_ms"),
            many(large).label("large"), many(unused).label("large_rarely_played"),
            func.coalesce(func.sum(file.c.size_bytes).filter(unused), 0).label("large_rarely_played_bytes"),
        )
        .select_from(Track)
        .outerjoin(plays, plays.c.track_id == Track.id)
        .outerjoin(file, file.c.id == Track.primary_audio_file_id)
        .where(Track.available.is_(True))
    ).one()._mapping  # fmt: skip
    per_album = (
        select(func.count().label("tracks"), func.count(plays.c.track_id).label("heard"))
        .select_from(Track).outerjoin(plays, plays.c.track_id == Track.id)
        .where(Track.available.is_(True), Track.album_id.is_not(None)).group_by(Track.album_id).subquery()
    )  # fmt: skip
    albums, opened, in_full = db.execute(select(
        func.count(), func.count().filter(per_album.c.heard > 0),
        func.count().filter(per_album.c.heard == per_album.c.tracks),
    ).select_from(per_album)).one()  # fmt: skip
    link = TrackArtist.__table__
    per_artist = (
        select(func.bool_or(heard).label("heard"))
        .select_from(Track).join(link, link.c.track_id == Track.id)
        .outerjoin(plays, plays.c.track_id == Track.id)
        .where(Track.available.is_(True)).group_by(link.c.artist_id).subquery()
    )  # fmt: skip
    artists, known = db.execute(
        select(func.count(), func.count().filter(per_artist.c.heard)).select_from(per_artist)
    ).one()
    return {
        "tracks": {k: int(v) for k, v in row.items() if not k.startswith(("large", "duration", "played_dur"))},
        "duration_ms": {"total": int(row["duration_ms"]), "played": int(row["played_duration_ms"])},
        "albums": {"total": int(albums), "opened": int(opened), "in_full": int(in_full)},
        "artists": {"total": int(artists), "heard": int(known)},
        "large_files": {"total": int(row["large"]), "rarely_played": int(row["large_rarely_played"]),
                        "bytes": int(row["large_rarely_played_bytes"])},
    }  # fmt: skip


# --- one person ------------------------------------------------------------------------------------------------------------


def elsewhere(db: Session, user: User, *, api_key: bool = False) -> dict[str, Any]:
    """What Time Machine knows: music they played that the library doesn't have, and whether their forgotten favorites are
    up to date. It may compute or queue these lists, so it is not for a read-only transaction. None: Time Machine is off."""
    from sonara.services.timemachine import config, forgotten, history, missing, preferences

    if not (config.enabled(db) and preferences.enabled_for(db, user)):
        return {"missing": None, "forgotten_pending": None}
    found = missing.list_missing(db, user, limit=MISSING_SHOWN, api_key=api_key)
    job = forgotten.ensure(db, user, history.scope(db, user))
    shown = [
        {"title": i["reference"]["title"], "artist": i["reference"]["artist"], "plays": i["missing"]["plays"],
         "reason": i["missing"]["reason"], "reason_label": i["missing"]["reason_label"]}
        for i in found["items"]
    ]  # fmt: skip
    return {
        "missing": {"total": found["total"], "pending": found["pending"], "items": shown},
        "forgotten_pending": job is not None,
    }


def own(reader: Reader) -> dict[str, Any]:
    """Everything that can be counted in a read-only transaction."""
    used = _used(reader, reader.own_plays)
    on = reader.forgotten_known
    counts = {key: _tracks(reader, key) for key in SUGGESTIONS if on or key != "explore_again"}
    return {
        **used,
        "forgotten_favorites": _tracks(reader, "forgotten_favorites") if on else None,
        "downloads": _downloads(reader),
        "suggestions": [{"key": key, "tracks": n} for key, n in counts.items() if n],
    }


def _tracks(reader: Reader, check: str) -> int:
    where = checks.condition(reader, checks.get(check))
    return int(reader.db.scalar(select(func.count(Track.id)).where(where)) or 0)


def _downloads(reader: Reader, *, anybody: Any = None) -> dict[str, Any]:
    """Downloads somebody asked for that arrived, and how soon they were played. First plays are those in Sonara: an
    imported history would let a track have been played before it came. ``anybody``: the ids of the people counted, and
    their plays instead of one person's."""
    db, job, event, month = reader.db, DownloadJob, ListeningEvent, TimeMachineMonth
    asked = [job.state == "completed", job.media == "audio", job.finished_at.is_not(None)]
    if anybody is None:
        asked.append(job.requested_by_id == reader.person.id)
        listeners = [event.user_id == reader.person.id]
        plays: Any = reader.own_plays
    else:
        asked.append(job.requested_by_id.in_(anybody.people))
        listeners = [event.user_id.in_(anybody.people), private_sessions.exclude()]
        plays = anybody.plays
    got = (
        select(job.result_track_id.label("track_id"), func.min(job.finished_at).label("at"))
        .join(Track, Track.id == job.result_track_id)
        .where(*asked, Track.available.is_(True)).group_by(job.result_track_id).subquery()
    )  # fmt: skip
    first = (
        select(func.min(event.started_at))
        .where(event.track_id == got.c.track_id, event.started_at >= got.c.at, counting.is_play(event),
               event.origin.is_(None), *listeners)
        .scalar_subquery()
    )  # fmt: skip
    summed = (  # plays that are only left in sums: the first one of each month is known
        select(func.min(month.first_at))
        .where(month.track_id == got.c.track_id, month.first_at >= got.c.at, month.sealed, month.source_key == "native",
               *([month.user_id == reader.person.id] if anybody is None else
                 [month.user_id.in_(anybody.people), private_sessions.exclude(month.first_at, month.user_id)]))
        .scalar_subquery()
    )  # fmt: skip
    each = select(
        got.c.at,
        func.least(first, summed).label("first"),
        exists().where(plays.c.track_id == got.c.track_id).label("played"),
    ).subquery()
    wait = func.extract("epoch", each.c.first - each.c.at)
    columns = [func.count(), func.count().filter(or_(each.c.played, each.c.first.is_not(None))),
               func.percentile_cont(0.5).within_group(wait)]  # fmt: skip
    for days in CONVERSION_DAYS:
        due = each.c.at <= reader.now - timedelta(days=days)
        columns += [func.count().filter(due), func.count().filter(due, wait <= days * 86_400)]
    total, played, median, *within = db.execute(select(*columns).select_from(each)).one()
    return {
        "total": int(total), "played": int(played),
        "within": [{"days": days, "of": int(within[2 * n]), "played": int(within[2 * n + 1])}
                   for n, days in enumerate(CONVERSION_DAYS)],
        "median_wait_s": None if median is None else round(float(median)),
    }  # fmt: skip


# --- the whole server, without names ------------------------------------------------------------------------------------------


class _Anybody:
    """The people who are counted, and what they played together: ``plays`` (track_id, plays, last_at)."""

    def __init__(self, db: Session) -> None:
        prefs, own, event = UserPreferences, UserTrackStatistics, ListeningEvent
        off = exists().where(
            prefs.user_id == User.id, prefs.preferences["insights"]["enabled"].astext == "false"
        )
        known = exists().where(own.user_id == User.id, own.play_count > 0)
        people = list(db.scalars(
            select(User.id).where(User.is_active.is_(True), User.history_enabled.is_(True), ~off, known)))  # fmt: skip
        # What is kept per person and track knows nothing of private sessions, nor where a play came from. Whoever had a
        # private session, or left imported history out of Insights, is counted from their single plays.
        had = select(PrivateSession.user_id).where(PrivateSession.user_id.in_(people)).distinct()
        native = {i for i in people if _leaves_imports_out(db, i)}
        single = native | set(db.scalars(had))
        plain = [i for i in people if i not in single]
        counts = [event.user_id.in_(single), counting.is_play(event), event.track_id.is_not(None),
                  or_(event.origin.is_(None), event.user_id.not_in(native)), private_sessions.exclude()]  # fmt: skip
        # somebody whose plays all stay out is nobody the numbers could hide among
        heard = set(db.scalars(select(event.user_id).where(*counts).distinct())) if single else set()
        self.people: list[uuid.UUID] = [*plain, *heard]
        kept = select(own.track_id, own.play_count.label("plays"), own.last_played_at.label("at")).where(
            own.user_id.in_(plain), own.play_count > 0)  # fmt: skip
        counted = (
            select(event.track_id, func.count().cast(Integer).label("plays"), func.max(event.started_at).label("at"))
            .where(*counts).group_by(event.track_id)
        )  # fmt: skip
        parts = [kept, counted] if single else [kept]
        state = TimeMachineState
        old = list(
            db.scalars(
                select(state.user_id).where(state.user_id.in_(single), state.sealed_before.is_not(None))
            )
        )
        if old:
            summed = sealing.anybodys(old, native)
            parts.append(summed)
            self.people += [
                i
                for i in old
                if i not in heard and db.execute(sealing.anybodys([i], native).limit(1)).first()
            ]
        both = union_all(*parts).subquery()
        self.plays = (
            select(both.c.track_id, func.sum(both.c.plays).label("plays"), func.max(both.c.at).label("last_at"))
            .group_by(both.c.track_id).subquery("anybodys_plays")
        )  # fmt: skip


def _leaves_imports_out(db: Session, user_id: uuid.UUID) -> bool:
    prefs = imported_history.get(db, user_id)
    return not prefs.includes("statistics") or bool(prefs.excluded_source_ids)


def _exactly(reader: Reader) -> dict[str, Any]:
    """What people who may be counted use together. Never shown or kept like this: :func:`everybody`."""
    who = _Anybody(reader.db)
    if len(who.people) < MIN_PEOPLE:
        return {"enough": False}
    return {"enough": True, "people": len(who.people), **_used(reader, who.plays),
            "downloads": _downloads(reader, anybody=who)}  # fmt: skip


def about(value: float, of: float) -> int | None:
    """``value`` in steps of a twentieth of what it is part of, and of at least five; None with too few for that."""
    if of < FEWEST:
        return None
    step = max(5.0, of / 20)
    return round(min(of, round(value / step) * step))


def roughly(value: float) -> int:
    """Two digits that count: 1,234 is 1,200."""
    return int(float(f"{value:.1e}"))


def everybody(reader: Reader) -> dict[str, Any]:
    """``{"people": …, "enough": …}`` and, with enough people, what they use together, rounded."""
    found = _exactly(reader)
    if not found["enough"]:
        return found
    tracks, albums, artists = found["tracks"], found["albums"], found["artists"]
    length, large, got = found["duration_ms"], found["large_files"], found["downloads"]
    total = tracks["total"]
    played = about(tracks["played"], total)
    return {
        "enough": True,
        "people": found["people"],
        "tracks": {
            "total": total, "played": played, "never_played": None if played is None else total - played,
            "frequently_played": about(tracks["frequently_played"], total),
            "rarely_played": about(tracks["rarely_played"], total),
            "new": tracks["new"], "new_never_played": about(tracks["new_never_played"], tracks["new"]),
        },
        "duration_ms": {"total": length["total"],
                        "played": None if played is None else about(length["played"], length["total"])},
        "albums": {"total": albums["total"], "opened": about(albums["opened"], albums["total"]),
                   "in_full": about(albums["in_full"], albums["total"])},
        "artists": {"total": artists["total"], "heard": about(artists["heard"], artists["total"])},
        "large_files": {"total": large["total"], "rarely_played": about(large["rarely_played"], large["total"]),
                        "bytes": None if large["total"] < FEWEST else roughly(large["bytes"])},
        "downloads": None if got["total"] < FEWEST else {
            "total": about(got["total"], got["total"] * 1.05), "played": about(got["played"], got["total"]),
            "within": [{"days": w["days"], "of": about(w["of"], got["total"]),
                        "played": None if w["of"] < FEWEST else about(w["played"], w["of"])} for w in got["within"]],
            "median_wait_s": None if got["median_wait_s"] is None else roughly(got["median_wait_s"])},
    }  # fmt: skip
