"""Milestones and first known listens (decisions §7.2, spec 56.13). **Owned by BR (rediscovery).**

**Stored milestones** (``timemachine_milestones``), computed by the ``milestones`` job (queued after every rollup
rebuild, daily through ``rediscovery.queue_due`` and on request) from the history reads, sources and exclusions
applied:

* ``first_event``: the first known counted play; ``plays_100`` … ``plays_100000``: the Nth counted play,
  chronologically (day totals find the day, that day's events the exact play);
* ``top_day``: the day with the most listening time (``history.busiest``); ``longest_session``: the longest
  reconstructed session (``sessions.list_sessions``, read year by year);
* ``first_artist`` (one per artist credited on a played library recording, ``subject_key`` the artist id) and
  ``first_genre`` (one per top-level genre): the first known play of each;
* ``first_favorite``: the oldest favorite whose date is known; ``first_playlist``: the oldest playlist the person
  made (``custom`` or ``smart``: imported ones carry their import date).

Each keeps its provenance: the instant and its precision (a play known only to the day says so), the source of the
play and evidence. Copy says "first known": Sonara only knows the history it has. A recomputation updates rows in
place: when an older import moves a milestone earlier its date changes and its id stays. Imported history is never
treated as live: nothing here emits ``listening.milestone`` (the live event stays as it is).

**Events** (decisions §11.2): ``timemachine.milestone_discovered`` only for milestones reached by plays of the last
two days (new, or moved to such a day), at most three per run, none on the first computation or after an import.

**First known listens** of tracks and albums aren't stored: :func:`first_known` and :func:`first_listens` derive them
on demand (recordings of a period minus those played before it: ``history.played_before``).
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso
from sonara.models import Album, Artist, Favorite, Genre, Playlist, TimeMachineMilestone, Track, User
from sonara.services import restrictions
from sonara.services.timemachine import (
    config,
    events,
    history,
    items,
    jobs,
    keys,
    preferences,
    rediscovery,
    registry,
)
from sonara.services.timemachine.history import HistoryScope, RecordingRow, month_start
from sonara.services.timemachine.periods import Period

logger = logging.getLogger("sonara.timemachine.milestones")

__all__ = [
    "EVENT_DAYS",
    "FIRST_KNOWN",
    "KIND_TITLES",
    "compute",
    "first_known",
    "first_listens",
    "list_milestones",
    "list_page",
    "local_day",
    "out",
    "thresholds",
]

ALGORITHM_VERSION = registry.ALGORITHM_VERSIONS["milestones"]
EVENT_DAYS = 2  # milestones reached by plays of today and yesterday may be announced
MAX_EVENTS = 3
FIRST_KNOWN = ("first_event", "first_artist", "first_genre", "first_favorite", "first_playlist")
PLAY_KINDS = ("first_event", *registry.MILESTONE_PLAY_COUNTS, "top_day", "longest_session", "first_artist",
              "first_genre")  # fmt: skip
# announced first when more than three qualify in one run
_EVENT_ORDER = ("plays_100000", "plays_10000", "plays_1000", "plays_100", "longest_session", "top_day",
                "first_genre", "first_artist", "first_event")  # fmt: skip
KIND_TITLES: dict[str, str] = {
    "first_event": "First known listen",
    "plays_100": "100th play",
    "plays_1000": "1,000th play",
    "plays_10000": "10,000th play",
    "plays_100000": "100,000th play",
    "first_favorite": "First favorite",
    "first_playlist": "First playlist",
    "first_artist": "First known listen of an artist",
    "first_genre": "First known listen of a genre",
    "top_day": "Your busiest listening day",
    "longest_session": "Your longest listening session",
}
FIRST_LISTEN_KINDS = ("tracks", "albums", "artists")


def thresholds() -> dict[str, Any]:
    """What shapes the stored milestones besides history and scope (part of the stored result's signature)."""
    return {"counts": registry.MILESTONE_PLAY_COUNTS}


def local_day(row: TimeMachineMilestone, tz: str) -> date:
    """The milestone's local day (a day-precision one keeps its date)."""
    return history.local_day(row.occurred_at, row.precision, tz)


# --- computing ------------------------------------------------------------------------------------------------------


@dataclass
class _Found:
    kind: str
    subject_kind: str
    subject_key: str
    occurred_at: datetime
    precision: str
    subject_id: uuid.UUID | None = None
    label: str | None = None
    source_key: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)


def _year_days(db: Session, sc: HistoryScope, first: date, last: date) -> Iterator[list[history.DayTotals]]:
    """Day totals (every source) a year at a time, in day order."""
    year = first.year
    while year <= last.year:
        yield history.days(db, sc, max(first, date(year, 1, 1)), min(last, date(year, 12, 31)))
        year += 1


