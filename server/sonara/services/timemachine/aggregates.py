"""Time Machine rollups (decisions §5.3): building ``timemachine_days`` and ``timemachine_months``, marking months
dirty when history changes, and the follow-ups that run after a rebuild.

**The watermark.** Months before ``timemachine_state.complete_through`` are aggregated (unless dirty); the job moves
it to the 1st of the month containing the person's local today minus 32 days, so plays reported late (up to 30
days back, ``playback.record_event``) only land in months read raw, and native playback needs no hook.

**Invalidation.** Every path that changes listening history calls :func:`invalidate` (or :func:`invalidate_at`,
:func:`invalidate_tracks`) in its own transaction: the months it touched (widened by a day for time zones) are
marked dirty, so reads use raw events for them at once, and an ``aggregate`` job is queued after commit (one per
person: job key ``aggregate:<user id>``). A change of the person's time zone or of the rollup algorithm needs no
call: the state no longer matches, reads go raw and the next job rebuilds everything.

**Rebuilds.** One month at a time, each in its own transaction under the person's lock ``(41, crc32)``: the dirty
row is deleted first, then the month's rollups are replaced from raw events, ``complete_through`` and
``data_version`` move on, commit. A change committed while a month is rebuilt marks it dirty again, so nothing is
lost. After the loop: coverage is recomputed, ``after_rebuild`` follow-ups run (forgotten favorites, milestones,
listening-era invalidation register here), and the owner gets ``timemachine.coverage.updated``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, exists, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    ListeningEvent,
    TimeMachineDay,
    TimeMachineDirty,
    TimeMachineJob,
    TimeMachineMonth,
    TimeMachineState,
    User,
    UserPreferences,
)
from sonara.services.timemachine import jobs, keys, preferences, registry
from sonara.services.timemachine.history import (
    LOCAL_DAY_SQL,
    event_bounds,
    local_day,
    month_end,
    month_start,
    months_between,
)

logger = logging.getLogger("sonara.timemachine.aggregates")

ALGORITHM_VERSION = registry.ALGORITHM_VERSIONS["aggregate"]
WATERMARK_DAYS = 32
_QUEUED = "timemachine_queued"

__all__ = [
    "ALGORITHM_VERSION",
    "after_rebuild",
    "build",
    "ensure_state",
    "forget",
    "invalidate",
    "invalidate_at",
    "invalidate_tracks",
    "needing_work",
    "queue",
    "rebuild_now",
    "request_full_rebuild",
    "watermark",
]


def watermark(today: date) -> date:
    """The 1st of the month containing ``today`` minus 32 days: months before it can be aggregated."""
    return month_start(today - timedelta(days=WATERMARK_DAYS))


def _next_month(month: date) -> date:
    return month_end(month) + timedelta(days=1)


# --- follow-ups -----------------------------------------------------------------------------------------------------

FollowUp = Callable[[Session, User], Any]


@dataclass(frozen=True)
class _FollowUps:
    entries: dict[str, tuple[int, FollowUp]]

    def register(self, name: str, fn: FollowUp, *, order: int = 100) -> None:
        """Run ``fn(db, user)`` after every completed rebuild of a person's rollups (in ``order``; each in a
        savepoint: one that fails is logged and doesn't stop the others). Keep it cheap or queue a job from it."""
        self.entries[name] = (order, fn)

    def run(self, db: Session, user: User) -> dict[str, str]:
        outcome: dict[str, str] = {}
        for name, (_, fn) in sorted(self.entries.items(), key=lambda item: (item[1][0], item[0])):
            try:
                with db.begin_nested():
                    fn(db, user)
                outcome[name] = "ok"
            except Exception as exc:
                logger.exception("time machine follow-up %s failed", name)
                outcome[name] = f"{type(exc).__name__}"
        return outcome


after_rebuild = _FollowUps({})


# --- state ----------------------------------------------------------------------------------------------------------


def _has_history(db: Session, user_id: uuid.UUID) -> bool:
    return bool(db.scalar(select(exists().where(ListeningEvent.user_id == user_id))))


