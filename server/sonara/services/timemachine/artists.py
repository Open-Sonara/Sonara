"""Artist journeys (decisions §7.5, spec 56.19). **Owned by BR (rediscovery).**

:func:`top_artists`: the person's most played artists of a period (or of all their history), credited like
Statistics (a duet counts for both performers); plays of recordings not in the library are counted as "N plays not
matched to your library" and never attributed by name.

:func:`journey`: the person's history with one artist (an artist their restrictions hide answers 404): the first
known listen, plays per month over the artist's span, top recordings and albums, the peak quarter, plays per year
with how they changed, the version types played, forgotten favorites of the artist, Watch releases after the last
known play (labelled: the person hasn't listened to them), and the artist's release chronology beside the person's
discovery chronology (first known listen per album). ``modes`` lists recording keys for BM's ``artist_journey``
strategy (``history``, ``introduction``, ``favorite_era``, ``forgotten``, ``then_and_now``: your most played of theirs,
then what they released after your span with them, from BE's ``then_and_now`` recommendations). Shared as subject
``artist_journey``. :func:`has_history` says whether there is a journey to show without building it (the artist
page's "Your history" link).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.sql import in_values
from sonara.models import Album, Artist, TimeMachineForgotten, Track, User
from sonara.services import restrictions
from sonara.services.timemachine import history, items, rediscovery
from sonara.services.timemachine.history import (
    HistoryScope,
    RecordingRow,
    month_end,
    month_start,
    months_between,
)
from sonara.services.timemachine.periods import Period

__all__ = ["MAX_TIMELINE_MONTHS", "has_history", "journey", "share_snapshot", "top_artists"]

MAX_TIMELINE_MONTHS = 480  # 40 years
TOP = 10
INTRODUCTION = 20
RELEASES_AFTER = 20
FREQUENCY_CHANGE = (
    0.5  # a year with half again as many plays as the year before (or half as many) is a change
)


def _visible_artists(db: Session, user: User, ids: list[uuid.UUID]) -> dict[uuid.UUID, Artist]:
    if not ids:
        return {}
    with restrictions.scoped(db, user):
        return {a.id: a for a in db.scalars(select(Artist).where(in_values(Artist.id, ids)))}


def top_artists(db: Session, user: User, sc: HistoryScope, period: Period | None, *, limit: int = 50,
                offset: int = 0) -> dict[str, Any]:  # fmt: skip
    """``GET /timemachine/artists``: artists by plays in ``period`` (all history when None), paged."""
    if period is not None:
        first, last = period.start_day, min(period.end_day, sc.today)
    else:
        bounds = history.first_last(db, sc)
        first, last = (
            (month_start(bounds[0]), max(bounds[1], sc.today)) if bounds is not None else (sc.today, sc.today)
        )
    ranked = history.artists(db, sc, first, last, limit=None) if first <= last else history.Ranked([], 0)
    shown = _visible_artists(db, user, [e.id for e in ranked.items])
    entries = [e for e in ranked.items if e.id in shown]
    page = entries[offset : offset + limit]
    return {
        "items": [{"id": str(e.id), "name": shown[e.id].name, "plays": e.plays, "listened_ms": e.listened_ms,
                   "recordings": e.recordings, "share": e.share,
                   "first_played_on": history.local_day(e.first_at, None, sc.tz) if e.first_at else None,
                   "last_played_on": history.local_day(e.last_at, None, sc.tz) if e.last_at else None}
                  for e in page],
        "total": len(entries), "hidden": ranked.hidden, "unmatched_plays": ranked.unmatched_plays,
        "unmatched_label": f"{ranked.unmatched_plays} plays not matched to your library"
        if ranked.unmatched_plays else None,
        "offset": offset, "limit": limit, "period": period.out() if period is not None else None,
    }  # fmt: skip


def _artist(db: Session, user: User, artist_id: uuid.UUID) -> Artist:
    artist = _visible_artists(db, user, [artist_id]).get(artist_id)
    if artist is None:
        raise NotFound("Artist not found.")
    return artist


def _credited(db: Session, sc: HistoryScope, artist_id: uuid.UUID) -> list[uuid.UUID]:
    """The artist's credited tracks the person may see."""
    from sonara.services import statistics

    credited = statistics.credited_artists()
    ids = list(db.scalars(select(credited.c.track_id).where(credited.c.artist_id == artist_id).distinct()))
    if not ids:
        return []
    split = history.visible_rows(db, sc, [RecordingRow(f"t:{t}", t, None) for t in ids])
    return [t for t in ids if t in split.tracks]