def _counted(db: Session, sc: HistoryScope, day: date) -> list[history.EventRow]:
    return [e for e in history.day_events(db, sc, day, day) if e.counted]


def _play(kind: str, event: history.EventRow, *, label: str, evidence: dict[str, Any]) -> _Found:
    return _Found(kind, "total" if kind != "first_event" else "track", "total", event.started_at,
                  event.time_precision, event.track_id if kind == "first_event" else None, label, event.source_key,
                  {"recording_key": event.key, "track_id": str(event.track_id) if event.track_id else None,
                   "day": event.local_day.isoformat(), **evidence})  # fmt: skip


def _from_days(db: Session, sc: HistoryScope, bounds: tuple[date, date], found: list[_Found],
               checkpoint: Callable[..., None] | None) -> int:  # fmt: skip
    """``first_event``, ``plays_N`` and ``top_day`` from the day totals. Returns the counted plays."""
    goals = sorted(registry.MILESTONE_PLAY_COUNTS.items(), key=lambda item: item[1])
    total = 0
    sources: set[str] = set()
    top: dict[date, history.Counts] = {}  # the most active day so far
    first_done = False
    per_day: dict[date, dict[str, int]] = {}
    for n, year in enumerate(_year_days(db, sc, bounds[0], max(bounds[1], sc.today))):
        per_day.clear()
        active: dict[date, history.Counts] = {}
        for d in year:
            active.setdefault(d.day, history.Counts()).add(d.counts())
            if d.plays:
                per_day.setdefault(d.day, {})[d.source_key] = d.plays
        if (day := history.busiest({**active, **top})) is not None:
            top = {day: active.get(day) or top[day]}
        for day in sorted(per_day):
            plays = sum(per_day[day].values())
            sources |= set(per_day[day])
            reached = [(kind, goal) for kind, goal in goals if total < goal <= total + plays]
            if not first_done or reached:
                counted = _counted(db, sc, day)
                if not first_done and counted:
                    found.append(_play("first_event", counted[0], label=KIND_TITLES["first_event"],
                                       evidence={"sources": sorted(sources)}))  # fmt: skip
                    first_done = True
                for kind, goal in reached:
                    index = goal - total - 1
                    if index < len(
                        counted
                    ):  # the rollups and raw events agree unless history changed meanwhile
                        found.append(_play(kind, counted[index], label=KIND_TITLES[kind],
                                           evidence={"count": goal, "sources": sorted(sources)}))  # fmt: skip
            total += plays
        if checkpoint is not None:
            checkpoint(step="days", years=n + 1)
    for day, counts in top.items():
        found.append(_Found("top_day", "day", "total", rediscovery.at_day(day), "day", None, KIND_TITLES["top_day"], None,
                            {"day": day.isoformat(), "plays": counts.plays, "listened_ms": counts.listened_ms}))  # fmt: skip
    return total


def _from_recordings(db: Session, sc: HistoryScope, bounds: tuple[date, date], found: list[_Found]) -> int:
    """``first_artist`` and ``first_genre`` from every played library recording's first counted play."""
    from sonara.services import statistics

    rows = [r for r in history.recordings(db, sc, month_start(bounds[0]), max(bounds[1], sc.today))
            if r.track_id is not None and r.first_at is not None]  # fmt: skip
    by_track = {r.track_id: r for r in rows if r.track_id is not None}
    if not by_track:
        return 0
    table = (
        Track.__table__
    )  # Core: stored for the person whatever their restrictions; readers filter hidden ones
    ids = list(by_track)
    firsts: dict[uuid.UUID, RecordingRow] = {}
    credited = statistics.credited_artists(select(table.c.id).where(in_values(table.c.id, ids)))
    for track_id, artist_id in db.execute(select(credited.c.track_id, credited.c.artist_id).distinct()):
        row = by_track[track_id]
        best = firsts.get(artist_id)
        if best is None or (row.first_at, row.key) < (best.first_at, best.key):
            firsts[artist_id] = row
    genres = {g.id: g for g in db.execute(select(Genre.__table__.c.id, Genre.__table__.c.parent_id,
                                                 Genre.__table__.c.name)).all()}  # fmt: skip

    def root(genre_id: uuid.UUID) -> uuid.UUID:
        seen: set[uuid.UUID] = set()
        while (
            genres.get(genre_id) is not None
            and genres[genre_id].parent_id is not None
            and genre_id not in seen
        ):
            seen.add(genre_id)
            genre_id = genres[genre_id].parent_id
        return genre_id

    genre_firsts: dict[uuid.UUID, RecordingRow] = {}
    effective = statistics.effective_genres(select(table.c.id).where(in_values(table.c.id, ids)))
    for track_id, genre_id in db.execute(select(effective.c.track_id, effective.c.genre_id).distinct()):
        top = root(genre_id)
        row = by_track[track_id]
        best = genre_firsts.get(top)
        if best is None or (row.first_at, row.key) < (best.first_at, best.key):
            genre_firsts[top] = row
    names: dict[uuid.UUID, str] = {row[0]: row[1] for row in db.execute(select(Artist.__table__.c.id, Artist.__table__.c.name).where(
        in_values(Artist.__table__.c.id, list(firsts))))} if firsts else {}  # fmt: skip
    cache: dict[date, list[history.EventRow]] = {}
    for kind, subject_kind, winners, label_of in (
        ("first_artist", "artist", firsts, lambda i: names.get(i)),
        ("first_genre", "genre", genre_firsts, lambda i: genres[i].name if i in genres else None),
    ):
        for subject, row in winners.items():
            assert row.first_at is not None
            day, precision = rediscovery.known_day(db, sc, row.first_at, key=row.key, cache=cache)
            found.append(_Found(kind, subject_kind, str(subject), row.first_at, precision, subject, label_of(subject),
                                _source_of(row), {"recording_key": row.key, "track_id": str(row.track_id),
                                                  "day": day.isoformat()}))  # fmt: skip
    return len(firsts)


