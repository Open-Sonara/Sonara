"""Rewind reports: periods, story cards, the listening personality, the archive and Rewind playlists.

Everything comes from the user's own listening history on this server. Cards appear only when there is enough
data for them; nothing is estimated, and nobody is compared with anyone. Reports of periods that are over are
stored the first time they are built and stay the same until the user regenerates them.

Imported listening history (Phase 38) counts unless the person's ``history.imported`` preference leaves it out of
Rewind (every reader here runs with the ``rewind`` scope of :mod:`sonara.services.imported_history`). A report's
``coverage`` says what its numbers are made of and whether the period is incomplete; importing history that overlaps
a stored report marks it ``stale`` (:func:`mark_stale`) instead of rewriting it: regenerating it ("Update with
imported history") rebuilds it and clears the mark. Years from 1970 are accepted (imported history is older than
Sonara).
"""

from __future__ import annotations

import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Date, and_, cast, distinct, extract, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Album, Artist, ListeningEvent, RewindReport, Track, User
from sonara.services import imported_history
from sonara.services import statistics as stats
from sonara.services.library.catalog import role_ids

KINDS = ("week", "month", "quarter", "year", "lifetime", "custom")
STORED_KINDS = ("week", "month", "quarter", "year")
REPORT_VERSION = 2  # 2: personality reasons list only the patterns that met their thresholds
MIN_PLAYS = 5  # below this a period has no Rewind at all
MAX_CUSTOM_DAYS = 3660
NIGHT_HOURS = (22, 23, 0, 1, 2, 3)
ELECTRONIC = ("electronic", "house", "techno", "trance", "edm", "drum and bass", "dubstep", "ambient", "synth",
              "electro", "idm", "breakbeat", "uk garage", "downtempo")  # fmt: skip
SOUNDTRACK = ("soundtrack", "score", "film", "video game", "anime", "musical")
_UTC = ZoneInfo("UTC")
_WEEK = re.compile(r"^(\d{4})-W(\d{2})$")
_QUARTER = re.compile(r"^(\d{4})-Q([1-4])$")
_MONTH = re.compile(r"^(\d{4})-(\d{2})$")
_YEAR = re.compile(r"^(\d{4})$")
_CUSTOM = re.compile(r"^(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")


# --- periods ------------------------------------------------------------------------------------------------------


def user_zone(user: User, tz: str | None = None) -> ZoneInfo:
    prefs = user.preferences
    return stats.zone(tz or (prefs.timezone if prefs is not None else None))


def _bounds(key: str, first: date, after: date, tz: ZoneInfo, today: date) -> stats.Period:
    last = min(after - timedelta(days=1), max(today, first))
    start = datetime.combine(first, datetime.min.time(), tzinfo=tz).astimezone(_UTC)
    end = datetime.combine(after, datetime.min.time(), tzinfo=tz).astimezone(_UTC)
    return stats.Period(key, start, end, tz, first, last)


def parse(
    db: Session, user: User, key: str, tz: ZoneInfo, *, now: datetime | None = None
) -> tuple[str, stats.Period]:
    """(kind, period) for ``2026``, ``2026-Q4``, ``2026-11``, ``2026-W47``, ``all`` or ``2026-01-01..2026-03-31``."""
    now = now or utcnow()
    today = now.astimezone(tz).date()

    def year_ok(year: int) -> int:
        if not stats.MIN_YEAR <= year <= stats.MAX_YEAR:
            raise ValidationFailed({"period": ["year out of range"]})
        return year

    try:
        if key == "all":
            return "lifetime", stats.period(db, user, range_="all", tz=tz.key, now=now)
        if m := _YEAR.match(key):
            year = year_ok(int(m[1]))
            return "year", _bounds(key, date(year, 1, 1), date(year + 1, 1, 1), tz, today)
        if m := _QUARTER.match(key):
            year, quarter = year_ok(int(m[1])), int(m[2])
            first = date(year, 3 * quarter - 2, 1)
            after = date(year + 1, 1, 1) if quarter == 4 else date(year, 3 * quarter + 1, 1)
            return "quarter", _bounds(key, first, after, tz, today)
        if m := _MONTH.match(key):
            year, month = year_ok(int(m[1])), int(m[2])
            if not 1 <= month <= 12:
                raise ValidationFailed({"period": ["month must be 01-12"]})
            after = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
            return "month", _bounds(key, date(year, month, 1), after, tz, today)
        if m := _WEEK.match(key):
            first = date.fromisocalendar(year_ok(int(m[1])), int(m[2]), 1)
            return "week", _bounds(key, first, first + timedelta(days=7), tz, today)
        if m := _CUSTOM.match(key):
            first, last = date.fromisoformat(m[1]), date.fromisoformat(m[2])
            if last < first or (last - first).days >= MAX_CUSTOM_DAYS:
                raise ValidationFailed(
                    {"period": ["the range must run forwards and cover at most ten years"]}
                )
            year_ok(first.year)
            return "custom", _bounds(key, first, last + timedelta(days=1), tz, max(today, last))
    except ValueError as exc:
        raise ValidationFailed({"period": ["not a valid date"]}) from exc
    raise ValidationFailed(
        {"period": ["use 2026, 2026-Q4, 2026-11, 2026-W47, all or 2026-01-01..2026-03-31"]}
    )


def previous(kind: str, p: stats.Period) -> stats.Period | None:
    """The period of the same kind (or length) just before ``p``."""
    if p.start is None:
        return None
    if kind == "year":
        first = date(p.first_day.year - 1, 1, 1)
        return _bounds("previous", first, date(p.first_day.year, 1, 1), p.tz, first + timedelta(days=400))
    if kind in ("month", "quarter"):
        months = 1 if kind == "month" else 3
        y, m = p.first_day.year, p.first_day.month - months
        while m < 1:
            y, m = y - 1, m + 12
        first = date(y, m, 1)
        return _bounds("previous", first, p.first_day, p.tz, p.first_day)
    length = (p.end - p.start).days or 1
    first = p.first_day - timedelta(days=length)
    return _bounds("previous", first, p.first_day, p.tz, p.first_day)


