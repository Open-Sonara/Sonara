"""Rewind playlists: collections generated from a period's listening, which can be saved as real playlists."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import timedelta
from typing import Any

from sqlalchemy import Date, cast, extract, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import ListeningEvent, Playlist, Track, User
from sonara.services import imported_history
from sonara.services import statistics as stats
from sonara.services.rewind.report import NIGHT_HOURS, _counted

COLLECTIONS = {
    "top_100": ("Your Top 100 Songs", "Your most played songs, in order."),
    "favorite_artists": ("Your Favorite Artists", "The top songs of the artists you played most."),
    "discovered_genre": ("Your Most Discovered Genre", "Songs from the genre you discovered most music in."),
    "forgotten_favorites": ("Your Forgotten Favorites", "Songs you loved before and haven't played lately."),
    "year_in_music": ("Your Year in Music", "Your favorites of every month, in order."),
    "late_night": ("Your Late Night Soundtrack", "What you played between 10 pm and 4 am."),
    "discoveries": ("Your Biggest Musical Discoveries", "Songs you first heard in this period, by plays."),
    "most_repeated": ("Your Most Repeated Songs", "The songs you played most often in a single day."),
}
MIN_TRACKS = 5


def _top_ids(db: Session, user: User, p: stats.Period, *conds: Any, limit: int) -> list[uuid.UUID]:
    rows = db.execute(
        select(ListeningEvent.track_id)
        .where(*_counted(user, p), ListeningEvent.track_id.is_not(None), *conds)
        .group_by(ListeningEvent.track_id)
        .order_by(func.count().desc(), func.sum(ListeningEvent.played_ms).desc(), ListeningEvent.track_id)
        .limit(limit)
    )
    return [r[0] for r in rows if r[0] is not None]


def _available(db: Session, ids: list[uuid.UUID]) -> list[uuid.UUID]:
    if not ids:
        return []
    present = set(db.scalars(select(Track.id).where(Track.id.in_(ids), Track.available.is_(True))))
    return [i for i in dict.fromkeys(ids) if i in present]


@imported_history.serving("rewind")
def build(db: Session, user: User, kind: str, p: stats.Period, key: str) -> list[uuid.UUID]:
    """The collection's tracks from the history as it is now, keeping only tracks that can be played."""
    return _available(db, _build_raw(db, user, kind, p, key))


def _build_raw(db: Session, user: User, kind: str, p: stats.Period, key: str) -> list[uuid.UUID]:
    del kind
    if key == "top_100":
        ids = _top_ids(db, user, p, limit=100)
    elif key == "favorite_artists":
        ids = []
        for row in stats.top_artists(db, user, p, limit=10):
            ids += _top_ids(db, user, p, ListeningEvent.track_id.in_(stats.artist_track_ids(row["artist"].id)),
                            limit=3)  # fmt: skip
    elif key == "discovered_genre":
        ids = _discovered_genre(db, user, p)
    elif key == "forgotten_favorites":
        ids = _forgotten(db, user, p)
    elif key == "year_in_music":
        month = func.to_char(stats._local(p), "YYYY-MM")
        rows = db.execute(
            select(month, ListeningEvent.track_id, func.count())
            .where(*_counted(user, p), ListeningEvent.track_id.is_not(None))
            .group_by(month, ListeningEvent.track_id)
            .order_by(month, func.count().desc(), ListeningEvent.track_id)
        ).all()
        per_month: dict[str, list[uuid.UUID]] = defaultdict(list)
        for m, track_id, _ in rows:
            if len(per_month[m]) < 8:
                per_month[m].append(track_id)
        ids = [t for m in sorted(per_month) for t in per_month[m]]
    elif key == "late_night":
        ids = _top_ids(db, user, p, extract("hour", stats._local(p)).in_(NIGHT_HOURS), limit=50)
    elif key == "discoveries":
        first = (select(ListeningEvent.track_id.label("track_id"), func.min(ListeningEvent.started_at).label("first_at"))
                 .where(*stats._ever(user), ListeningEvent.counted.is_(True))
                 .group_by(ListeningEvent.track_id).subquery())  # fmt: skip
        new = select(first.c.track_id).where(
            first.c.first_at < p.end, *([first.c.first_at >= p.start] if p.start else [])
        )
        ids = _top_ids(db, user, p, ListeningEvent.track_id.in_(new), limit=50)
    elif key == "most_repeated":
        day = cast(stats._local(p), Date)
        per_day = (select(ListeningEvent.track_id.label("track_id"), func.count().label("n"))
                   .where(*_counted(user, p), ListeningEvent.track_id.is_not(None))
                   .group_by(ListeningEvent.track_id, day).subquery())  # fmt: skip
        repeated = db.execute(select(per_day.c.track_id, func.max(per_day.c.n)).group_by(per_day.c.track_id)
                              .having(func.max(per_day.c.n) >= 2).order_by(func.max(per_day.c.n).desc()).limit(50))  # fmt: skip
        ids = [r[0] for r in repeated]
    else:
        raise NotFound("Unknown Rewind playlist.")
    return list(dict.fromkeys(i for i in ids if i is not None))