def _quarter(month: date) -> tuple[int, int]:
    return month.year, (month.month - 1) // 3 + 1


def _build(db: Session, user: User, artist: Artist) -> dict[str, Any]:
    """The journey's data (see the module docstring); ``items`` are resolved separately."""
    sc = history.scope(db, user, ensure=False)
    track_ids = _credited(db, sc, artist.id)
    keys = [f"t:{t}" for t in track_ids]
    totals = {k: r for k, r in history.recording_totals(db, sc, keys).items() if r.plays and r.first_at}
    base: dict[str, Any] = {"artist": {"id": str(artist.id), "name": artist.name}, "plays": 0, "listened_ms": 0,
                            "recordings": 0, "first_known_listen": None, "last_known_listen": None,
                            "timeline": [], "top_recordings": [], "top_albums": [], "peak_quarter": None,
                            "years": [], "version_types": [], "forgotten": [], "releases_after_last_listen": [],
                            "release_chronology": [], "discovery_chronology": [],
                            "modes": {"history": [], "introduction": [], "favorite_era": [], "forgotten": [],
                                      "then_and_now": []}}  # fmt: skip
    if not totals:
        return {**base, "_rows": {}}
    played = sorted(totals.values(), key=lambda r: (r.first_at, r.key))
    cache: dict[date, list[history.EventRow]] = {}
    first = played[0]
    last = max(played, key=lambda r: (r.last_at, r.key))
    assert first.first_at is not None
    assert last.last_at is not None
    first_day, first_precision = rediscovery.known_day(db, sc, first.first_at, key=first.key, cache=cache)
    last_day, last_precision = rediscovery.known_day(db, sc, last.last_at, key=last.key, cache=cache)
    # plays per month over the artist's span (bounded), and per recording in each quarter
    months = months_between(first_day, last_day)[-MAX_TIMELINE_MONTHS:]
    timeline: list[dict[str, Any]] = []
    quarters: dict[tuple[int, int], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for month in months:
        rows = history.recordings(db, sc, month, month_end(month), keys=list(totals))
        plays = sum(r.plays for r in rows)
        timeline.append({"month": month.strftime("%Y-%m"), "plays": plays, "listened_ms": sum(r.listened_ms for r in rows),
                         "recordings": len(rows)})  # fmt: skip
        for r in rows:
            quarters[_quarter(month)][r.key] += r.plays
    quarter_plays: dict[tuple[int, int], int] = {q: sum(per.values()) for q, per in quarters.items()}
    best = max(quarter_plays, key=lambda q: (quarter_plays[q], -q[0], -q[1]), default=None)
    peak_out = None
    era_keys: list[str] = []
    if best is not None and quarter_plays[best]:
        year, q = best
        per_key = quarters[best]
        start = date(year, 3 * q - 2, 1)
        peak_out = {"label": f"{year} Q{q}", "start": start.strftime("%Y-%m"),
                    "end": date(year, 3 * q, 1).strftime("%Y-%m"), "plays": quarter_plays[best],
                    "period": f"range:{start.isoformat()}..{month_end(date(year, 3 * q, 1)).isoformat()}"}  # fmt: skip
        era_keys = [k for k, _ in sorted(per_key.items(), key=lambda kv: (-kv[1], kv[0]))]
    years: dict[int, int] = defaultdict(int)
    for entry in timeline:
        years[int(entry["month"][:4])] += entry["plays"]
    year_rows = []
    previous: int | None = None
    for year in sorted(years):
        plays = years[year]
        change = None
        if previous is not None:
            if plays > previous * (1 + FREQUENCY_CHANGE):
                change = "more"
            elif plays < previous * (1 - FREQUENCY_CHANGE):
                change = "less"
        year_rows.append({"year": year, "plays": plays, "change": change})
        previous = plays
    by_plays = sorted(played, key=lambda r: (-r.plays, -r.listened_ms, r.key))
    # albums: plays and first known listen per album
    table = Track.__table__
    album_of: dict[uuid.UUID, uuid.UUID] = {row[0]: row[1] for row in db.execute(select(table.c.id, table.c.album_id).where(
        in_values(table.c.id, [r.track_id for r in played if r.track_id]), table.c.album_id.isnot(None)))}  # fmt: skip
    album_plays: dict[uuid.UUID, list[RecordingRow]] = defaultdict(list)
    for r in played:
        if r.track_id in album_of:
            album_plays[album_of[r.track_id]].append(r)
    with restrictions.scoped(db, user):
        albums = {a.id: a for a in db.scalars(select(Album).where(in_values(Album.id, list(album_plays))))
                  } if album_plays else {}  # fmt: skip
    album_rows: list[dict[str, Any]] = []
    for album_id, rows in album_plays.items():
        album = albums.get(album_id)
        if album is None:
            continue
        opener = min(rows, key=lambda r: (r.first_at, r.key))
        assert opener.first_at is not None
        day, precision = rediscovery.known_day(db, sc, opener.first_at, key=opener.key, cache=cache)
        release = album.release_date.isoformat() if album.release_date else (
            str(album.original_year or album.release_year) if (album.original_year or album.release_year) else None)  # fmt: skip
        album_rows.append({"id": str(album.id), "title": album.title, "plays": sum(r.plays for r in rows),
                           "listened_ms": sum(r.listened_ms for r in rows), "release": release,
                           "first_known_listen": {"day": day, "precision": precision}})  # fmt: skip
    top_albums = sorted(album_rows, key=lambda a: (-a["plays"], a["title"].casefold(), a["id"]))[:TOP]
    release_order = sorted(
        (a for a in album_rows if a["release"]), key=lambda a: (a["release"], a["title"].casefold())
    )
    discovery_order = sorted(
        album_rows, key=lambda a: (a["first_known_listen"]["day"], a["title"].casefold())
    )
    from sonara.services.versions import service as versions

    types: dict[str, int] = defaultdict(int)
    for track_id, slugs in versions.active_types(db, [r.track_id for r in played if r.track_id]).items():
        for slug in slugs:
            types[slug] += totals[f"t:{track_id}"].plays
    forgotten = list(db.scalars(select(TimeMachineForgotten).where(
        TimeMachineForgotten.user_id == user.id, in_values(TimeMachineForgotten.recording_key, list(totals)),
        TimeMachineForgotten.state.in_(("candidate", "surfaced"))).order_by(
        TimeMachineForgotten.score.desc(), TimeMachineForgotten.recording_key)))  # fmt: skip
    return {
        **base,
        "plays": sum(r.plays for r in played), "listened_ms": sum(r.listened_ms for r in played),
        "recordings": len(played),
        "first_known_listen": {"day": first_day, "precision": first_precision, "recording_key": first.key},
        "last_known_listen": {"day": last_day, "precision": last_precision, "recording_key": last.key},
        "timeline": timeline, "timeline_truncated": len(months_between(first_day, last_day)) > MAX_TIMELINE_MONTHS,
        "top_albums": top_albums, "peak_quarter": peak_out, "years": year_rows,
        "version_types": [{"slug": s, "plays": p} for s, p in sorted(types.items(), key=lambda kv: (-kv[1], kv[0]))],
        "release_chronology": [{"id": a["id"], "title": a["title"], "release": a["release"]} for a in release_order],
        "discovery_chronology": [{"id": a["id"], "title": a["title"], "first_known_listen": a["first_known_listen"]}
                                 for a in discovery_order],
        "modes": {"history": [r.key for r in played], "introduction": [r.key for r in played[:INTRODUCTION]],
                  "favorite_era": era_keys, "forgotten": [f.recording_key for f in forgotten],
                  "then_and_now": _then_and_now(db, user, sc, artist, (first_day, last_day), by_plays)},
        "_rows": {"top": by_plays[:TOP], "forgotten": forgotten},
    }  # fmt: skip


def _releases_after(
    db: Session, user: User, artist_id: uuid.UUID, last_day: date | None
) -> list[dict[str, Any]]:
    """Watch's releases of the artist after the person's last known listen (they haven't listened to them)."""
    if last_day is None:
        return []
    from sonara.services.watch.releases import ReleaseFilters, list_releases

    page = list_releases(db, user, ReleaseFilters(artist_id=artist_id, date_from=last_day + timedelta(days=1), sort="date"),
                         limit=RELEASES_AFTER)  # fmt: skip
    return [{"release_group_id": str(r.release_group_id), "title": r.title, "date": r.date,
             "date_precision": r.date_precision, "primary_type": r.primary_type, "lifecycle": r.lifecycle,
             "album_id": str(r.album_id) if r.album_id else None, "listened": False,
             "label": "Released after your last known listen"} for r in page.items]  # fmt: skip


def _then_and_now(db: Session, user: User, sc: HistoryScope, artist: Artist, span: tuple[date, date],
                  played: list[RecordingRow]) -> list[str]:  # fmt: skip
    """``then_and_now``: the artist's recordings you played most over your span with them, then what the artist
    released after it (BE's ``then_and_now`` recommendations for that span, the artist's only)."""
    from sonara.services.timemachine import periods, recommend

    then = [r.key for r in played[:TOP]]
    within = periods.resolve(db, sc, f"range:{span[0].isoformat()}..{span[1].isoformat()}")
    later = [row.key for row in recommend.for_period(db, user, within, "then_and_now", limit=TOP * 5)
             if row.evidence.get("artist_id") == str(artist.id) and row.key not in then]  # fmt: skip
    return then + later[:TOP]


def has_history(db: Session, user: User, artist_id: uuid.UUID) -> dict[str, Any]:
    """Whether the person has a counted play of one of the artist's credited recordings they may see (sources and
    exclusions applied, as in :func:`journey`), read from the rollups (one index probe per recording). NotFound like
    :func:`journey`."""
    artist = _artist(db, user, artist_id)
    sc = history.scope(db, user, ensure=False)
    keys = [f"t:{t}" for t in _credited(db, sc, artist.id)]
    played = bool(keys) and bool(history.played_before(db, sc, keys, sc.today + timedelta(days=1)))
    return {"artist_id": str(artist.id), "has_history": played}


def journey(db: Session, user: User, artist_id: uuid.UUID) -> dict[str, Any]:
    """The person's history with one artist: first known listen, plays per month, top recordings and albums, peak
    quarter, forgotten recordings and Watch releases after the last known play. NotFound when the artist doesn't exist
    or the person's restrictions hide it."""
    artist = _artist(db, user, artist_id)
    data = _build(db, user, artist)
    rows = data.pop("_rows")
    if rows:
        top = items.resolve(db, user, [items.Row(r.key, evidence={"kinds": ["played"], "plays": r.plays,
                                                                  "listened_ms": r.listened_ms},
                                                 title=r.title, artist=r.artist, album=r.album) for r in rows["top"]])  # fmt: skip
        data["top_recordings"] = [i.out() for i in top.items]
        forgotten = items.resolve(db, user, [items.Row(f.recording_key, evidence=dict(f.evidence or {}),
                                                       title=f.title, artist=f.artist) for f in rows["forgotten"]])  # fmt: skip
        data["forgotten"] = [i.out() for i in forgotten.items]
    last = data["last_known_listen"]
    data["releases_after_last_listen"] = _releases_after(db, user, artist.id, last["day"] if last else None)
    data["labels"] = {"release_chronology": "When the artist released them",
                      "discovery_chronology": "When you first listened (first known listen)",
                      "releases_after_last_listen": "Released after your last known listen"}  # fmt: skip
    return data


def share_snapshot(db: Session, user: User, subject_id: uuid.UUID | None, redactions: dict[str, bool]
                   ) -> dict[str, Any]:  # fmt: skip
    """The frozen snapshot of an artist journey for an in-instance share (``artist_journey``): names, counts, months
    and days; no tracks to play. ``exact_timestamps`` and ``durations`` redactions drop days (months stay) and
    listening time."""
    if subject_id is None:
        raise NotFound("Artist not found.")
    artist = _artist(db, user, subject_id)
    data = _build(db, user, artist)
    rows = data.pop("_rows")
    data.pop("modes")
    top = list(rows.get("top") or [])
    table, albums = Track.__table__, Album.__table__
    labels = {t: (title, album) for t, title, album in db.execute(
        select(table.c.id, table.c.title, albums.c.title).outerjoin(albums, albums.c.id == table.c.album_id)
        .where(in_values(table.c.id, [r.track_id for r in top if r.track_id])))} if top else {}  # fmt: skip
    data["top_recordings"] = [{"track_id": str(r.track_id) if r.track_id else None,
                               "title": labels.get(r.track_id, (r.title, r.album))[0], "artist": artist.name,
                               "album": labels.get(r.track_id, (r.title, r.album))[1], "plays": r.plays,
                               "listened_ms": r.listened_ms} for r in top]  # fmt: skip
    data["forgotten"] = [{"track_id": str(f.track_id) if f.track_id else None, "title": f.title, "artist": f.artist}
                         for f in (rows.get("forgotten") or [])]  # fmt: skip
    last = data["last_known_listen"]
    # the artist's releases are theirs: a recipient who can't access the artist doesn't see them either
    data["releases_after_last_listen"] = [{**r, "artist_id": str(artist.id)} for r in _releases_after(
        db, user, artist.id, last["day"] if last else None)]  # fmt: skip
    # library ids by the keys recipients' restrictions are checked by (the artist itself, its albums)
    data["artist"] = {**data["artist"], "artist_id": str(artist.id)}
    for album in (*data["top_albums"], *data["release_chronology"], *data["discovery_chronology"]):
        album["album_id"] = album["id"]
    for key in ("first_known_listen", "last_known_listen"):
        if data.get(key):
            data[key] = {k: v for k, v in data[key].items() if k != "recording_key"}
    if redactions.get("exact_timestamps"):
        for key in ("first_known_listen", "last_known_listen"):
            if data.get(key):
                data[key] = {"month": data[key]["day"].strftime("%Y-%m")}
        for album in (*data["top_albums"], *data["discovery_chronology"]):
            fk = album.get("first_known_listen")
            if fk:
                album["first_known_listen"] = {"month": fk["day"].strftime("%Y-%m")}
    if redactions.get("durations"):
        data.pop("listened_ms", None)
        for entry in (*data["timeline"], *data["top_albums"], *data["top_recordings"]):
            entry.pop("listened_ms", None)
    return {"kind": "artist_journey", **_json(data)}


def _json(value: Any) -> Any:
    """Dates as ISO text (a snapshot is stored as JSON)."""
    if isinstance(value, dict):
        return {k: _json(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_json(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    return value


def _register() -> None:
    from sonara.services.timemachine import shares

    shares.register_subject("artist_journey", share_snapshot)


_register()