def finished(p: stats.Period, now: datetime | None = None) -> bool:
    return p.start is not None and p.end <= (now or utcnow())


# --- snapshots ----------------------------------------------------------------------------------------------------


def track_cards(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """What a report shows of tracks, kept as it was when the report was made."""
    if not ids:
        return {}
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for track in db.scalars(select(Track).where(Track.id.in_(set(ids)))):
        names = dict(
            db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(role_ids(track, "primary")))).all()
        )
        album = track.album
        out[track.id] = {
            "id": str(track.id), "title": track.title, "artists": [names[i] for i in role_ids(track, "primary") if i in names],
            "album": album.title if album else None, "album_id": str(album.id) if album else None,
            "artwork_id": str(album.artwork_id) if album and album.artwork_id else None, "year": track.release_year,
        }  # fmt: skip
    return out


def _artist_card(artist: Artist) -> dict[str, Any]:
    return {"id": str(artist.id), "name": artist.name,
            "artwork_id": str(artist.artwork_id) if getattr(artist, "artwork_id", None) else None}  # fmt: skip


def _album_card(album: Album, artist_names: dict[uuid.UUID, str]) -> dict[str, Any]:
    return {"id": str(album.id), "title": album.title, "artist": artist_names.get(album.album_artist_id),
            "artwork_id": str(album.artwork_id) if album.artwork_id else None, "year": album.release_year}  # fmt: skip


# --- building blocks ----------------------------------------------------------------------------------------------


def _counted(user: User, p: stats.Period) -> list[Any]:
    return [*stats._where(user, p), ListeningEvent.counted.is_(True)]