def _discovered_genre(db: Session, user: User, p: stats.Period) -> list[uuid.UUID]:
    from sonara.models import TrackGenre

    first = (select(ListeningEvent.track_id.label("track_id"), func.min(ListeningEvent.started_at).label("first_at"))
             .where(*stats._ever(user), ListeningEvent.counted.is_(True))
             .group_by(ListeningEvent.track_id).subquery())  # fmt: skip
    new_ids = select(first.c.track_id).where(
        first.c.first_at < p.end, *([first.c.first_at >= p.start] if p.start else [])
    )
    genre = db.execute(
        select(TrackGenre.genre_id, func.count())
        .where(TrackGenre.track_id.in_(new_ids))
        .group_by(TrackGenre.genre_id)
        .order_by(func.count().desc())
        .limit(1)
    ).first()
    if genre is None:
        return []
    in_genre = select(TrackGenre.track_id).where(TrackGenre.genre_id == genre[0])
    return _top_ids(
        db, user, p, ListeningEvent.track_id.in_(in_genre), ListeningEvent.track_id.in_(new_ids), limit=50
    )


def _forgotten(db: Session, user: User, p: stats.Period) -> list[uuid.UUID]:
    """Played a lot before the period, not at all during its last three months."""
    if p.start is None:
        cutoff = p.end - timedelta(days=90)
        before = stats.Period("before", None, cutoff, p.tz, p.first_day, p.last_day)
        recent = stats.Period("recent", cutoff, p.end, p.tz, p.first_day, p.last_day)
    else:
        before = stats.Period("before", None, p.start, p.tz, p.first_day, p.last_day)
        recent = stats.Period(
            "recent", max(p.start, p.end - timedelta(days=90)), p.end, p.tz, p.first_day, p.last_day
        )
    loved = _top_ids(db, user, before, limit=300)
    if not loved:
        return []
    played_recently = set(_top_ids(db, user, recent, limit=100000))
    return [t for t in loved if t not in played_recently][:50]


@imported_history.serving("rewind")
def snapshot(db: Session, user: User, kind: str, p: stats.Period) -> dict[str, list[str]]:
    """Every collection's track ids, frozen with a finalized report (tracks that can't be played right now are
    kept, and left out when the playlist is served)."""
    return {key: [str(i) for i in _build_raw(db, user, kind, p, key)] for key in COLLECTIONS}


@imported_history.serving("rewind")
def track_lists(
    db: Session, user: User, kind: str, p: stats.Period
) -> tuple[dict[str, list[uuid.UUID]], bool]:
    """(the collections' playable tracks, frozen?). A finished period with a stored report serves the tracks
    frozen with it, minus tracks that no longer exist or can't be played; they change only when the report is
    regenerated. Reports stored before playlists were frozen capture them the first time they are asked for.
    Running periods, all time and custom ranges are built from the history as it is now."""
    from sonara.services.rewind import report

    stored = report.stored_report(db, user, kind, p)
    if stored is None and kind in report.STORED_KINDS and report.finished(p):
        report.get(
            db, user, p.key, tz=p.tz.key
        )  # a finished period is stored (with its playlists) when first built
        stored = report.stored_report(db, user, kind, p)
    if stored is None:
        return {key: build(db, user, kind, p, key) for key in COLLECTIONS}, False
    if stored.collections is None:
        stored.collections = snapshot(db, user, kind, p)
        db.flush()
    frozen = stored.collections or {}
    out: dict[str, list[uuid.UUID]] = {}
    for key in COLLECTIONS:
        ids = []
        for value in frozen.get(key) or []:
            try:
                ids.append(uuid.UUID(str(value)))
            except ValueError:
                continue
        out[key] = _available(db, ids)
    return out, True


@imported_history.serving("rewind")
def listing(db: Session, user: User, kind: str, p: stats.Period) -> dict[str, Any]:
    lists, frozen = track_lists(db, user, kind, p)
    items = []
    for key, (name, description) in COLLECTIONS.items():
        ids = lists[key]
        if len(ids) >= MIN_TRACKS:
            items.append({"key": key, "name": name, "description": description, "track_ids": [str(i) for i in ids],
                          "track_count": len(ids)})  # fmt: skip
    return {"items": items, "frozen": frozen}


@imported_history.serving("rewind")
def save(db: Session, user: User, kind: str, p: stats.Period, key: str, name: str | None) -> Playlist:
    from sonara.services import playlists

    if key not in COLLECTIONS:
        raise NotFound("Unknown Rewind playlist.")
    ids = track_lists(db, user, kind, p)[0][key]
    if len(ids) < MIN_TRACKS:
        raise ValidationFailed({"key": ["not enough listening for this playlist"]})
    title = (name or f"{COLLECTIONS[key][0]} · {p.key if p.key != 'all' else 'All time'}").strip()[:200]
    playlist = playlists.create_playlist(db, user, name=title, description=COLLECTIONS[key][1])
    playlists.add_tracks(db, playlist, user, track_ids=ids)
    return playlist