def _source_of(row: RecordingRow) -> str | None:
    """A recording's source when all its plays came from one (else None: several)."""
    return next(iter(row.sources)) if len(row.sources) == 1 else None


def _from_library(db: Session, user: User, sc: HistoryScope, found: list[_Found]) -> None:
    """``first_favorite`` (date known) and ``first_playlist`` (made by the person)."""
    fav = db.execute(select(Favorite.entity_type, Favorite.entity_id, Favorite.created_at)
                     .where(Favorite.user_id == user.id, Favorite.date_known.is_(True),
                            Favorite.entity_type.in_(("track", "album", "artist", "playlist")))
                     .order_by(Favorite.created_at, Favorite.entity_id).limit(1)).first()  # fmt: skip
    if fav is not None:
        found.append(_Found("first_favorite", "favorite", "total", fav.created_at, "second", fav.entity_id,
                            _name(db, fav.entity_type, fav.entity_id), None,
                            {"entity_type": fav.entity_type,
                             "day": history.local_day(fav.created_at, None, sc.tz).isoformat()}))  # fmt: skip
    pl = db.execute(select(Playlist.id, Playlist.name, Playlist.created_at)
                    .where(Playlist.owner_id == user.id, Playlist.kind.in_(("custom", "smart")))
                    .order_by(Playlist.created_at, Playlist.id).limit(1)).first()  # fmt: skip
    if pl is not None:
        found.append(_Found("first_playlist", "playlist", "total", pl.created_at, "second", pl.id, pl.name, None,
                            {"day": history.local_day(pl.created_at, None, sc.tz).isoformat()}))  # fmt: skip


def _name(db: Session, entity_type: str, entity_id: uuid.UUID) -> str | None:
    table = {"track": Track.__table__, "album": Album.__table__, "artist": Artist.__table__,
             "playlist": Playlist.__table__}[entity_type]  # fmt: skip
    column = table.c.name if "name" in table.c else table.c.title
    value = db.scalar(select(column).where(table.c.id == entity_id))
    return str(value)[:500] if value is not None else None


def _session_time(value: Any) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def _sessions(db: Session, sc: HistoryScope, bounds: tuple[date, date], run: rediscovery.Run,
              existing: TimeMachineMilestone | None, found: list[_Found]) -> dict[str, Any]:  # fmt: skip
    """``longest_session`` from the reconstructed sessions: all history the first time (or after an import or a
    scope change), then from the day before the previous run on. Returns the summary to keep
    (``sessions_through``)."""
    from sonara.services.timemachine import sessions

    previous = (run.previous.summary or {}) if run.previous is not None else {}
    through = previous.get("sessions_through")
    full = (run.quiet or through is None or existing is None or run.previous is None
            or run.previous.signature != rediscovery.signature(sc, thresholds()))  # fmt: skip
    best: dict[str, Any] | None = None
    best_minutes = -1.0
    if not full and existing is not None:
        best_minutes = float((existing.evidence or {}).get("minutes") or 0)
    start = (
        bounds[0]
        if full or through is None
        else max(bounds[0], date.fromisoformat(through) - timedelta(days=1))
    )
    end = max(bounds[1], sc.today)
    for year in range(start.year, end.year + 1):
        for s in sessions.list_sessions(db, sc, max(start, date(year, 1, 1)), min(end, date(year, 12, 31))):
            minutes = (_session_time(s["end"]) - _session_time(s["start"])).total_seconds() / 60
            if minutes > best_minutes:
                best, best_minutes = s, minutes
    if best is not None:
        started = _session_time(best["start"])
        # a session keeps one source: its plays' source key (``sources`` is ``[{key, name}]``)
        source_keys = [str(src["key"]) for src in best.get("sources") or []]
        found.append(_Found("longest_session", "session", "total", started, "minute" if best.get("approximate")
                            else "second", uuid.UUID(str(best["id"])), KIND_TITLES["longest_session"],
                            source_keys[0] if len(source_keys) == 1 else None,
                            {"minutes": round(best_minutes, 1), "plays": int(best.get("plays") or 0),
                             "end": _session_time(best["end"]).isoformat(),
                             "day": history.local_day(started, None, sc.tz).isoformat()}))  # fmt: skip
    elif not full and existing is not None:
        found.append(_Found(existing.kind, existing.subject_kind, existing.subject_key, existing.occurred_at,
                            existing.precision, existing.subject_id, existing.label, existing.source_key,
                            dict(existing.evidence or {})))  # fmt: skip
    return {"sessions_through": end.isoformat()}