def _decades(db: Session, user: User, p: stats.Period) -> list[tuple[int, int]]:
    decade = (Track.release_year // 10) * 10
    rows = db.execute(
        select(decade, func.count())
        .select_from(ListeningEvent)
        .join(Track, Track.id == ListeningEvent.track_id)
        .where(*_counted(user, p), Track.release_year.is_not(None))
        .group_by(decade)
        .order_by(func.count().desc(), decade)
    ).all()
    return [(int(d), int(n)) for d, n in rows if d is not None]


def _first_last(db: Session, user: User, p: stats.Period, last: bool) -> tuple[uuid.UUID, datetime] | None:
    order = ListeningEvent.started_at.desc() if last else ListeningEvent.started_at
    row = db.execute(select(ListeningEvent.track_id, ListeningEvent.started_at)
                     .where(*_counted(user, p), ListeningEvent.track_id.is_not(None)).order_by(order).limit(1)).first()  # fmt: skip
    return (row[0], row[1]) if row and row[0] else None


def _repeat_day(db: Session, user: User, p: stats.Period) -> tuple[uuid.UUID, date, int] | None:
    day = cast(stats._local(p), Date)
    row = db.execute(
        select(ListeningEvent.track_id, day, func.count())
        .where(*_counted(user, p), ListeningEvent.track_id.is_not(None))
        .group_by(ListeningEvent.track_id, day)
        .order_by(func.count().desc(), day)
        .limit(1)
    ).first()
    return (row[0], row[1], int(row[2])) if row and row[0] is not None else None


def _albums_discovered(db: Session, user: User, p: stats.Period) -> int:
    first = (
        select(func.min(ListeningEvent.started_at).label("first_at"))
        .join(Track, Track.id == ListeningEvent.track_id)
        .where(*stats._ever(user), ListeningEvent.counted.is_(True), Track.album_id.is_not(None))
        .group_by(Track.album_id)
        .subquery()
    )
    conds = [first.c.first_at < p.end] + ([first.c.first_at >= p.start] if p.start is not None else [])
    return int(db.scalar(select(func.count()).select_from(first).where(*conds)) or 0)


def _night_share(db: Session, user: User, p: stats.Period, plays: int) -> float:
    night = db.scalar(
        select(func.count()).where(*_counted(user, p), extract("hour", stats._local(p)).in_(NIGHT_HOURS))
    )
    return round((night or 0) / plays, 4) if plays else 0.0


def _completed_albums(db: Session, user: User, p: stats.Period) -> int:
    """Albums (5+ tracks) of which the user played at least 80% of the tracks in the period."""
    played = (
        select(Track.album_id.label("album_id"), func.count(distinct(Track.id)).label("played"))
        .select_from(ListeningEvent)
        .join(Track, Track.id == ListeningEvent.track_id)
        .where(*_counted(user, p), Track.album_id.is_not(None))
        .group_by(Track.album_id)
        .subquery()
    )
    sizes = (
        select(Track.album_id.label("album_id"), func.count().label("size"))
        .group_by(Track.album_id)
        .subquery()
    )
    return int(db.scalar(
        select(func.count()).select_from(played).join(sizes, sizes.c.album_id == played.c.album_id)
        .where(sizes.c.size >= 5, played.c.played >= sizes.c.size * 0.8)
    ) or 0)  # fmt: skip


def _genre_play_share(db: Session, user: User, p: stats.Period, words: tuple[str, ...], plays: int) -> float:
    """The share of the period's plays whose track has an (effective) genre whose name contains one of ``words``."""
    from sonara.models import Genre, TrackGenre
    from sonara.services.metadata.genres import USER_SOURCE

    if not plays:
        return 0.0
    chosen = aliased(TrackGenre)
    override = (
        select(chosen.track_id)
        .where(chosen.track_id == TrackGenre.track_id, chosen.source == USER_SOURCE)
        .exists()
    )
    matching = (
        select(TrackGenre.track_id)
        .join(Genre, Genre.id == TrackGenre.genre_id)
        .where(or_(*[func.lower(Genre.name).contains(w, autoescape=True) for w in words]),
               (TrackGenre.source == USER_SOURCE) | ~override)
    )  # fmt: skip
    n = db.scalar(select(func.count()).where(*_counted(user, p), ListeningEvent.track_id.in_(matching))) or 0
    return round(n / plays, 4)


# --- personality --------------------------------------------------------------------------------------------------

PERSONALITIES = {
    "night_owl": "The Night Owl",
    "genre_explorer": "The Genre Explorer",
    "nostalgic_listener": "The Nostalgic Listener",
    "repeat_button": "The Repeat Button",
    "soundtrack_collector": "The Soundtrack Collector",
    "electronic_dreamer": "The Electronic Dreamer",
    "album_completionist": "The Album Completionist",
    "time_traveler": "The Musical Time Traveler",
}
# What makes each one: a pattern counts when its value reaches the threshold.
NIGHT_SHARE = 0.35
GENRE_COUNT, GENRE_BALANCE = 12, 0.75
NOSTALGIA_SHARE, NOSTALGIA_YEARS = 0.4, 20
TOP_TRACK_SHARE, DAY_REPEATS = 0.1, 10
SOUNDTRACK_SHARE = 0.25
ELECTRONIC_SHARE = 0.4
COMPLETED_ALBUMS = 3
DECADES_10PCT = 4
MIN_PERSONALITY_PLAYS = 20


def _pct(value: float) -> str:
    return f"{round(value * 100)}%"


def personality(metrics: dict[str, Any]) -> dict[str, Any] | None:
    """An entertainment label for the strongest listening pattern, explained by the patterns that actually met
    their thresholds (and only those). Not a psychological assessment; None when no pattern stands out."""
    if metrics["plays"] < MIN_PERSONALITY_PLAYS:
        return None
    candidates: list[tuple[float, str, str, list[str]]] = []  # (strength, code, summary, reasons)
    night = float(metrics["night_share"])
    if night >= NIGHT_SHARE:
        summary = ("Most of your listening happens late at night." if night > 0.5
                   else "More than a third of your plays happen late at night.")  # fmt: skip
        candidates.append((night / NIGHT_SHARE, "night_owl", summary, [
            f"{_pct(night)} of your plays were between 10 pm and 4 am (35% or more makes a Night Owl)."]))  # fmt: skip
    count, balance = int(metrics["genre_count"]), metrics["genre_diversity"]
    if balance is not None and count >= GENRE_COUNT and balance >= GENRE_BALANCE:
        candidates.append((min(count / GENRE_COUNT, balance / GENRE_BALANCE), "genre_explorer",
                           "You spread your listening over many genres.", [
            f"You listened to {count} genres (12 or more counts).",
            f"Your plays were spread evenly across them: a balance of {balance:.2f} out of 1 (0.75 or more counts).",
        ]))  # fmt: skip
    nostalgia = float(metrics["nostalgia_share"])
    if nostalgia >= NOSTALGIA_SHARE:
        cutoff = metrics.get("nostalgia_cutoff")
        older = f"released in {cutoff} or earlier" if cutoff else f"{NOSTALGIA_YEARS} or more years old"
        candidates.append((nostalgia / NOSTALGIA_SHARE, "nostalgic_listener",
                           "You keep coming back to music from decades ago.", [
            f"{_pct(nostalgia)} of your plays of music with a known release year were of songs {older} "
            "(40% or more counts)."]))  # fmt: skip
    top_share, day_repeats = float(metrics["top_track_share"]), int(metrics["max_day_repeats"])
    repeat_reasons = []
    if top_share >= TOP_TRACK_SHARE:
        repeat_reasons.append(f"Your top track made up {_pct(top_share)} of your plays (10% or more counts).")
    if day_repeats >= DAY_REPEATS:
        repeat_reasons.append(f"You played one song {day_repeats} times in a single day (10 or more counts).")
    if repeat_reasons:
        candidates.append((max(top_share / TOP_TRACK_SHARE, day_repeats / DAY_REPEATS), "repeat_button",
                           "When you love a song, you play it again. And again.", repeat_reasons))  # fmt: skip
    soundtrack = float(metrics["soundtrack_share"])
    if soundtrack >= SOUNDTRACK_SHARE:
        summary = ("Most of your listening is film, game and show music." if soundtrack > 0.5
                   else "Film, game and show music is a big part of your listening.")  # fmt: skip
        candidates.append((soundtrack / SOUNDTRACK_SHARE, "soundtrack_collector", summary, [
            f"{_pct(soundtrack)} of your plays were soundtracks and scores (25% or more counts)."]))  # fmt: skip
    electronic = float(metrics["electronic_share"])
    if electronic >= ELECTRONIC_SHARE:
        summary = ("Most of your listening is electronic music." if electronic > 0.5
                   else "Electronic music is a big part of your listening.")  # fmt: skip
        candidates.append((electronic / ELECTRONIC_SHARE, "electronic_dreamer", summary, [
            f"{_pct(electronic)} of your plays were electronic music (40% or more counts)."]))  # fmt: skip
    albums = int(metrics["completed_albums"])
    if albums >= COMPLETED_ALBUMS:
        candidates.append((albums / COMPLETED_ALBUMS, "album_completionist",
                           "You play whole albums, not just the singles.", [
            f"You played at least 80% of the tracks of {albums} albums with five or more tracks "
            "(3 or more counts)."]))  # fmt: skip
    decades = int(metrics["decades_10pct"])
    if decades >= DECADES_10PCT:
        candidates.append((decades / DECADES_10PCT, "time_traveler", "Your listening spans many decades.", [
            f"{decades} different decades each made up at least 10% of your plays of music with a known release "
            "year (4 or more counts)."]))  # fmt: skip
    if not candidates:
        return None
    candidates.sort(key=lambda c: (-c[0], c[1]))
    _strength, code, summary, reasons = candidates[0]
    runner = candidates[1][1] if len(candidates) > 1 else None
    return {"code": code, "name": PERSONALITIES[code], "summary": summary, "reasons": reasons,
            "runner_up": {"code": runner, "name": PERSONALITIES[runner]} if runner else None,
            "note": "Just for fun: based only on your listening patterns, not a personality test."}  # fmt: skip


def _rewind_prefs(user: User) -> dict[str, Any]:
    prefs = user.preferences
    rewind = (prefs.preferences or {}).get("rewind") if prefs is not None else None
    return rewind if isinstance(rewind, dict) else {}


def show_personality(user: User) -> bool:
    """False when the user chose to hide the listening personality (``preferences.rewind.show_personality``)."""
    return _rewind_prefs(user).get("show_personality") is not False


def hidden_cards(user: User) -> set[str]:
    """Insights the user turned off (``preferences.rewind.hidden_cards``): version cards, Phase 35 collection cards
    (``collection_insights``), Phase 36 quality cards (``quality_insights.cards``) and Phase 37 Watch cards
    (``watch_insights``)."""
    from sonara.services.collections.insights import CARDS as COLLECTION_CARDS
    from sonara.services.quality.insights import QUALITY_CARDS
    from sonara.services.watch.insights import CARDS as WATCH_CARDS

    raw = _rewind_prefs(user).get("hidden_cards")
    allowed = {*VERSION_CARDS, *COLLECTION_CARDS, *QUALITY_CARDS, *WATCH_CARDS}
    return {c for c in raw if isinstance(c, str) and c in allowed} if isinstance(raw, list) else set()


def _present(user: User, data: dict[str, Any]) -> dict[str, Any]:
    """A report as the user sees it: without the personality when they hid it, and without the version and
    collection insights they turned off (all stay stored, so turning them back on shows them again)."""
    hidden = hidden_cards(user)
    if hidden and isinstance(data.get("cards"), list):
        data = {
            **data,
            "cards": [c for c in data["cards"] if not (isinstance(c, dict) and c.get("type") in hidden)],
        }
    if hidden and isinstance(data.get("collection_insights"), list):
        data = {**data, "collection_insights": [c for c in data["collection_insights"]
                                                if not (isinstance(c, dict) and c.get("type") in hidden)]}  # fmt: skip
    quality = data.get("quality_insights")
    if isinstance(quality, dict) and isinstance(quality.get("cards"), list):
        from sonara.services.quality.insights import LIBRARY_CARDS, NO_PERMISSION

        # library cards are about the shared library: a stored report shows them only while the person has quality.use
        drop = hidden | (set() if user.has_permission("quality.use") else set(LIBRARY_CARDS))
        if drop:
            cards = [c for c in quality["cards"] if not (isinstance(c, dict) and c.get("type") in drop)]
            library = quality.get("library") if user.has_permission("quality.use") else {
                "available": False, "reason": NO_PERMISSION}  # fmt: skip
            data = {**data, "quality_insights": {**quality, "cards": cards, "library": library}}
    if hidden and isinstance(data.get("watch_insights"), dict):
        from sonara.services.watch.insights import without

        data = {**data, "watch_insights": without(data["watch_insights"], hidden)}
    data = {**data, "hidden_cards": sorted(hidden)}
    if show_personality(user):
        return {**data, "personality_hidden": False}
    return {**data, "personality": None, "personality_hidden": True}


# --- the report ---------------------------------------------------------------------------------------------------


@imported_history.serving("rewind")
def build(db: Session, user: User, kind: str, p: stats.Period) -> dict[str, Any]:
    t = stats.totals(db, user, p)
    cov = stats.coverage(db, user, p, listening_ms=t["listening_ms"])
    base: dict[str, Any] = {"version": REPORT_VERSION, "kind": kind, "period": _period_json(p), "totals": t,
                            "available": t["plays"] >= MIN_PLAYS, "cards": [], "personality": None,
                            "coverage": _coverage_json(cov)}  # fmt: skip
    if not base["available"]:
        return base
    cards: list[dict[str, Any]] = base["cards"]
    prev = previous(kind, p)
    prev_totals = stats.totals(db, user, prev) if prev is not None else None
    has_prev = prev_totals is not None and prev_totals["plays"] >= MIN_PLAYS
    cards.append({"type": "listening_time", "minutes": t["listening_ms"] // 60_000,
                  "hours": round(t["listening_ms"] / 3_600_000, 1),
                  "previous_minutes": prev_totals["listening_ms"] // 60_000 if has_prev and prev_totals else None,
                  # plays imported without a duration count as plays but add no minutes (said on the card)
                  "unknown_duration_plays": cov["unknown_duration_plays"],
                  "estimated_minutes": cov["estimated_listening_ms"] // 60_000
                  if cov["estimated_listening_ms"] is not None else None})  # fmt: skip
    cards.append({"type": "variety", "tracks": t["tracks"], "artists": t["artists"], "albums": t["albums"]})
    if kind != "lifetime" and (discovered := _albums_discovered(db, user, p)):
        cards.append({"type": "albums_discovered", "count": discovered})

    top = stats.top_tracks(db, user, p, limit=5)
    snapshots = track_cards(db, [s.track_id for s in top])
    if top and top[0].plays >= 2:
        cards.append({"type": "top_track", "track": snapshots.get(top[0].track_id), "plays": top[0].plays,
                      "runners_up": [{"track": snapshots.get(s.track_id), "plays": s.plays} for s in top[1:]]})  # fmt: skip
    artists = stats.top_artists(db, user, p, limit=5)
    if artists and artists[0]["plays"] >= 2:
        cards.append({"type": "top_artist", "artist": _artist_card(artists[0]["artist"]), "plays": artists[0]["plays"],
                      "runners_up": [{"artist": _artist_card(a["artist"]), "plays": a["plays"]} for a in artists[1:]]})  # fmt: skip
    albums = stats.top_albums(db, user, p, limit=5)
    if albums and albums[0]["plays"] >= 2:
        ids = {a["album"].album_artist_id for a in albums}
        names = dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).all())
        cards.append({"type": "top_album", "album": _album_card(albums[0]["album"], names), "plays": albums[0]["plays"],
                      "runners_up": [{"album": _album_card(a["album"], names), "plays": a["plays"]} for a in albums[1:]]})  # fmt: skip
    genre_stats = stats.genres(db, user, p, limit=20)
    genre_items = genre_stats["items"]
    if genre_items and genre_items[0]["plays"] >= 3:
        cards.append({"type": "top_genre", "genre": genre_items[0]["genre"].name, "share": genre_items[0]["share"],
                      "others": [{"genre": g["genre"].name, "share": g["share"]} for g in genre_items[1:5]]})  # fmt: skip
    decades = _decades(db, user, p)
    decade_total = sum(n for _, n in decades)
    if decades and decade_total >= 5:
        cards.append(
            {
                "type": "top_decade",
                "decade": f"{decades[0][0]}s",
                "share": round(decades[0][1] / decade_total, 4),
            }
        )
    streak = stats.streaks(db, user, p)["longest_streak"]
    if streak["days"] >= 2:
        cards.append({"type": "longest_streak", **streak})
    busiest = stats.busiest_day(db, user, p)  # any length: lifetime and long custom ranges too
    if busiest and p.days > 1:
        cards.append({"type": "busiest_day", "date": busiest["key"], "minutes": busiest["listening_ms"] // 60_000,
                      "plays": busiest["plays"]})  # fmt: skip
    hours = stats.history(db, user, p, "hour")
    if (peak := stats._peak(hours)) is not None:
        cards.append({"type": "top_hour", "hour": int(peak)})
    for card_type, last in (("first_track", False), ("last_track", True)):
        found = _first_last(db, user, p, last)
        if found:
            cards.append({"type": card_type, "track": track_cards(db, [found[0]]).get(found[0]),
                          "played_at": found[1].isoformat()})  # fmt: skip
    repeat = _repeat_day(db, user, p)
    if repeat and repeat[2] >= 3:
        cards.append({"type": "repeat_day", "track": track_cards(db, [repeat[0]]).get(repeat[0]),
                      "date": repeat[1].isoformat(), "plays": repeat[2]})  # fmt: skip
    if has_prev and prev is not None:
        before = {a["artist"].id: a["plays"] for a in stats.top_artists(db, user, prev, limit=200)}
        rising = max(((a, a["plays"] - before.get(a["artist"].id, 0)) for a in stats.top_artists(db, user, p, limit=200)),
                     key=lambda x: (x[1], x[0]["plays"]), default=None)  # fmt: skip
        if rising and rising[1] >= 3:
            cards.append({"type": "rising_artist", "artist": _artist_card(rising[0]["artist"]), "plays": rising[0]["plays"],
                          "previous_plays": before.get(rising[0]["artist"].id, 0)})  # fmt: skip
        shift = _genre_shift(db, user, p, prev, genre_items)
        if shift:
            cards.append(shift)
    if kind != "lifetime":
        newcomers = [d for d in stats.discoveries(db, user, p, limit=200) if d["plays"] >= 3]
        newcomers.sort(key=lambda d: -d["plays"])
        if newcomers:
            cards.append({"type": "new_favorites",
                          "artists": [{"artist": _artist_card(d["artist"]), "plays": d["plays"]} for d in newcomers[:5]]})  # fmt: skip
    cards.extend(version_cards(db, user, p))
    # Phase 41: Sonara Time Machine's stored milestones inside the period (none while Time Machine is off)
    from sonara.services.timemachine.milestones import rewind_card as milestones_card

    if (milestones := milestones_card(db, user, p.first_day, p.last_day)) is not None:
        cards.append(milestones)
    # Phase 35: what the person completed collecting, apart from the listening cards (never "collections": that
    # key is Rewind's playlists)
    from sonara.services.collections.insights import collection_cards

    base["collection_insights"] = collection_cards(db, user, p)
    # Phase 36: library quality changes and (only for plays that recorded it, from 1.8.0 on) delivered quality
    from sonara.services.quality.insights import for_period as quality_insights

    base["quality_insights"] = quality_insights(db, user, p.start, p.end)
    # Phase 37: Sonara Watch (discovery, acquisition and playback kept apart; None without Watch activity)
    from sonara.services.watch.insights import rewind_cards as watch_cards

    base["watch_insights"] = watch_cards(db, user.id, p.first_day, p.last_day, zone=p.tz)
    metrics = _metrics(db, user, p, t, top, genre_stats, decades, repeat)
    base["metrics"] = metrics
    base["personality"] = personality(metrics)
    return base