def ensure_state(db: Session, user: User | uuid.UUID, *, build: bool = True) -> TimeMachineState:
    """The person's state row, created on first use (with ``build``, the first rollup build is queued when they have
    any listening events; reads work from raw events meanwhile)."""
    user_id = user.id if isinstance(user, User) else user
    state = db.get(TimeMachineState, user_id)
    if state is not None:
        return state
    created = db.execute(insert(TimeMachineState).values(
        user_id=user_id, tz=preferences.zone_name(db, user_id), algorithm_version=ALGORITHM_VERSION, status="empty",
    ).on_conflict_do_nothing(index_elements=[TimeMachineState.user_id]).returning(TimeMachineState.user_id)).scalar()  # fmt: skip
    state = db.get(TimeMachineState, user_id)
    assert state is not None
    if created is not None and build and _has_history(db, user_id):
        queue(db, user_id, origin="system")
    return state


def queue(db: Session, user_id: uuid.UUID, *, origin: str = "system", actor_id: uuid.UUID | None = None
          ) -> TimeMachineJob | None:  # fmt: skip
    """Queue the person's ``aggregate`` job (or return the active one). None while Time Machine is off for the
    server or the person (the hourly tick queues it once it's on again)."""
    from sonara.services.timemachine import config

    if not config.enabled(db) or not preferences.enabled_for(db, user_id):
        return None
    return jobs.create(db, "aggregate", user_id=user_id, job_key=f"aggregate:{user_id}", origin=origin,
                       actor_id=actor_id)  # fmt: skip


def request_full_rebuild(db: Session, user_id: uuid.UUID, *, actor_id: uuid.UUID | None = None
                         ) -> TimeMachineJob | None:  # fmt: skip
    """Rebuild every month (``POST /timemachine/rebuild``): reads go raw at once, then the job starts over."""
    ensure_state(db, user_id, build=False)
    db.execute(
        update(TimeMachineState).where(TimeMachineState.user_id == user_id).values(complete_through=None)
    )
    return queue(db, user_id, origin="user", actor_id=actor_id)


# --- invalidation ---------------------------------------------------------------------------------------------------

Span = tuple[datetime | date, datetime | date]


def _local_dates(value: datetime | date, tz: ZoneInfo, shift: timedelta) -> date:
    if isinstance(value, datetime):
        return (value + shift).astimezone(tz).date()
    return value + shift


def _queue_once(db: Session, user_id: uuid.UUID) -> None:
    """Queue the job once per transaction (a running job picks up months marked while it runs)."""
    seen: dict[uuid.UUID, int] = db.info.setdefault(_QUEUED, {})
    txn = id(db.get_transaction())
    if seen.get(user_id) == txn:
        return
    seen[user_id] = txn
    queue(db, user_id, origin="system")


def invalidate(
    db: Session,
    user_id: uuid.UUID,
    *,
    spans: Iterable[Span] | None = None,
    everything: bool = False,
    queue_job: bool = True,
) -> None:
    """History of ``user_id`` changed: mark the months the ``spans`` touch dirty (instants or local dates, widened by
    a day), or with ``everything`` drop the watermark so every month is rebuilt, and queue the ``aggregate`` job
    after commit (``queue_job=False``: only mark, e.g. per import batch; the import's end queues it). ``spans=[]``
    (no period changed, e.g. imported totals) only queues the job, which refreshes coverage. Cheap and safe inside
    any transaction (call it in the transaction that changes the events); nothing happens for people who never used
    Time Machine (their first use builds from scratch)."""
    from sonara.services.blend import taste

    taste.history_changed(
        db, user_id
    )  # Phase 42: their taste profiles for Blends, with or without Time Machine
    tz = db.scalar(select(TimeMachineState.tz).where(TimeMachineState.user_id == user_id))
    if tz is None:
        return
    if everything:
        db.execute(update(TimeMachineState).where(TimeMachineState.user_id == user_id)
                   .values(complete_through=None))  # fmt: skip
        if queue_job:
            _queue_once(db, user_id)
        return
    zone = ZoneInfo(tz)
    months: set[date] = set()
    for start, end in spans or ():
        first = _local_dates(start, zone, -timedelta(days=1))
        last = _local_dates(end, zone, timedelta(days=1))
        if last < first:
            first, last = last, first
        months.update(months_between(first, last))
    # Every touched month is marked, also those at or after the watermark: a month being built while this
    # transaction runs is rebuilt once more (the job drops markers of months it hasn't reached yet).
    ordered = sorted(months)
    for i in range(0, len(ordered), 1000):
        chunk = [{"user_id": user_id, "month": m} for m in ordered[i : i + 1000]]
        db.execute(insert(TimeMachineDirty).values(chunk).on_conflict_do_nothing())
    if queue_job:
        _queue_once(db, user_id)


