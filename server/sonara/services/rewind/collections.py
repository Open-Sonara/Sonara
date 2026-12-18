"""Rewind playlists: collections generated from a period's listening, which can be saved as real playlists."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Playlist, Track, User
from sonara.services import imported_history
from sonara.services import statistics as stats
from sonara.services.rewind.report import NIGHT_HOURS
from sonara.services.timemachine import history as reader
from sonara.services.timemachine import keys

COLLECTIONS = {
    "top_100": ("Your Top 100 Songs", "Your most played songs, in order."),
    "favorite_artists": ("Your Favorite Artists", "The top songs of the artists you played most."),
    "discovered_genre": ("Your Most Discovered Genre", "Songs from the genre you discovered most music in."),
    "forgotten_favorites": ("Your Faded Favorites", "Songs you loved before and haven't played lately."),
    "year_in_music": ("Your Year in Music", "Your favorites of every month, in order."),
    "late_night": ("Your Late Night Soundtrack", "What you played between 10 pm and 4 am."),
    "discoveries": ("Your Biggest Musical Discoveries", "Songs you first heard in this period, by plays."),
    "most_repeated": ("Your Most Repeated Songs", "The songs you played most often in a single day."),
}
MIN_TRACKS = 5


def _top_ids(r: stats.Reading, tracks: Collection[uuid.UUID] | None = None, *, limit: int) -> list[uuid.UUID]:
    """The period's most played tracks (of ``tracks`` only, when given)."""
    rows = r.visible.tracks
    found = rows if tracks is None else {t: rows[t] for t in tracks if t in rows}
    played = [row for row in found.values() if row.plays > 0]
    return [row.track_id for row in reader.in_order(r.db, played, limit=limit) if row.track_id is not None]


def _available(db: Session, ids: list[uuid.UUID]) -> list[uuid.UUID]:
    if not ids:
        return []
    present = set(db.scalars(select(Track.id).where(Track.id.in_(ids), Track.available.is_(True))))
    return [i for i in dict.fromkeys(ids) if i in present]


@imported_history.serving("rewind")
def build(db: Session, user: User, kind: str, p: stats.Period, key: str) -> list[uuid.UUID]:
    """The collection's tracks from the history as it is now, keeping only tracks that can be played."""
    del kind
    return _available(db, _build_raw(stats.Reading(db, user, p), key))


def _build_raw(r: stats.Reading, key: str) -> list[uuid.UUID]:
    if key == "top_100":
        ids = _top_ids(r, limit=100)
    elif key == "favorite_artists":
        ids = []
        for artist in r.artists.items[:10]:
            ids += _top_ids(r, {t for t, a in r.credits if a == artist.id}, limit=3)
    elif key == "discovered_genre":
        ids = _discovered_genre(r)
    elif key == "forgotten_favorites":
        ids = _forgotten(r)
    elif key == "year_in_music":
        per_month: dict[date, list[uuid.UUID]] = defaultdict(list)
        # (a few more than needed: some may be of tracks the person may not see)
        for row in reader.recording_months(r.db, r.sc, r.first, r.last, top=40):
            track = keys.track_id(row.key)
            if row.plays > 0 and track in r.visible.tracks and track and len(per_month[row.month]) < 8:
                per_month[row.month].append(track)
        ids = [t for m in sorted(per_month) for t in per_month[m]]
    elif key == "late_night":
        # plays known only to the day were not necessarily at night: they're in no hour
        night = reader.recordings(r.db, r.sc, r.first, r.last, only=reader.Only(hours=NIGHT_HOURS))
        ids = [row.track_id for row in night if row.track_id in r.visible.tracks and row.track_id][:50]
    elif key == "discoveries":
        ids = _top_ids(r, _new_tracks(r), limit=50)
    elif key == "most_repeated":
        ids = [track for d in r.repeats(50) if (track := keys.track_id(d.key)) is not None]
    else:
        raise NotFound("Unknown Rewind playlist.")
    return list(dict.fromkeys(ids))


def _new_tracks(r: stats.Reading) -> set[uuid.UUID]:
    """The tracks first played (as far as the history knows) in the period."""
    return {t for t, row in r.visible.tracks.items() if row.plays > 0} - r.known_before


def _discovered_genre(r: stats.Reading) -> list[uuid.UUID]:
    """The genre most of the new tracks have, and those of them."""
    from sonara.models import Genre

    new = _new_tracks(r)
    if not new:
        return []
    effective = stats.effective_genres(select(Track.id).where(in_values(Track.id, list(new))))
    of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for track_id, genre_id in r.db.execute(select(effective.c.track_id, effective.c.genre_id)):
        of[genre_id].add(track_id)
    if not of:
        return []
    names = dict(r.db.execute(select(Genre.id, Genre.name).where(in_values(Genre.id, list(of)))).all())
    best = min(of, key=lambda g: (-len(of[g]), names.get(g, ""), str(g)))
    return _top_ids(r, of[best], limit=50)


def _forgotten(r: stats.Reading) -> list[uuid.UUID]:
    """Played a lot before the period, not at all during its last three months (up to today, while it's running)."""
    bounds = reader.first_last(r.db, r.sc)
    if bounds is None:
        return []
    recent = r.last - timedelta(days=89)
    if r.period.start is None:
        before = recent - timedelta(days=1)
    else:
        before, recent = r.first - timedelta(days=1), max(r.first, recent)
    loved = [
        row for row in reader.recordings(r.db, r.sc, bounds[0], before, limit=600) if row.track_id is not None
    ]
    if not loved:
        return []
    lately = {
        row.key for row in reader.recordings(r.db, r.sc, recent, r.last, keys=[row.key for row in loved])
    }
    left = [row.track_id for row in loved[:300] if row.key not in lately and row.track_id is not None]
    shown = reader.visible_tracks(r.db, r.sc, left)
    return [t for t in left if t in shown][:50]


@imported_history.serving("rewind")
def snapshot(db: Session, user: User, kind: str, p: stats.Period) -> dict[str, list[str]]:
    """Every collection's track ids, frozen with a finalized report (tracks that can't be played right now are
    kept, and left out when the playlist is served)."""
    del kind
    r = stats.Reading(db, user, p)
    return {key: [str(i) for i in _build_raw(r, key)] for key in COLLECTIONS}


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
        r = stats.Reading(db, user, p)
        return {key: _available(db, _build_raw(r, key)) for key in COLLECTIONS}, False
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