VERSION_CARDS = ("top_composition", "version_mix", "top_original", "top_cover", "favorite_cover_artist",
                 "favorite_remix", "favorite_remixer", "most_versions")  # fmt: skip


def version_cards(db: Session, user: User, p: stats.Period) -> list[dict[str, Any]]:
    """Insights about versions (Phase 18, completed in Phase 33): the song played most across its versions, the
    share of listening that went to alternative recordings and the favorite kind of version, the most-played
    original and cover, the favorite cover artist, remix and remixer, and the song with the most versions the
    listener played or liked in the period. Only cards with real data are made.

    Songs follow the statistics rule: a recording counts for the compositions it has a **confirmed** link to (a
    mashup for each). Cover artists are credited like artist statistics (``stats.credited_artists``)."""
    from sonara.models import Composition, Favorite, RecordingArtistCredit
    from sonara.services.versions import detect
    from sonara.services.versions import service as versions

    per_track = stats.per_track(db, user, p)
    plays = {s.track_id: s.plays for s in per_track if s.plays > 0}
    if not plays:
        return []
    listened = {s.track_id: s.listening_ms for s in per_track if s.listening_ms > 0}
    ids = list(plays)
    kinds = versions.active_types(db, list({*ids, *listened}))
    works = stats.confirmed_compositions(db, ids)
    names = versions.types_map(db)

    def type_name(slug: str) -> str:
        return (
            names[slug].name if slug in names else detect.NAMES.get(slug, slug.replace("_", " ").capitalize())
        )

    cards: list[dict[str, Any]] = []
    per_work: dict[uuid.UUID, dict[uuid.UUID, int]] = defaultdict(dict)
    for track_id, count in plays.items():
        for work_id in works.get(track_id, []):
            per_work[work_id][track_id] = count
    multi = [(w, tracks) for w, tracks in per_work.items() if len(tracks) >= 2]
    if multi:
        work_id, tracks = max(multi, key=lambda item: (sum(item[1].values()), len(item[1])))
        work = db.get(Composition, work_id)
        if work is not None:
            ranked = sorted(tracks.items(), key=lambda kv: -kv[1])
            snaps = track_cards(db, [t for t, _ in ranked])
            cards.append({"type": "top_composition", "composition_id": str(work.id), "title": work.title,
                          "original_artist": work.original_artist_name, "plays": sum(tracks.values()), "versions": len(tracks),
                          "recordings": [{"track": snaps.get(t), "plays": n, "types": kinds.get(t, [])}
                                         for t, n in ranked[:5]]})  # fmt: skip

    def is_alternative(track_id: uuid.UUID) -> bool:
        return detect.main_type(kinds.get(track_id, [])) is not None

    alternative = {t: n for t, n in plays.items() if is_alternative(t)}
    if alternative:
        by_type: dict[str, int] = {}
        for track_id, count in alternative.items():
            main = detect.main_type(kinds.get(track_id, []))
            if main:
                by_type[main] = by_type.get(main, 0) + count
        favorite = max(by_type.items(), key=lambda kv: (kv[1], kv[0]))
        total_ms = sum(listened.values())
        if total_ms > 0:  # listening time (every event's played time), like the statistics' listening time
            basis, share = (
                "listening_time",
                sum(ms for t, ms in listened.items() if is_alternative(t)) / total_ms,
            )
        else:
            basis, share = "plays", sum(alternative.values()) / sum(plays.values())
        cards.append({"type": "version_mix", "alternative_share": round(share, 3), "basis": basis,
                      "favorite_type": {"slug": favorite[0], "name": type_name(favorite[0]), "plays": favorite[1]}})  # fmt: skip
        covers = {t: n for t, n in alternative.items() if "cover" in kinds.get(t, [])}
        if covers:
            best = max(covers.items(), key=lambda kv: kv[1])
            cards.append(
                {"type": "top_cover", "track": track_cards(db, [best[0]]).get(best[0]), "plays": best[1]}
            )
            cover_artist = _favorite_cover_artist(db, covers)
            if cover_artist is not None:
                cards.append(cover_artist)
        remixes = {t: n for t, n in alternative.items() if "remix" in kinds.get(t, [])}
        if remixes:
            best = max(remixes.items(), key=lambda kv: kv[1])
            if best[1] >= 2:
                remixers = list(dict.fromkeys(db.scalars(select(RecordingArtistCredit.name).where(
                    RecordingArtistCredit.track_id == best[0], RecordingArtistCredit.role == "remixer")
                    .order_by(RecordingArtistCredit.position))))  # fmt: skip
                cards.append({"type": "favorite_remix", "track": track_cards(db, [best[0]]).get(best[0]),
                              "plays": best[1], "remixers": remixers})  # fmt: skip
    originals = {t: n for t, n in plays.items() if t in works and not is_alternative(t)}
    if originals and alternative:
        best = max(originals.items(), key=lambda kv: kv[1])
        cards.append(
            {"type": "top_original", "track": track_cards(db, [best[0]]).get(best[0]), "plays": best[1]}
        )
    remixers_by_name: dict[str, int] = {}
    remixer_ids: dict[str, uuid.UUID] = {}
    for track_id, name, artist_id in db.execute(
        select(RecordingArtistCredit.track_id, RecordingArtistCredit.name, RecordingArtistCredit.artist_id).where(
            RecordingArtistCredit.track_id.in_(ids), RecordingArtistCredit.role == "remixer")).all():  # fmt: skip
        remixers_by_name[name] = remixers_by_name.get(name, 0) + plays.get(track_id, 0)
        if artist_id is not None:
            remixer_ids.setdefault(name, artist_id)
    if remixers_by_name:
        name, count = max(remixers_by_name.items(), key=lambda kv: kv[1])
        remixer = remixer_ids.get(name)
        cards.append({"type": "favorite_remixer", "name": name, "artist_id": str(remixer) if remixer else None,
                      "plays": count})  # fmt: skip
    # The song with the most versions the listener played or liked in the period (not the library's biggest song).
    liked_in_period = [Favorite.created_at >= p.start] if p.start is not None else []
    liked = set(db.scalars(select(Favorite.entity_id).where(
        Favorite.user_id == user.id, Favorite.entity_type == "track", Favorite.created_at < p.end,
        *liked_in_period)))  # fmt: skip
    collected = stats.confirmed_compositions(db, list(liked - set(works))) if liked else {}
    mine: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for track_id, work_ids in [*works.items(), *collected.items()]:
        for work_id in work_ids:
            mine[work_id].add(track_id)
    if mine:
        work_id, members = max(
            mine.items(), key=lambda item: (len(item[1]), sum(plays.get(t, 0) for t in item[1]))
        )
        work = db.get(Composition, work_id) if len(members) >= 3 else None
        if work is not None:
            cards.append({"type": "most_versions", "composition_id": str(work.id), "title": work.title,
                          "original_artist": work.original_artist_name, "count": len(members),
                          "played": sum(1 for t in members if t in plays),
                          "liked": sum(1 for t in members if t in liked)})  # fmt: skip
    return cards