def invalidate_at(
    db: Session, user_id: uuid.UUID, instants: Iterable[datetime | date], *, queue_job: bool = True
) -> None:
    """:func:`invalidate` for single moments (events' ``started_at``)."""
    points = list(instants)
    if points:
        invalidate(db, user_id, spans=[(p, p) for p in points], queue_job=queue_job)


def forget(db: Session, user_id: uuid.UUID, *, since: datetime | None = None) -> None:
    """Listening history was deleted (``privacy``, Vault re-applying a deletion): with ``since`` None every rollup of
    the person goes at once and everything is rebuilt; else the months from ``since`` on are marked dirty (reads skip
    their rollups from now on) and rebuilt. Call it in the deleting transaction."""
    if since is None:
        db.execute(delete(TimeMachineDay).where(TimeMachineDay.user_id == user_id))
        db.execute(delete(TimeMachineMonth).where(TimeMachineMonth.user_id == user_id))
        db.execute(delete(TimeMachineDirty).where(TimeMachineDirty.user_id == user_id))
        invalidate(db, user_id, everything=True)
        return
    invalidate(db, user_id, spans=[(since, utcnow() + timedelta(days=1))])


def invalidate_tracks(
    db: Session, track_ids: Iterable[uuid.UUID], *, user_id: uuid.UUID | None = None
) -> int:
    """The events of these tracks are about to change (a merge re-points them, a purge detaches them): mark the
    months holding them dirty for every person who played them (or only ``user_id``). Call it **before** the change.
    Returns how many people were marked."""
    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return 0
    if user_id is None:
        from sonara.services.blend import taste

        taste.tracks_changed(
            db, ids
        )  # Phase 42: the taste profiles of everyone who played, liked or rated them
    stmt = text(
        """SELECT le.user_id, (le.started_at AT TIME ZONE 'UTC')::date AS day
FROM listening_events le JOIN timemachine_state s ON s.user_id = le.user_id
WHERE le.track_id = ANY(:ids)"""
        + (" AND le.user_id = :user_id" if user_id is not None else "")
        + """
GROUP BY 1, 2"""
    )
    days: dict[uuid.UUID, list[date]] = {}
    for uid, day in db.execute(stmt, {"ids": ids, "user_id": user_id}):
        days.setdefault(uid, []).append(day)
    for uid, points in days.items():
        invalidate(db, uid, spans=[(p, p) for p in points])
    return len(days)


def needing_work(db: Session, *, now: datetime | None = None) -> list[uuid.UUID]:
    """People whose rollups need a job: dirty months, a watermark behind, another time zone or algorithm, or never
    built, among people with some listening history and no active ``aggregate`` job."""
    now = now or utcnow()
    rows = db.execute(
        text("""SELECT s.user_id, s.tz, s.algorithm_version, s.complete_through,
  EXISTS (SELECT 1 FROM timemachine_dirty d WHERE d.user_id = s.user_id) AS dirty
FROM timemachine_state s
WHERE NOT EXISTS (SELECT 1 FROM timemachine_jobs j WHERE j.job_key = 'aggregate:' || s.user_id::text
                  AND j.status IN ('queued', 'running', 'waiting'))
  AND EXISTS (SELECT 1 FROM listening_events le WHERE le.user_id = s.user_id)""")
    ).all()
    out: list[uuid.UUID] = []
    for user_id, tz, algorithm, ct, dirty in rows:
        current = preferences.zone_name(db, user_id)
        stale = ct is None or ct < watermark(now.astimezone(ZoneInfo(current)).date())
        if dirty or stale or tz != current or algorithm != ALGORITHM_VERSION:
            out.append(user_id)
    return sorted(out, key=str)