def compute(db: Session, user: User, *, now: datetime | None = None,
            checkpoint: Callable[..., None] | None = None) -> dict[str, Any]:  # fmt: skip
    """Recompute the person's stored milestones (see the module docstring). Flushes; the caller commits."""
    sc = history.scope(db, user, now=now)
    run = rediscovery.begin(db, user, "milestones", now=now)
    existing = {(r.kind, r.subject_key): r for r in db.scalars(select(TimeMachineMilestone)
                                                               .where(TimeMachineMilestone.user_id == user.id))}  # fmt: skip
    found: list[_Found] = []
    bounds = history.first_last(db, sc)
    summary: dict[str, Any] = {"plays": 0, "artists": 0}
    if bounds is not None:
        summary["plays"] = _from_days(db, sc, bounds, found, checkpoint)
        summary["artists"] = _from_recordings(db, sc, bounds, found)
        summary.update(_sessions(db, sc, bounds, run, existing.get(("longest_session", "total")), found))
    _from_library(db, user, sc, found)
    changed: list[TimeMachineMilestone] = []
    for f in found:
        row = existing.pop((f.kind, f.subject_key), None)
        moved = row is None or row.occurred_at != f.occurred_at
        if row is None:
            row = TimeMachineMilestone(
                id=uuid.uuid4(), user_id=user.id, kind=f.kind, subject_key=f.subject_key
            )
            db.add(row)
        row.subject_kind, row.subject_id, row.label = f.subject_kind, f.subject_id, f.label
        row.occurred_at, row.precision, row.source_key = f.occurred_at, f.precision, f.source_key
        row.evidence, row.algorithm_version = f.evidence, ALGORITHM_VERSION
        if moved:
            changed.append(row)
    for row in existing.values():
        db.delete(row)
    db.flush()
    sent = 0
    if not run.quiet:
        since = sc.today - timedelta(days=EVENT_DAYS - 1)
        due = [r for r in changed if r.kind in PLAY_KINDS and local_day(r, sc.tz) >= since]
        due.sort(key=lambda r: (_EVENT_ORDER.index(r.kind), r.occurred_at))
        for row in due[:MAX_EVENTS]:
            events.emit(db, user.id, "timemachine.milestone_discovered", {
                "milestone_id": row.id, "kind": row.kind, "subject_id": row.subject_id,
                "date": local_day(row, sc.tz)})  # fmt: skip
            row.notified_at = run.started_at
            sent += 1
    summary.update({"milestones": len(found), "changed": len(changed), "events": sent, "quiet": run.quiet})
    rediscovery.finish(db, run, sc, extra=thresholds(), summary=summary)
    db.flush()
    return summary


# --- reading --------------------------------------------------------------------------------------------------------