def _favorite_cover_artist(db: Session, covers: dict[uuid.UUID, int]) -> dict[str, Any] | None:
    """Who performed the covers played most (credited like artist statistics), with at least two plays."""
    credited = stats.credited_artists(select(Track.id).where(Track.id.in_(list(covers))))
    totals: dict[uuid.UUID, int] = defaultdict(int)
    tracks: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for track_id, artist_id in db.execute(select(credited.c.track_id, credited.c.artist_id).distinct()).all():
        totals[artist_id] += covers.get(track_id, 0)
        tracks[artist_id].add(track_id)
    if not totals:
        return None
    artist_id, count = max(totals.items(), key=lambda kv: (kv[1], len(tracks[kv[0]])))
    artist = db.get(Artist, artist_id)
    if artist is None or count < 2:
        return None
    return {"type": "favorite_cover_artist", "artist": _artist_card(artist), "plays": count,
            "covers": len(tracks[artist_id])}  # fmt: skip


def _genre_shift(db: Session, user: User, p: stats.Period, prev: stats.Period,
                 now_items: list[dict[str, Any]]) -> dict[str, Any] | None:  # fmt: skip
    then = stats.genres(db, user, prev, limit=50)
    if sum(g["plays"] for g in then["items"]) < 20 or sum(g["plays"] for g in now_items) < 20:
        return None
    before = {g["genre"].name: g["share"] for g in then["items"]}
    after = {g["genre"].name: g["share"] for g in now_items}
    changes = {name: after.get(name, 0.0) - before.get(name, 0.0) for name in set(before) | set(after)}
    gained = max(changes.items(), key=lambda kv: kv[1], default=None)
    lost = min(changes.items(), key=lambda kv: kv[1], default=None)
    out: dict[str, Any] = {"type": "genre_shift"}
    if gained and gained[1] >= 0.05:
        out["gained"] = {
            "genre": gained[0],
            "from": before.get(gained[0], 0.0),
            "to": after.get(gained[0], 0.0),
        }
    if lost and lost[1] <= -0.05:
        out["lost"] = {"genre": lost[0], "from": before.get(lost[0], 0.0), "to": after.get(lost[0], 0.0)}
    return out if len(out) > 1 else None