# --- building -------------------------------------------------------------------------------------------------------

_COUNTS = """count(*), count(*) FILTER (WHERE le.counted), coalesce(sum(le.played_ms), 0),
  count(*) FILTER (WHERE le.duration_source = 'unknown')"""

_DAYS_SQL = f"""INSERT INTO timemachine_days (user_id, day, source_key, events, plays, listened_ms, unknown_duration,
  completed, skipped, day_precision, minute_precision, unmatched, first_at, last_at)
SELECT :user_id, {LOCAL_DAY_SQL}, {keys.SOURCE_KEY_SQL}, {_COUNTS},
  count(*) FILTER (WHERE le.completed), count(*) FILTER (WHERE le.skipped),
  count(*) FILTER (WHERE le.time_precision = 'day'), count(*) FILTER (WHERE le.time_precision = 'minute'),
  count(*) FILTER (WHERE le.track_id IS NULL), min(le.started_at), max(le.started_at)
FROM listening_events le
WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi
  AND {LOCAL_DAY_SQL} BETWEEN :first AND :last
GROUP BY 2, 3"""  # noqa: S608 - fixed SQL

_MONTHS_SQL = f"""INSERT INTO timemachine_months (user_id, month, source_key, recording_key, track_id,
  external_recording_id, title, artist, album, events, plays, listened_ms, unknown_duration, skipped, first_at,
  last_at)
SELECT :user_id, :first, g.source_key, g.recording_key, g.track_id, g.ext_id,
  left(coalesce(t.title, g.title_s, er.title), 500),
  left(coalesce((SELECT string_agg(ar.name, ', ' ORDER BY ta.role <> 'primary', ta.position)
                 FROM track_artists ta JOIN artists ar ON ar.id = ta.artist_id
                 WHERE ta.track_id = t.id AND ta.role IN ('primary', 'featured')),
                g.artist_s, nullif(array_to_string(er.artists, ', '), '')), 500),
  left(coalesce(al.title, g.album_s, er.album), 500),
  g.events, g.plays, g.listened_ms, g.unknown_duration, g.skipped, g.first_at, g.last_at
FROM (
  SELECT {keys.SOURCE_KEY_SQL} AS source_key,
    CASE WHEN le.track_id IS NOT NULL THEN 't:' || le.track_id::text
         ELSE 'x:' || le.external_recording_id::text END AS recording_key,
    le.track_id AS track_id, CASE WHEN le.track_id IS NULL THEN le.external_recording_id END AS ext_id,
    max(le.title_snapshot) AS title_s, max(le.artist_snapshot) AS artist_s, max(le.album_snapshot) AS album_s,
    count(*) AS events, count(*) FILTER (WHERE le.counted) AS plays, coalesce(sum(le.played_ms), 0) AS listened_ms,
    count(*) FILTER (WHERE le.duration_source = 'unknown') AS unknown_duration,
    count(*) FILTER (WHERE le.skipped) AS skipped,
    min(le.started_at) FILTER (WHERE le.counted) AS first_at, max(le.started_at) FILTER (WHERE le.counted) AS last_at
  FROM listening_events le
  WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi
    AND {LOCAL_DAY_SQL} BETWEEN :first AND :last
    AND (le.track_id IS NOT NULL OR le.external_recording_id IS NOT NULL)
  GROUP BY 1, 2, 3, 4
) g
LEFT JOIN tracks t ON t.id = g.track_id
LEFT JOIN albums al ON al.id = t.album_id
LEFT JOIN external_recordings er ON er.id = g.ext_id"""  # noqa: S608 - fixed SQL

