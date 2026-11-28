"""Rewind reports: periods, story cards, the listening personality, the archive and Rewind playlists.

Everything comes from the user's own listening history on this server. Cards appear only when there is enough
data for them; nothing is estimated, and nobody is compared with anyone. Reports of periods that are over are
stored the first time they are built and stay the same until the user regenerates them.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, distinct, extract, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Album, Artist, ListeningEvent, RewindReport, Track, User
from sonara.services import statistics as stats
from sonara.services.library.catalog import role_ids

KINDS = ("week", "month", "quarter", "year", "lifetime", "custom")
STORED_KINDS = ("week", "month", "quarter", "year")
REPORT_VERSION = 1
MIN_PLAYS = 5  # below this a period has no Rewind at all
MAX_CUSTOM_DAYS = 3660
NIGHT_HOURS = (22, 23, 0, 1, 2, 3)
ELECTRONIC = ("electronic", "house", "techno", "trance", "edm", "drum and bass", "dubstep", "ambient", "synth",
              "electro", "idm", "breakbeat", "garage", "downtempo")  # fmt: skip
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
        if not 2000 <= year <= 2100:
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
        .where(
            ListeningEvent.user_id == user.id, ListeningEvent.counted.is_(True), Track.album_id.is_not(None)
        )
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


def _share(items: list[dict[str, Any]], words: tuple[str, ...]) -> float:
    total = sum(float(g["share"]) for g in items if any(w in g["genre"].name.lower() for w in words))
    return round(total, 4)


# --- personality --------------------------------------------------------------------------------------------------

PERSONALITIES = {
    "night_owl": ("The Night Owl", "Most of your listening happens late at night."),
    "genre_explorer": ("The Genre Explorer", "You spread your listening over many genres."),
    "nostalgic_listener": ("The Nostalgic Listener", "You keep coming back to music from decades ago."),
    "repeat_button": ("The Repeat Button", "When you love a song, you play it again. And again."),
    "soundtrack_collector": ("The Soundtrack Collector", "Film, game and show music fills your playlists."),
    "electronic_dreamer": ("The Electronic Dreamer", "Electronic music is your home."),
    "album_completionist": ("The Album Completionist", "You listen to albums from start to finish."),
    "time_traveler": ("The Musical Time Traveler", "Your listening spans many decades."),
}


def personality(metrics: dict[str, Any]) -> dict[str, Any] | None:
    """An entertainment label for the strongest listening pattern, with the patterns that led to it.
    Not a psychological assessment; None when no pattern stands out."""
    candidates: list[tuple[float, str, list[str]]] = []

    def consider(code: str, value: float, threshold: float, reasons: list[str]) -> None:
        if threshold > 0 and value >= threshold:
            candidates.append((value / threshold, code, reasons))

    plays = metrics["plays"]
    consider(
        "night_owl",
        metrics["night_share"],
        0.35,
        [f"{round(metrics['night_share'] * 100)}% of your plays were between 10 pm and 4 am."],
    )
    if metrics["genre_diversity"] is not None:
        consider(
            "genre_explorer",
            min(metrics["genre_count"] / 12, metrics["genre_diversity"] / 0.75),
            1.0,
            [
                f"You listened to {metrics['genre_count']} genres, fairly evenly "
                f"(diversity {metrics['genre_diversity']:.2f} of 1)."
            ],
        )
    consider(
        "nostalgic_listener",
        metrics["nostalgia_share"],
        0.4,
        [
            f"{round(metrics['nostalgia_share'] * 100)}% of your plays were of music released 20 or more years earlier."
        ],
    )
    consider(
        "repeat_button",
        max(metrics["top_track_share"] / 0.1, metrics["max_day_repeats"] / 10),
        1.0,
        [
            f"Your top track made up {round(metrics['top_track_share'] * 100)}% of your plays.",
            f"You played one song {metrics['max_day_repeats']} times in a single day.",
        ],
    )
    consider(
        "soundtrack_collector",
        metrics["soundtrack_share"],
        0.25,
        [f"{round(metrics['soundtrack_share'] * 100)}% of your plays were soundtracks and scores."],
    )
    consider(
        "electronic_dreamer",
        metrics["electronic_share"],
        0.4,
        [f"{round(metrics['electronic_share'] * 100)}% of your plays were electronic music."],
    )
    consider(
        "album_completionist",
        metrics["completed_albums"],
        3,
        [f"You played at least 80% of {metrics['completed_albums']} albums."],
    )
    consider(
        "time_traveler",
        metrics["decades_10pct"],
        4,
        [f"{metrics['decades_10pct']} different decades each made up at least 10% of your plays."],
    )
    if plays < 20 or not candidates:
        return None
    candidates.sort(key=lambda c: (-c[0], c[1]))
    _score, code, reasons = candidates[0]
    name, summary = PERSONALITIES[code]
    runner = candidates[1][1] if len(candidates) > 1 else None
    return {"code": code, "name": name, "summary": summary, "reasons": reasons,
            "runner_up": {"code": runner, "name": PERSONALITIES[runner][0]} if runner else None,
            "note": "Just for fun: based only on your listening patterns, not a personality test."}  # fmt: skip


# --- the report ---------------------------------------------------------------------------------------------------


def build(db: Session, user: User, kind: str, p: stats.Period) -> dict[str, Any]:
    t = stats.totals(db, user, p)
    base: dict[str, Any] = {"version": REPORT_VERSION, "kind": kind, "period": _period_json(p), "totals": t,
                            "available": t["plays"] >= MIN_PLAYS, "cards": [], "personality": None}  # fmt: skip
    if not base["available"]:
        return base
    cards: list[dict[str, Any]] = base["cards"]
    prev = previous(kind, p)
    prev_totals = stats.totals(db, user, prev) if prev is not None else None
    has_prev = prev_totals is not None and prev_totals["plays"] >= MIN_PLAYS
    cards.append({"type": "listening_time", "minutes": t["listening_ms"] // 60_000,
                  "hours": round(t["listening_ms"] / 3_600_000, 1),
                  "previous_minutes": prev_totals["listening_ms"] // 60_000 if has_prev and prev_totals else None})  # fmt: skip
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
    days = stats.history(db, user, p, "day") if p.days <= stats.MAX_DAY_BUCKETS else []
    busiest = max(days, key=lambda b: (b["listening_ms"], b["plays"]), default=None)
    if busiest and busiest["listening_ms"] > 0 and p.days > 1:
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
    metrics = _metrics(db, user, p, t, top, genre_stats, decades, repeat)
    base["metrics"] = metrics
    base["personality"] = personality(metrics)
    return base


def version_cards(db: Session, user: User, p: stats.Period) -> list[dict[str, Any]]:
    """Insights about versions (Phase 18): the song played most across all its versions, the most-played
    original and cover, the favorite version type and remixer, how much listening went to alternative
    recordings, and the song with the most versions in the library. Only cards with real data are made."""
    from sonara.models import Composition, RecordingArtistCredit, RecordingRelationship
    from sonara.services.versions import detect
    from sonara.services.versions import service as versions

    plays = {s.track_id: s.plays for s in stats.per_track(db, user, p) if s.plays > 0}
    if not plays:
        return []
    ids = list(plays)
    kinds = versions.active_types(db, ids)
    works = versions.primary_compositions(db, ids)
    cards: list[dict[str, Any]] = []
    per_work: dict[uuid.UUID, dict[uuid.UUID, int]] = {}
    for track_id, count in plays.items():
        if track_id in works:
            per_work.setdefault(works[track_id], {})[track_id] = count
    multi = [(w, tracks) for w, tracks in per_work.items() if len(tracks) >= 2]
    if multi:
        work_id, tracks = max(multi, key=lambda item: sum(item[1].values()))
        work = db.get(Composition, work_id)
        if work is not None:
            ranked = sorted(tracks.items(), key=lambda kv: -kv[1])
            snaps = track_cards(db, [t for t, _ in ranked])
            cards.append({"type": "top_composition", "composition_id": str(work.id), "title": work.title,
                          "original_artist": work.original_artist_name, "plays": sum(tracks.values()), "versions": len(tracks),
                          "recordings": [{"track": snaps.get(t), "plays": n, "types": kinds.get(t, [])}
                                         for t, n in ranked[:5]]})  # fmt: skip
    alternative = {t: n for t, n in plays.items() if detect.main_type(kinds.get(t, []))}
    total = sum(plays.values())
    if alternative:
        by_type: dict[str, int] = {}
        for track_id, count in alternative.items():
            main = detect.main_type(kinds.get(track_id, []))
            if main:
                by_type[main] = by_type.get(main, 0) + count
        favorite = max(by_type.items(), key=lambda kv: kv[1])
        cards.append({"type": "version_mix", "alternative_share": round(sum(alternative.values()) / total, 3),
                      "favorite_type": {"slug": favorite[0], "name": detect.NAMES.get(favorite[0], favorite[0]),
                                        "plays": favorite[1]}})  # fmt: skip
        covers = {t: n for t, n in alternative.items() if "cover" in kinds.get(t, [])}
        if covers:
            best = max(covers.items(), key=lambda kv: kv[1])
            cards.append(
                {"type": "top_cover", "track": track_cards(db, [best[0]]).get(best[0]), "plays": best[1]}
            )
    originals = {t: n for t, n in plays.items() if t in works and not detect.main_type(kinds.get(t, []))}
    if originals and alternative:
        best = max(originals.items(), key=lambda kv: kv[1])
        cards.append(
            {"type": "top_original", "track": track_cards(db, [best[0]]).get(best[0]), "plays": best[1]}
        )
    remixers: dict[str, int] = {}
    remixer_ids: dict[str, uuid.UUID] = {}
    for track_id, name, artist_id in db.execute(
        select(RecordingArtistCredit.track_id, RecordingArtistCredit.name, RecordingArtistCredit.artist_id).where(
            RecordingArtistCredit.track_id.in_(ids), RecordingArtistCredit.role == "remixer")).all():  # fmt: skip
        remixers[name] = remixers.get(name, 0) + plays.get(track_id, 0)
        if artist_id is not None:
            remixer_ids.setdefault(name, artist_id)
    if remixers:
        name, count = max(remixers.items(), key=lambda kv: kv[1])
        remixer = remixer_ids.get(name)
        cards.append({"type": "favorite_remixer", "name": name, "artist_id": str(remixer) if remixer else None,
                      "plays": count})  # fmt: skip
    most = db.execute(select(RecordingRelationship.composition_id, func.count()).where(
        RecordingRelationship.kind == "recording_of", RecordingRelationship.status == "confirmed")
        .group_by(RecordingRelationship.composition_id).order_by(func.count().desc()).limit(1)).first()  # fmt: skip
    if most is not None and most[1] >= 3 and most[0] is not None:
        work = db.get(Composition, most[0])
        if work is not None:
            cards.append({"type": "most_versions", "composition_id": str(work.id), "title": work.title,
                          "original_artist": work.original_artist_name, "count": int(most[1])})  # fmt: skip
    return cards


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
    year = p.last_day.year
    old_plays = db.scalar(
        select(func.count()).select_from(ListeningEvent).join(Track, Track.id == ListeningEvent.track_id)
        .where(*_counted(user, p), Track.release_year.is_not(None), Track.release_year <= year - 20)
    ) or 0  # fmt: skip
    dated = sum(n for _, n in decades)
    return {
        "plays": plays,
        "night_share": _night_share(db, user, p, plays),
        "genre_count": genre_stats["genre_count"],
        "genre_diversity": genre_stats["diversity"],
        "nostalgia_share": round(old_plays / dated, 4) if dated else 0.0,
        "top_track_share": round(top[0].plays / plays, 4) if top and plays else 0.0,
        "max_day_repeats": repeat[2] if repeat else 0,
        "soundtrack_share": _share(genre_stats["items"], SOUNDTRACK),
        "electronic_share": _share(genre_stats["items"], ELECTRONIC),
        "completed_albums": _completed_albums(db, user, p),
        "decades_10pct": sum(1 for _, n in decades if dated and n / dated >= 0.1),
    }


def _period_json(p: stats.Period) -> dict[str, Any]:
    out = p.out()
    return {**out, "start": out["start"].isoformat() if out["start"] else None, "end": out["end"].isoformat()}


# --- archive ------------------------------------------------------------------------------------------------------


def get(
    db: Session, user: User, key: str, *, tz: str | None = None, regenerate: bool = False
) -> dict[str, Any]:
    """The Rewind for a period: stored (and unchanged) once the period is over, live while it is running."""
    zone_info = user_zone(user, tz)
    kind, p = parse(db, user, key, zone_info)
    done = kind in STORED_KINDS and finished(p)
    if done:
        stored = db.scalar(
            select(RewindReport).where(RewindReport.user_id == user.id, RewindReport.period_key == key)
        )
        if stored is not None and not regenerate:
            return {
                **stored.data,
                "finalized": True,
                "generated_at": stored.generated_at.isoformat(),
                "stored": True,
            }
        data = build(db, user, kind, p)
        if not data["available"]:
            return {**data, "finalized": True, "generated_at": utcnow().isoformat(), "stored": False}
        if stored is None:
            stored = RewindReport(user_id=user.id, period_key=key, kind=kind, tz=zone_info.key, first_day=p.first_day,
                                  last_day=p.last_day, data=data, finalized=True, generated_at=utcnow())  # fmt: skip
            db.add(stored)
        else:
            stored.data, stored.tz, stored.generated_at = data, zone_info.key, utcnow()
        db.flush()
        return {**data, "finalized": True, "generated_at": stored.generated_at.isoformat(), "stored": True}
    data = build(db, user, kind, p)
    return {**data, "finalized": False, "generated_at": utcnow().isoformat(), "stored": False}


def archive(db: Session, user: User) -> list[dict[str, Any]]:
    """Stored reports, newest first, with headline numbers for comparing periods."""
    rows = db.scalars(select(RewindReport).where(RewindReport.user_id == user.id)
                      .order_by(RewindReport.first_day.desc(), RewindReport.kind))  # fmt: skip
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
                    "personality": (r.data.get("personality") or {}).get("name"),
                    "generated_at": r.generated_at.isoformat()})  # fmt: skip
    return out


def periods(db: Session, user: User, tz: str | None = None) -> dict[str, Any]:
    """Which periods have listening: years with their quarters and months (for choosing a Rewind)."""
    zone_info = user_zone(user, tz)
    local = func.timezone(zone_info.key, ListeningEvent.started_at)
    rows = db.execute(
        select(extract("year", local), extract("month", local), func.count())
        .where(ListeningEvent.user_id == user.id, ListeningEvent.counted.is_(True))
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
    return {"tz": zone_info.key, "years": out}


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