def _metrics(db: Session, user: User, p: stats.Period, t: dict[str, int], top: list[stats.TrackStat],
             genre_stats: dict[str, Any], decades: list[tuple[int, int]],
             repeat: tuple[uuid.UUID, date, int] | None) -> dict[str, Any]:  # fmt: skip
    plays = t["plays"]
    cutoff = p.last_day.year - NOSTALGIA_YEARS
    old_plays = db.scalar(
        select(func.count()).select_from(ListeningEvent).join(Track, Track.id == ListeningEvent.track_id)
        .where(*_counted(user, p), Track.release_year.is_not(None), Track.release_year <= cutoff)
    ) or 0  # fmt: skip
    dated = sum(n for _, n in decades)
    return {
        "plays": plays,
        "night_share": _night_share(db, user, p, plays),
        "genre_count": genre_stats["genre_count"],
        "genre_diversity": genre_stats["diversity"],
        "nostalgia_share": round(old_plays / dated, 4) if dated else 0.0,
        "nostalgia_cutoff": cutoff,
        "top_track_share": round(top[0].plays / plays, 4) if top and plays else 0.0,
        "max_day_repeats": repeat[2] if repeat else 0,
        # shares of plays (not of genre tags): a play counts once however many matching genres its track has
        "soundtrack_share": _genre_play_share(db, user, p, SOUNDTRACK, plays),
        "electronic_share": _genre_play_share(db, user, p, ELECTRONIC, plays),
        "completed_albums": _completed_albums(db, user, p),
        "decades_10pct": sum(1 for _, n in decades if dated and n / dated >= 0.1),
    }