_SNAPSHOTS_SQL = f"""SELECT {keys.SOURCE_KEY_SQL} AS source_key, le.title_snapshot, le.artist_snapshot,
  max(le.album_snapshot) AS album, count(*) AS events, count(*) FILTER (WHERE le.counted) AS plays,
  coalesce(sum(le.played_ms), 0) AS listened_ms, count(*) FILTER (WHERE le.duration_source = 'unknown') AS unknown,
  count(*) FILTER (WHERE le.skipped) AS skipped,
  min(le.started_at) FILTER (WHERE le.counted) AS first_at, max(le.started_at) FILTER (WHERE le.counted) AS last_at
FROM listening_events le
WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi
  AND {LOCAL_DAY_SQL} BETWEEN :first AND :last
  AND le.track_id IS NULL AND le.external_recording_id IS NULL
GROUP BY 1, 2, 3"""  # noqa: S608 - fixed SQL


def _lock(db: Session, user_id: uuid.UUID) -> None:
    db.execute(
        text("SELECT pg_advisory_xact_lock(:c, :k)"), {"c": jobs.LOCK_CLASS, "k": jobs.lock_key(user_id)}
    )


def _build_month(db: Session, user_id: uuid.UUID, tz: str, month: date) -> None:
    """Replace one month's rollups from raw events (the caller holds the lock and commits)."""
    last = month_end(month)
    db.execute(
        delete(TimeMachineDirty).where(TimeMachineDirty.user_id == user_id, TimeMachineDirty.month == month)
    )
    db.execute(delete(TimeMachineDay).where(TimeMachineDay.user_id == user_id, TimeMachineDay.day >= month,
                                            TimeMachineDay.day <= last))  # fmt: skip
    db.execute(
        delete(TimeMachineMonth).where(TimeMachineMonth.user_id == user_id, TimeMachineMonth.month == month)
    )
    lo, hi = event_bounds(month, last)
    params = {"user_id": user_id, "tz": tz, "lo": lo, "hi": hi, "first": month, "last": last}
    db.execute(text(_DAYS_SQL), params)
    db.execute(text(_MONTHS_SQL), params)
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for r in db.execute(text(_SNAPSHOTS_SQL), params).mappings():
        key = keys.snapshot_key(r["title_snapshot"], r["artist_snapshot"])
        slot = merged.get((r["source_key"], key))
        if slot is None:
            merged[(r["source_key"], key)] = {
                "user_id": user_id, "month": month, "source_key": r["source_key"], "recording_key": key,
                "track_id": None, "external_recording_id": None, "title": (r["title_snapshot"] or None),
                "artist": (r["artist_snapshot"] or None), "album": r["album"], "events": int(r["events"]),
                "plays": int(r["plays"]), "listened_ms": int(r["listened_ms"]), "unknown_duration": int(r["unknown"]),
                "skipped": int(r["skipped"]), "first_at": r["first_at"], "last_at": r["last_at"],
            }  # fmt: skip
            continue
        for name, column in (("events", "events"), ("plays", "plays"), ("listened_ms", "listened_ms"),
                             ("unknown_duration", "unknown"), ("skipped", "skipped")):  # fmt: skip
            slot[name] += int(r[column])
        if r["first_at"] is not None and (slot["first_at"] is None or r["first_at"] < slot["first_at"]):
            slot["first_at"] = r["first_at"]
        if r["last_at"] is not None and (slot["last_at"] is None or r["last_at"] > slot["last_at"]):
            slot["last_at"] = r["last_at"]
    if merged:
        rows = list(merged.values())
        for row in rows:
            for label in ("title", "artist", "album"):
                if row[label] is not None:
                    row[label] = str(row[label])[:500]
        for start in range(0, len(rows), 1000):
            db.execute(insert(TimeMachineMonth).values(rows[start : start + 1000]))


def _first_month(db: Session, user_id: uuid.UUID, tz: str) -> date | None:
    row = db.execute(select(ListeningEvent.started_at, ListeningEvent.time_precision)
                     .where(ListeningEvent.user_id == user_id)
                     .order_by(ListeningEvent.started_at).limit(1)).first()  # fmt: skip
    return month_start(local_day(row[0], row[1], tz)) if row is not None else None


Checkpoint = Callable[..., None]


def _current_tz(db: Session, user_id: uuid.UUID) -> str:
    db.get(UserPreferences, user_id, populate_existing=True)
    return preferences.zone_name(db, user_id)