def _hidden(
    db: Session, user: User, sc: HistoryScope, rows: Sequence[TimeMachineMilestone]
) -> set[uuid.UUID]:
    """Milestones whose subject the person may not see now (restricted or excluded tracks, albums, artists)."""
    ex = sc.exclusions
    out: set[uuid.UUID] = set()
    by_type: dict[str, dict[uuid.UUID, list[uuid.UUID]]] = {}
    for row in rows:
        key = (row.evidence or {}).get("recording_key")
        if isinstance(key, str) and ex.excludes_key(key):
            out.add(row.id)
            continue
        if row.subject_id is None:
            continue
        entity = {"artist": "artist", "track": "track"}.get(row.subject_kind)
        if row.subject_kind == "favorite":
            entity = (row.evidence or {}).get("entity_type")
        if (entity == "artist" and row.subject_id in ex.artist_ids) or (
            entity == "album" and row.subject_id in ex.album_ids
        ):
            out.add(row.id)
        elif entity in ("track", "album", "artist"):
            by_type.setdefault(entity, {}).setdefault(row.subject_id, []).append(row.id)
    if not sc.restrictions.active or not by_type:
        return out
    models: dict[str, Any] = {"track": Track, "album": Album, "artist": Artist}
    with restrictions.scoped(db, user):
        for entity, subjects in by_type.items():
            model = models[entity]
            seen = set(db.scalars(select(model.id).where(in_values(model.id, list(subjects)))))
            exists = set(db.scalars(select(model.__table__.c.id).where(in_values(model.__table__.c.id,
                                                                                 list(subjects)))))  # fmt: skip
            for subject, ids in subjects.items():
                if subject in exists and subject not in seen:
                    out.update(ids)
    return out


def _stored(db: Session, user: User, sc: HistoryScope, *, first: date | None, last: date | None,
            kinds: Sequence[str] | None) -> tuple[list[TimeMachineMilestone], int]:  # fmt: skip
    stmt = select(TimeMachineMilestone).where(TimeMachineMilestone.user_id == user.id)
    if kinds:
        stmt = stmt.where(TimeMachineMilestone.kind.in_(list(kinds)))
    if first is not None or last is not None:
        lo, hi = history.event_bounds(first or date(1900, 1, 1), last or date(9999, 12, 30))
        stmt = stmt.where(TimeMachineMilestone.occurred_at >= lo, TimeMachineMilestone.occurred_at < hi)
    rows = list(db.scalars(stmt))
    order = {k: i for i, k in enumerate(registry.MILESTONE_KINDS)}
    rows.sort(key=lambda r: (r.occurred_at, order.get(r.kind, len(order)), r.label or "", r.subject_key))
    if first is not None or last is not None:
        rows = [r for r in rows if (first is None or local_day(r, sc.tz) >= first)
                and (last is None or local_day(r, sc.tz) <= last)]  # fmt: skip
    hidden = _hidden(db, user, sc, rows)
    return [r for r in rows if r.id not in hidden], len(hidden)


def list_milestones(
    db: Session,
    user: User,
    *,
    first: date | None = None,
    last: date | None = None,
    kinds: Sequence[str] | None = None,
) -> list[TimeMachineMilestone]:
    """The person's stored milestones (verified only), oldest first, optionally those whose local day lies in
    ``first``…``last`` and of ``kinds``. Milestones whose subject is hidden by the person's restrictions or excluded
    are left out."""
    sc = history.scope(db, user, ensure=False)
    return _stored(db, user, sc, first=first, last=last, kinds=kinds)[0]


def out(row: TimeMachineMilestone, tz: str, item: dict[str, Any] | None = None) -> dict[str, Any]:
    """One milestone for the API (JSON-ready: Rewind stores it in its report): its kind's title, label, local day,
    precision (``occurred_at``, in UTC, only when the time is known), whether it's a "first known" one and whether
    imported history reached it. A subject in the library is also named by ``track_id``, ``album_id`` or
    ``artist_id`` (shares apply their recipients' restrictions to those)."""
    day = local_day(row, tz)
    sources = (row.evidence or {}).get("sources") or ([row.source_key] if row.source_key else [])
    out: dict[str, Any] = {
        "id": str(row.id), "kind": row.kind, "title": KIND_TITLES.get(row.kind, row.kind), "label": row.label,
        "subject_kind": row.subject_kind, "subject_id": str(row.subject_id) if row.subject_id else None,
        "day": day.isoformat(),
        "occurred_at": utc_iso(row.occurred_at) if row.precision != "day" else None,
        "precision": row.precision, "first_known": row.kind in FIRST_KNOWN, "source_key": row.source_key,
        "imported": any(s != keys.NATIVE for s in sources), "evidence": row.evidence or {}, "item": item,
        "notified_at": utc_iso(row.notified_at),
    }  # fmt: skip
    entity = _library_entity(row)
    if entity is not None and row.subject_id is not None:
        out[f"{entity}_id"] = str(row.subject_id)
    return out


def _library_entity(row: TimeMachineMilestone) -> str | None:
    """``track``, ``album`` or ``artist`` when the milestone's subject is that library entity."""
    if row.subject_kind in ("track", "album", "artist"):
        return row.subject_kind
    if row.subject_kind == "favorite":
        entity = (row.evidence or {}).get("entity_type")
        return entity if entity in ("track", "album", "artist") else None
    return None