def _coverage_json(cov: dict[str, Any]) -> dict[str, Any]:
    starts = cov.get("history_starts_at")
    return {**cov, "history_starts_at": starts.isoformat() if isinstance(starts, datetime) else starts}


def _period_json(p: stats.Period) -> dict[str, Any]:
    out = p.out()
    return {**out, "start": out["start"].isoformat() if out["start"] else None, "end": out["end"].isoformat()}


# --- archive ------------------------------------------------------------------------------------------------------


@imported_history.serving("rewind")
def get(
    db: Session, user: User, key: str, *, tz: str | None = None, regenerate: bool = False
) -> dict[str, Any]:
    """The Rewind for a period: stored (and unchanged) once the period is over, live while it is running.
    Storing a report also freezes its playlists; regenerating rebuilds both."""
    from sonara.services.rewind import collections

    zone_info = user_zone(user, tz)
    kind, p = parse(db, user, key, zone_info)
    done = kind in STORED_KINDS and finished(p)
    if done:
        stored = db.scalar(
            select(RewindReport).where(RewindReport.user_id == user.id, RewindReport.period_key == key)
        )
        if stored is not None and not regenerate:
            return _present(user, {**stored.data, "finalized": True, "generated_at": stored.generated_at.isoformat(),
                                   "stored": True, **_stale(stored)})  # fmt: skip
        data = build(db, user, kind, p)
        if not data["available"]:
            if stored is not None:
                # regenerated after its history went away: the stored report stays as it was
                stored.stale_at = None
                db.flush()
            return _present(
                user, {**data, "finalized": True, "generated_at": utcnow().isoformat(), "stored": False,
                       "stale": False, "stale_at": None}
            )  # fmt: skip
        frozen = collections.snapshot(db, user, kind, p)
        if stored is None:
            stored = RewindReport(user_id=user.id, period_key=key, kind=kind, tz=zone_info.key, first_day=p.first_day,
                                  last_day=p.last_day, data=data, finalized=True, generated_at=utcnow(),
                                  collections=frozen)  # fmt: skip
            db.add(stored)
        else:
            stored.data, stored.tz, stored.generated_at = data, zone_info.key, utcnow()
            stored.collections = frozen
            stored.stale_at = None  # "Update with imported history" done
        db.flush()
        return _present(user, {**data, "finalized": True, "generated_at": stored.generated_at.isoformat(),
                               "stored": True, **_stale(stored)})  # fmt: skip
    data = build(db, user, kind, p)
    return _present(user, {**data, "finalized": False, "generated_at": utcnow().isoformat(), "stored": False,
                           "stale": False, "stale_at": None})  # fmt: skip


def _stale(report: RewindReport) -> dict[str, Any]:
    return {"stale": report.stale_at is not None,
            "stale_at": report.stale_at.isoformat() if report.stale_at is not None else None}  # fmt: skip


def mark_stale(db: Session, user_id: uuid.UUID, spans: Sequence[tuple[date, date]]) -> int:
    """Imported history was added to (or removed from) these days (``[(first, last)]``, UTC dates): mark the
    person's stored reports whose period overlaps one as stale (kept as generated until regenerated). A day of
    slack each side covers the report's own time zone. Returns how many reports were marked."""
    if not spans:
        return 0
    overlaps = [and_(RewindReport.first_day <= last + timedelta(days=1),
                     RewindReport.last_day >= first - timedelta(days=1)) for first, last in spans]  # fmt: skip
    result = db.execute(update(RewindReport)
                        .where(RewindReport.user_id == user_id, RewindReport.stale_at.is_(None), or_(*overlaps))
                        .values(stale_at=utcnow()).execution_options(synchronize_session=False))  # fmt: skip
    return int(getattr(result, "rowcount", 0) or 0)