def _refresh(db: Session, user_id: uuid.UUID) -> TimeMachineState:
    _lock(db, user_id)
    state = db.get(TimeMachineState, user_id, populate_existing=True)
    assert state is not None
    return state


MAX_RESTARTS = 3
ANALYZE_AFTER_MONTHS = 12  # months rebuilt in one build after which the rollup tables are analyzed


def build(db: Session, user: User, *, checkpoint: Checkpoint | None = None, now: datetime | None = None
          ) -> dict[str, Any]:  # fmt: skip
    """Bring the person's rollups up to date (see the module docstring): everything again when the time zone or
    algorithm changed or the watermark was dropped, else the dirty months and the months the watermark passed.
    Commits per month; ``checkpoint(**progress)`` runs after each (a job's ``ctx.checkpoint``: it may stop the job).
    Returns counts."""
    from sonara.services.timemachine import coverage, events

    user_id = user.id
    ensure_state(db, user_id, build=False)
    db.commit()
    built, restarts, full = 0, 0, False
    tz = _current_tz(db, user_id)
    target = watermark((now or utcnow()).astimezone(ZoneInfo(tz)).date())
    while True:
        state = _refresh(db, user_id)
        if state.tz != tz or state.algorithm_version != ALGORITHM_VERSION or state.complete_through is None:
            if restarts >= MAX_RESTARTS:
                db.commit()
                break  # changing faster than we build: the next job goes on
            restarts += 1
            full = True
            tz = _current_tz(db, user_id)
            target = watermark((now or utcnow()).astimezone(ZoneInfo(tz)).date())
            db.execute(delete(TimeMachineDay).where(TimeMachineDay.user_id == user_id))
            db.execute(delete(TimeMachineMonth).where(TimeMachineMonth.user_id == user_id))
            db.execute(delete(TimeMachineDirty).where(TimeMachineDirty.user_id == user_id))
            first = _first_month(db, user_id, tz)
            state.tz, state.algorithm_version = tz, ALGORITHM_VERSION
            state.complete_through = min(first, target) if first is not None else target
            state.status = "building"
            state.data_version += 1
            db.commit()
            continue
        ct = state.complete_through
        db.execute(
            delete(TimeMachineDirty).where(TimeMachineDirty.user_id == user_id, TimeMachineDirty.month >= ct)
        )
        month = db.scalar(select(TimeMachineDirty.month).where(TimeMachineDirty.user_id == user_id)
                          .order_by(TimeMachineDirty.month).limit(1))  # fmt: skip
        if month is None and ct < target:
            month = ct
        if month is None:
            db.commit()
            break
        _build_month(db, user_id, tz, month)
        if month == ct:
            state.complete_through = _next_month(ct)
        state.data_version += 1
        db.commit()
        built += 1
        if checkpoint is not None:
            checkpoint(months=built, month=month.isoformat())
    if built >= ANALYZE_AFTER_MONTHS:
        # A first build or full rebuild writes most of the person's rollups at once: refresh the planner's statistics
        # now rather than whenever autovacuum gets there (reads planned without them were twice as slow at 1M plays).
        db.execute(text("ANALYZE timemachine_days, timemachine_months"))
        db.commit()
    state = _refresh(db, user_id)
    state.status = "ready"
    state.last_built_at = utcnow()
    state.coverage = coverage.compute(db, user_id, state.tz)
    data_version = state.data_version
    db.commit()
    follow_ups = after_rebuild.run(db, user)
    events.coverage_updated(db, user_id, data_version=data_version, status="ready")
    db.commit()
    return {"months": built, "full": full, "data_version": data_version, "follow_ups": follow_ups}


def rebuild_now(db: Session, user: User, *, now: datetime | None = None) -> dict[str, Any]:
    """Build the person's rollups in this session right away (tests, the benchmark and the command line; requests
    queue the job instead). Commits."""
    return build(db, user, now=now)


def _rebuild(ctx: jobs.JobContext) -> dict[str, Any]:
    return build(ctx.db, ctx.user, checkpoint=lambda **p: ctx.checkpoint(**p))


jobs.register("aggregate", _rebuild)