def _items(db: Session, user: User, rows: Sequence[TimeMachineMilestone]) -> dict[uuid.UUID, dict[str, Any]]:
    """The recording of play milestones (``first_event``, ``plays_N``, first artist/genre listens) as list items."""
    wanted = [(r.id, (r.evidence or {}).get("recording_key")) for r in rows]
    pairs = [(i, k) for i, k in wanted if isinstance(k, str)]
    if not pairs:
        return {}
    found = items.resolve(db, user, [items.Row(k, evidence={"kinds": ["played"]}) for _, k in pairs])
    by_key = {i.key: i.out() for i in found.items}
    return {row_id: by_key[k] for row_id, k in pairs if k in by_key}


def list_page(db: Session, user: User, sc: HistoryScope, *, period: Period | None = None,
              kinds: Sequence[str] | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:  # fmt: skip
    """``GET /timemachine/milestones``: stored milestones, chronological, paged, with how fresh they are. Computed
    during the request the first time for a small history; otherwise a ``milestones`` job is queued when the stored
    ones are stale (``pending``) and the stored ones answer meanwhile."""
    job = _ensure(db, user, sc)
    rows, hidden = _stored(db, user, sc, first=period.start_day if period else None,
                           last=period.end_day if period else None, kinds=kinds)  # fmt: skip
    page = rows[offset : offset + limit]
    found = _items(db, user, page)
    run = rediscovery.last_run(db, user.id, "milestones")
    return {"items": [out(r, sc.tz, found.get(r.id)) for r in page], "total": len(rows), "hidden": hidden,
            "offset": offset, "limit": limit, "computed_at": run.computed_at if run is not None else None,
            "pending": job is not None, "job_id": str(job.id) if job is not None else None,
            "period": period.out() if period is not None else None,
            "warnings": [registry.warning("restricted_hidden")] if hidden else []}  # fmt: skip


def _ensure(db: Session, user: User, sc: HistoryScope) -> Any:
    """Compute now (first time, small history) or queue a recomputation when stale; the active job or None."""
    if rediscovery.last_run(db, user.id, "milestones") is None and rediscovery.small_history(db, user.id):
        compute(db, user)
        return None
    if rediscovery.stale(db, user, "milestones", sc, extra=thresholds()):
        return rediscovery.queue(db, user.id, "milestones")
    return rediscovery.active_job(db, "milestones", user.id)


# --- first known listens (on demand) --------------------------------------------------------------------------------


def first_known(db: Session, sc: HistoryScope, *, recording_keys: Sequence[str] = (),
                album_ids: Sequence[uuid.UUID] = ()) -> dict[str, dict[str, Any]]:  # fmt: skip
    """First known listens of recordings (by key) and albums (by id, as text): ``{day, precision, recording_key}``
    from all-time totals (rollups where aggregated). Albums count their tracks' plays (restrictions aren't applied
    here: callers name only what the person may see)."""
    album_keys: dict[str, list[str]] = {}
    if album_ids:
        table = Track.__table__
        for track_id, album_id in db.execute(select(table.c.id, table.c.album_id)
                                             .where(in_values(table.c.album_id, list(album_ids)))):  # fmt: skip
            album_keys.setdefault(str(album_id), []).append(f"t:{track_id}")
    wanted = list(dict.fromkeys([*recording_keys, *(k for ks in album_keys.values() for k in ks)]))
    totals = history.recording_totals(db, sc, wanted)
    cache: dict[date, list[history.EventRow]] = {}

    def entry(row: RecordingRow) -> dict[str, Any]:
        assert row.first_at is not None
        day, precision = rediscovery.known_day(db, sc, row.first_at, key=row.key, cache=cache)
        return {"day": day, "precision": precision, "recording_key": row.key}

    result: dict[str, dict[str, Any]] = {}
    for key in recording_keys:
        row = totals.get(key)
        if row is not None and row.first_at is not None and row.plays:
            result[key] = entry(row)
    for album, ks in album_keys.items():
        played = [totals[k] for k in ks if k in totals and totals[k].first_at is not None and totals[k].plays]
        if played:
            result[album] = entry(min(played, key=lambda r: (r.first_at, r.key)))
    return result


def first_listens(db: Session, user: User, sc: HistoryScope, period: Period, *, kind: str = "tracks",
                  limit: int = 50, offset: int = 0) -> dict[str, Any]:  # fmt: skip
    """``GET /timemachine/first-listens``: the recordings (``tracks``), ``albums`` or ``artists`` first known in the
    period (played in it, never before it), in order of their first known listen. Unmatched recordings appear as
    references among tracks and are never attributed to albums or artists by name."""
    if kind not in FIRST_LISTEN_KINDS:
        raise ValueError(f"unknown first-listens kind {kind!r}")
    end = min(period.end_day, sc.today)
    rows = history.recordings(db, sc, period.start_day, end, order="first") if period.start_day <= end else []
    before = history.played_before(db, sc, [r.key for r in rows], period.start_day)
    fresh = [r for r in rows if r.key not in before and r.first_at is not None]
    base = {"kind": kind, "period": period.out(), "offset": offset, "limit": limit, "first_known": True}
    cache: dict[date, list[history.EventRow]] = {}

    def known(row: RecordingRow) -> dict[str, Any]:
        assert row.first_at is not None
        day, precision = rediscovery.known_day(db, sc, row.first_at, key=row.key, cache=cache)
        return {"day": day, "precision": precision, "at": row.first_at if precision != "day" else None}

    if kind == "tracks":
        hidden = rediscovery.hidden_tracks(db, sc, [r.track_id for r in fresh])
        shown = [r for r in fresh if r.track_id not in hidden]
        page = shown[offset : offset + limit]
        found = items.resolve(db, user, [items.Row(r.key, evidence={"kinds": ["played"], "plays": r.plays},
                                                   title=r.title, artist=r.artist, album=r.album) for r in page])  # fmt: skip
        by_key = {r.key: r for r in page}
        entries = [{**i.out(), "first_known": known(by_key[i.key])} for i in found.items]
        return {**base, "items": entries, "total": len(shown), "hidden": len(fresh) - len(shown) + found.hidden,
                "unmatched": sum(1 for r in shown if r.track_id is None)}  # fmt: skip
    split = history.visible_rows(db, sc, rows)
    visible = dict(split.tracks)
    if kind == "albums":
        return {**base, **_first_albums(db, user, sc, period, visible, known, limit, offset)}
    return {**base, **_first_artists(db, user, sc, period, visible, known, limit, offset)}


def _first_entities(db: Session, sc: HistoryScope, period: Period, groups: dict[uuid.UUID, list[RecordingRow]],
                    members: Callable[[list[uuid.UUID]], dict[uuid.UUID, list[str]]]
                    ) -> list[tuple[uuid.UUID, RecordingRow]]:  # fmt: skip
    """Entities (albums or artists) of the period's visible recordings none of whose recordings was played before
    the period, with their first recording in it, in order of first known listen."""
    every = members(list(groups))
    before = history.played_before(db, sc, [k for ks in every.values() for k in ks], period.start_day)
    out = []
    for entity, rows in groups.items():
        if any(k in before for k in every.get(entity, [])):
            continue
        first = min(
            (r for r in rows if r.first_at is not None), key=lambda r: (r.first_at, r.key), default=None
        )
        if first is not None:
            out.append((entity, first))
    out.sort(key=lambda pair: (pair[1].first_at, str(pair[0])))
    return out


def _first_albums(db: Session, user: User, sc: HistoryScope, period: Period, visible: dict[uuid.UUID, RecordingRow],
                  known: Callable[[RecordingRow], dict[str, Any]], limit: int, offset: int) -> dict[str, Any]:  # fmt: skip
    table = Track.__table__
    groups: dict[uuid.UUID, list[RecordingRow]] = defaultdict(list)
    if visible:
        for track_id, album_id in db.execute(select(table.c.id, table.c.album_id).where(
                in_values(table.c.id, list(visible)), table.c.album_id.isnot(None))):  # fmt: skip
            groups[album_id].append(visible[track_id])

    def members(album_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
        found: dict[uuid.UUID, list[str]] = defaultdict(list)
        if album_ids:
            for track_id, album_id in db.execute(select(table.c.id, table.c.album_id)
                                                 .where(in_values(table.c.album_id, album_ids))):  # fmt: skip
                found[album_id].append(f"t:{track_id}")
        return found

    ranked = _first_entities(db, sc, period, groups, members)
    page = ranked[offset : offset + limit]
    with restrictions.scoped(db, user):
        albums = {a.id: a for a in db.scalars(select(Album).where(in_values(Album.id, [i for i, _ in page])))} if page else {}  # fmt: skip
    entries = []
    for album_id, row in page:
        album = albums.get(album_id)
        if album is None:
            continue
        entries.append({"id": str(album.id), "title": album.title,
                        "artist": album.album_artist.name if getattr(album, "album_artist", None) else None,
                        "first_recording_key": row.key, "first_known": known(row)})  # fmt: skip
    return {"items": entries, "total": len(ranked), "hidden": 0}


def _first_artists(db: Session, user: User, sc: HistoryScope, period: Period, visible: dict[uuid.UUID, RecordingRow],
                   known: Callable[[RecordingRow], dict[str, Any]], limit: int, offset: int) -> dict[str, Any]:  # fmt: skip
    from sonara.services import statistics

    table = Track.__table__
    groups: dict[uuid.UUID, list[RecordingRow]] = defaultdict(list)
    if visible:
        credited = statistics.credited_artists(select(table.c.id).where(in_values(table.c.id, list(visible))))
        for track_id, artist_id in db.execute(select(credited.c.track_id, credited.c.artist_id).distinct()):
            groups[artist_id].append(visible[track_id])

    def members(artist_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
        found: dict[uuid.UUID, list[str]] = defaultdict(list)
        if artist_ids:
            every = statistics.credited_artists()
            for track_id, artist_id in db.execute(select(every.c.track_id, every.c.artist_id).distinct()
                                                  .where(in_values(every.c.artist_id, artist_ids))):  # fmt: skip
                found[artist_id].append(f"t:{track_id}")
        return found

    ranked = _first_entities(db, sc, period, groups, members)
    with restrictions.scoped(db, user):
        ids = [i for i, _ in ranked]
        seen = set(db.scalars(select(Artist.id).where(in_values(Artist.id, ids)))) if ids else set()
    ranked = [(i, r) for i, r in ranked if i in seen]
    page = ranked[offset : offset + limit]
    names: dict[uuid.UUID, str] = {row[0]: row[1] for row in db.execute(select(Artist.__table__.c.id, Artist.__table__.c.name).where(
        in_values(Artist.__table__.c.id, [i for i, _ in page])))} if page else {}  # fmt: skip
    entries = [{"id": str(i), "name": names.get(i), "first_recording_key": r.key, "first_known": known(r)}
               for i, r in page]  # fmt: skip
    return {"items": entries, "total": len(ranked), "hidden": 0}


# --- timeline markers, Rewind, jobs and follow-ups ------------------------------------------------------------------


def _markers(db: Session, user: User, sc: HistoryScope, first: date, last: date) -> list[Any]:
    """Stored milestones on the timeline; first listens of artists and genres are grouped per day."""
    from sonara.services.timemachine.stats import Marker

    rows, _ = _stored(db, user, sc, first=first, last=last, kinds=None)
    out: list[Marker] = []
    grouped: dict[tuple[date, str], list[TimeMachineMilestone]] = defaultdict(list)
    for row in rows:
        day = local_day(row, sc.tz)
        if row.kind in ("first_artist", "first_genre"):
            grouped[(day, row.kind)].append(row)
            continue
        label = KIND_TITLES[row.kind] if not row.label or row.label == KIND_TITLES[row.kind] else (
            f"{KIND_TITLES[row.kind]}: {row.label}")  # fmt: skip
        out.append(Marker("milestone", day, label, id=str(row.id)))
    for (day, kind), members in sorted(grouped.items()):
        noun = "artist" if kind == "first_artist" else "genre"
        if len(members) == 1:
            out.append(Marker("milestone", day, f"First known listen of {members[0].label or 'an ' + noun}",
                              id=str(members[0].id)))  # fmt: skip
        else:
            out.append(Marker("milestone", day, f"First known listens of {len(members)} {noun}s",
                              count=len(members)))  # fmt: skip
    return out


def rewind_card(db: Session, user: User, first: date, last: date) -> dict[str, Any] | None:
    """Rewind's "Milestones" card for ``first``…``last``: the stored milestones inside it (None when Time Machine is
    off for the server or the person, or there are none). First known listens of artists and genres are counted,
    not listed."""
    if not config.enabled(db) or not preferences.enabled_for(db, user):
        return None
    sc = history.scope(db, user, ensure=False)
    rows, _ = _stored(db, user, sc, first=first, last=last, kinds=None)
    if not rows:
        return None
    listed = [r for r in rows if r.kind not in ("first_artist", "first_genre")]
    return {"type": "milestones", "title": "Milestones",
            "items": [out(r, sc.tz) for r in listed],
            "first_artists": sum(1 for r in rows if r.kind == "first_artist"),
            "first_genres": sum(1 for r in rows if r.kind == "first_genre"),
            "note": "Milestones are based on the listening history Sonara knows about."}  # fmt: skip


def _job(ctx: jobs.JobContext) -> dict[str, Any]:
    return compute(ctx.db, ctx.user, checkpoint=lambda **p: ctx.checkpoint(**p))


def _after_rebuild(db: Session, user: User) -> None:
    rediscovery.requeue(db, user, "milestones")


def _register() -> None:
    from sonara.services.timemachine import aggregates, stats

    jobs.register("milestones", _job)
    aggregates.after_rebuild.register("milestones", _after_rebuild, order=50, timemachine=True)
    stats.register_marker("milestones", _markers, order=50)


_register()