def stored_report(db: Session, user: User, kind: str, p: stats.Period) -> RewindReport | None:
    """The stored report of a finished week, month, quarter or year, if there is one."""
    if kind not in STORED_KINDS or not finished(p):
        return None
    return db.scalar(
        select(RewindReport).where(RewindReport.user_id == user.id, RewindReport.period_key == p.key)
    )


def archive(db: Session, user: User) -> list[dict[str, Any]]:
    """Stored reports, newest first, with headline numbers for comparing periods. Time Machine's saved historical
    Rewinds (kind ``custom``) are listed there, not here."""
    rows = db.scalars(select(RewindReport).where(RewindReport.user_id == user.id, RewindReport.kind != "custom")
                      .order_by(RewindReport.first_day.desc(), RewindReport.kind))  # fmt: skip
    show = show_personality(user)
    out = []
    for r in rows:
        totals = r.data.get("totals") or {}
        top_track = next((c for c in r.data.get("cards") or [] if c.get("type") == "top_track"), None)
        top_artist = next((c for c in r.data.get("cards") or [] if c.get("type") == "top_artist"), None)
        out.append({"period_key": r.period_key, "kind": r.kind, "first_day": r.first_day.isoformat(),
                    "last_day": r.last_day.isoformat(), "available": bool(r.data.get("available")),
                    "minutes": int(totals.get("listening_ms", 0)) // 60_000, "plays": int(totals.get("plays", 0)),
                    "artists": int(totals.get("artists", 0)),
                    "top_track": (top_track or {}).get("track"), "top_artist": (top_artist or {}).get("artist"),
                    "personality": (r.data.get("personality") or {}).get("name") if show else None,
                    "generated_at": r.generated_at.isoformat(), **_stale(r)})  # fmt: skip
    return out


@imported_history.serving("rewind")
def periods(db: Session, user: User, tz: str | None = None) -> dict[str, Any]:
    """Which periods have listening: years with their quarters and months, and ISO weeks (for choosing a Rewind)."""
    zone_info = user_zone(user, tz)
    local = func.timezone(zone_info.key, ListeningEvent.started_at)
    counted = (*stats._ever(user), ListeningEvent.counted.is_(True))
    rows = db.execute(
        select(extract("year", local), extract("month", local), func.count())
        .where(*counted)
        .group_by(extract("year", local), extract("month", local))
    ).all()
    years: dict[int, dict[int, int]] = defaultdict(dict)
    for year, month, plays in rows:
        years[int(year)][int(month)] = int(plays)
    out = []
    for year, months in sorted(years.items(), reverse=True):
        quarters = Counter({(m - 1) // 3 + 1: 0 for m in months})
        for m, n in months.items():
            quarters[(m - 1) // 3 + 1] += n
        out.append({"year": year, "plays": sum(months.values()),
                    "quarters": [{"quarter": q, "plays": quarters[q]} for q in sorted(quarters, reverse=True)],
                    "months": [{"month": m, "plays": months[m]} for m in sorted(months, reverse=True)]})  # fmt: skip
    iso_year, iso_week = extract("isoyear", local), extract("week", local)
    week_rows = db.execute(
        select(iso_year, iso_week, func.count()).where(*counted).group_by(iso_year, iso_week)
    ).all()
    weeks = []
    for year, week, plays in sorted(week_rows, key=lambda r: (int(r[0]), int(r[1])), reverse=True):
        y, w = int(year), int(week)
        weeks.append({"key": f"{y}-W{w:02d}", "year": y, "week": w,
                      "first_day": date.fromisocalendar(y, w, 1).isoformat(), "plays": int(plays)})  # fmt: skip
    return {"tz": zone_info.key, "years": out, "weeks": weeks}


def finalize_due(db: Session, *, now: datetime | None = None) -> int:
    """Store the Rewinds of periods that just ended (week, month, quarter, year) for everyone with history,
    and tell people when their year (or month) is ready."""
    from sonara.services import notifications

    now = now or utcnow()
    made = 0
    for user in db.scalars(select(User).where(User.is_active.is_(True), User.history_enabled.is_(True))):
        tz = user_zone(user)
        today = now.astimezone(tz).date()
        last_week = today - timedelta(days=7)
        iso = last_week.isocalendar()
        month_ago = today.replace(day=1) - timedelta(days=1)
        quarter_end = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1) - timedelta(days=1)
        keys = [f"{iso[0]}-W{iso[1]:02d}", f"{month_ago.year}-{month_ago.month:02d}",
                f"{quarter_end.year}-Q{(quarter_end.month - 1) // 3 + 1}", f"{today.year - 1}"]  # fmt: skip
        for key in keys:
            if db.scalar(
                select(RewindReport.id).where(RewindReport.user_id == user.id, RewindReport.period_key == key)
            ):
                continue
            data = get(db, user, key)  # cheap when there was too little listening (only the totals)
            if not data.get("stored"):
                continue
            made += 1
            from sonara.services import hooks

            hooks.emit(db, "rewind.generated", {"period": key}, user_id=user.id)
            if data.get("available") and (
                len(key) == 4 or (len(key) == 7 and "-Q" not in key and "-W" not in key)
            ):
                label = f"Your Rewind {key} is ready" if len(key) == 4 else f"Your Rewind for {key} is ready"
                notifications.notify(db, user.id, "rewind", label, "See your year in music." if len(key) == 4
                                     else "See your month in music.", data={"kind": "rewind", "period": key})  # fmt: skip
    db.flush()
    return made


def get_report(db: Session, user: User, key: str) -> RewindReport:
    report = db.scalar(
        select(RewindReport).where(RewindReport.user_id == user.id, RewindReport.period_key == key)
    )
    if report is None:
        raise NotFound("No stored Rewind for that period.")
    return report
