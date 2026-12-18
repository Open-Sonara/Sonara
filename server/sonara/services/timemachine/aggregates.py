"""Rollups of listening history: building ``timemachine_days``, ``timemachine_months``, ``listening_hours`` and
``listening_sessions``, marking months dirty when history changes, and the follow-ups that run after a rebuild.

They're built for **everyone with listening history**, whether Time Machine is on or not (Phase 43): Statistics, Rewind
and Insights read them too. Only what Time Machine works out from them (its follow-ups) needs its switches on. After an
update that changes how they're counted, everyone's are built again: a few people per hour (:func:`queue_due`), whoever
opens a page that reads them at once (``history.ensure``); meanwhile months that aren't built are read from raw events.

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

**Sessions** depend on the plays of the days around them: rebuilding a month refreshes the stored sessions of the days
its plays reach (``sessions.BEFORE``/``AFTER``). Stored sessions began before ``sessions_through``, which follows
``complete_through`` at ``sessions.BEFORE`` days, so each day is split once, when every play that can belong to it is
in a month that's aggregated. A change of the person's ``session_gap_min`` starts them over, one month per transaction,
and touches nothing else.

**Sealed rows** (``sealing.py``) are sums of plays that are no longer kept one by one. Nothing here builds, rebuilds or
drops them, whatever changes (time zone, algorithm, gap, a month marked dirty): what is built from raw events stands
beside them. Only deleting all of a person's history takes them along.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    ListeningEvent,
    ListeningHour,
    ListeningSession,
    TimeMachineDay,
    TimeMachineDirty,
    TimeMachineJob,
    TimeMachineMonth,
    TimeMachineState,
    User,
    UserPreferences,
)
from sonara.services.timemachine import counting, jobs, keys, preferences, registry
from sonara.services.timemachine.history import (
    ROW_COUNTS,
    event_bounds,
    local_day,
    month_end,
    month_start,
    months_between,
)

logger = logging.getLogger("sonara.timemachine.aggregates")

ALGORITHM_VERSION = registry.ALGORITHM_VERSIONS["aggregate"]
WATERMARK_DAYS = 32
FULL_PER_TICK = 20  # people whose months are all built (again) that one hourly tick queues
_QUEUED = "timemachine_queued"
ROLLUPS = (TimeMachineDay, TimeMachineMonth, ListeningHour, ListeningSession)  # every table built here

__all__ = [
    "ALGORITHM_VERSION",
    "ROLLUPS",
    "after_rebuild",
    "build",
    "ensure_state",
    "forget",
    "invalidate",
    "invalidate_at",
    "invalidate_device",
    "invalidate_tracks",
    "needing_work",
    "queue",
    "queue_due",
    "queue_once",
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
    needs_timemachine: set[str]

    def register(self, name: str, fn: FollowUp, *, order: int = 100, timemachine: bool = False) -> None:
        """Run ``fn(db, user)`` after every completed rebuild of a person's rollups (in ``order``; each in a
        savepoint: one that fails is logged and doesn't stop the others). Keep it cheap or queue a job from it.
        ``timemachine``: only while Time Machine is on for the server and the person (its own computations)."""
        self.entries[name] = (order, fn)
        (self.needs_timemachine.add if timemachine else self.needs_timemachine.discard)(name)

    def run(self, db: Session, user: User, *, timemachine: bool = True) -> dict[str, str]:
        outcome: dict[str, str] = {}
        for name, (_, fn) in sorted(self.entries.items(), key=lambda item: (item[1][0], item[0])):
            if name in self.needs_timemachine and not timemachine:
                continue
            try:
                with db.begin_nested():
                    fn(db, user)
                outcome[name] = "ok"
            except Exception as exc:
                logger.exception("time machine follow-up %s failed", name)
                outcome[name] = f"{type(exc).__name__}"
        return outcome


after_rebuild = _FollowUps({}, set())


# --- state ----------------------------------------------------------------------------------------------------------


def has_history(db: Session, user_id: uuid.UUID) -> bool:
    """Whether the person has plays, kept one by one or not."""
    state = db.get(TimeMachineState, user_id)
    if state is not None and state.sealed_before is not None:
        return True
    return bool(db.scalar(select(exists().where(ListeningEvent.user_id == user_id))))


_FOLLOW_LOCK = 4304  # advisory lock class: who looks after a person's state while reading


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
    if created is not None and build and has_history(db, user_id):
        queue(db, user_id, origin="system")
    return state


def follow(db: Session, user: User) -> None:
    """What reading does for the rollups: create the person's state on their first use and queue what has to be built
    (nothing yet, or an older algorithm's). Only one transaction at a time does it and nobody waits for it: a read that
    comes while another is at it goes on from raw events."""
    state = db.get(TimeMachineState, user.id)
    if state is not None and state.algorithm_version == ALGORITHM_VERSION:
        return
    if not db.scalar(select(func.pg_try_advisory_xact_lock(_FOLLOW_LOCK, func.hashtext(str(user.id))))):
        return
    state = ensure_state(db, user)
    if state.algorithm_version != ALGORITHM_VERSION:
        queue_once(db, user.id)  # after an update of Sonara: whoever looks goes before the hourly tick


def queue(db: Session, user_id: uuid.UUID, *, origin: str = "system", actor_id: uuid.UUID | None = None
          ) -> TimeMachineJob | None:  # fmt: skip
    """Queue the person's ``aggregate`` job (or return the active one). It runs whether Time Machine is on or not."""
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


def queue_once(db: Session, user_id: uuid.UUID) -> None:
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
    any transaction (call it in the transaction that changes the events); nothing happens for people whose rollups
    were never built (the first build counts what is there then)."""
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
            queue_once(db, user_id)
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
        queue_once(db, user_id)


def invalidate_at(
    db: Session, user_id: uuid.UUID, instants: Iterable[datetime | date], *, queue_job: bool = True
) -> None:
    """:func:`invalidate` for single moments (events' ``started_at``)."""
    points = list(instants)
    if points:
        invalidate(db, user_id, spans=[(p, p) for p in points], queue_job=queue_job)


def forget(db: Session, user_id: uuid.UUID, *, since: datetime | None = None) -> None:
    """Listening history was deleted (``privacy``, Vault re-applying a deletion): with ``since`` None every rollup of
    the person goes at once, sealed ones too, and everything is rebuilt; else the months from ``since`` on are marked
    dirty (reads skip their rollups from now on) and rebuilt; their sealed rows are ``sealing.forget``'s. Call it in the
    deleting transaction."""
    if since is None:
        _drop(db, user_id, sealed=True)
        invalidate(db, user_id, everything=True)
        return
    invalidate(db, user_id, spans=[(since, utcnow() + timedelta(days=1))])


def clear_changed(db: Session, user_id: uuid.UUID) -> None:
    """Rollups of the months marked dirty go now, not only when they are built again: what was deleted isn't left in a
    sum until then. Sealed rows stay (they are ``sealing.forget``'s)."""
    for model in ROLLUPS:
        day = model.month if hasattr(model, "month") else model.day
        db.execute(
            delete(model)
            .where(model.user_id == user_id, model.sealed.is_(False), TimeMachineDirty.user_id == user_id,
                   day >= TimeMachineDirty.month, day < TimeMachineDirty.month + text("interval '1 month'"))
            .execution_options(synchronize_session=False)
        )  # fmt: skip


def _drop(db: Session, user_id: uuid.UUID, *, sealed: bool = False) -> None:
    """Every rollup and dirty month of the person goes (their state row stays), sealed ones only when that's said."""
    for model in ROLLUPS:
        query = delete(model).where(model.user_id == user_id)
        db.execute(query if sealed else query.where(model.sealed.is_(False)))
    db.execute(delete(TimeMachineDirty).where(TimeMachineDirty.user_id == user_id))
    if sealed:
        db.execute(
            update(TimeMachineState)
            .where(TimeMachineState.user_id == user_id)
            .values(sealed_before=None, sealed_open=[], data_version=TimeMachineState.data_version + 1)
        )


def invalidate_device(db: Session, device_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """A device is about to be deleted: its plays keep only its name, so the months it played in are counted again.
    Call it **before** the delete (which clears ``listening_events.device_id``)."""
    days = list(
        db.scalars(
            text("""SELECT DISTINCT (le.started_at AT TIME ZONE 'UTC')::date FROM listening_events le
WHERE le.device_id = :device_id AND le.user_id = :user_id"""),
            {"device_id": device_id, "user_id": user_id},
        )
    )
    if days:
        invalidate(db, user_id, spans=[(d, d) for d in days])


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


@dataclass(frozen=True)
class _Due:
    user_id: uuid.UUID
    full: bool  # every month is built (again), not only a few


def _due(db: Session, now: datetime) -> list[_Due]:
    """Who needs an ``aggregate`` job: people with listening history and no active job, with changed months or a
    watermark behind first, then those whose months are all built (again): first use, another time zone or algorithm."""
    from sonara.services.timemachine import config, sessions

    rows = db.execute(
        text("""SELECT u.id, s.user_id IS NOT NULL AS known, s.tz, s.algorithm_version, s.complete_through,
  s.session_gap_min, s.sessions_through, s.data_version, s.followed_version,
  EXISTS (SELECT 1 FROM timemachine_dirty d WHERE d.user_id = u.id) AS dirty
FROM users u LEFT JOIN timemachine_state s ON s.user_id = u.id
WHERE NOT EXISTS (SELECT 1 FROM timemachine_jobs j WHERE j.job_key = 'aggregate:' || u.id::text
                  AND j.status IN ('queued', 'running', 'waiting'))
  AND EXISTS (SELECT 1 FROM listening_events le WHERE le.user_id = u.id)""")
    ).all()
    server_on = config.enabled(db)
    out: list[_Due] = []
    for r in rows:
        prefs = preferences.get(db, r.id)
        tz = preferences.zone_name(db, r.id)
        ct: date | None = r.complete_through
        full = not r.known or r.tz != tz or r.algorithm_version != ALGORITHM_VERSION or ct is None
        behind = ct is not None and ct < watermark(now.astimezone(ZoneInfo(tz)).date())
        sessions_due = r.session_gap_min != prefs.session_gap_min or r.sessions_through is None or (
            ct is not None and r.sessions_through < ct - sessions.BEFORE)  # fmt: skip
        # Time Machine was off when the months were counted last: its own computations haven't heard of it
        unfollowed = server_on and prefs.enabled and r.followed_version != r.data_version
        if full or r.dirty or behind or sessions_due or unfollowed:
            out.append(_Due(r.id, full))
    return sorted(out, key=lambda d: (d.full, str(d.user_id)))


def needing_work(db: Session, *, now: datetime | None = None) -> list[uuid.UUID]:
    """People whose rollups need a job (see :func:`_due`)."""
    return sorted((d.user_id for d in _due(db, now or utcnow())), key=str)


def queue_due(db: Session, *, now: datetime | None = None, full: int = FULL_PER_TICK) -> int:
    """The hourly tick: queue a job for everyone whose rollups need a little work and for at most ``full`` people whose
    months are all to be built, so an update doesn't recount the whole server at once. Returns how many."""
    queued = 0
    for due in _due(db, now or utcnow()):
        if due.full:
            if full <= 0:
                continue
            full -= 1
        ensure_state(db, due.user_id, build=False)
        queue(db, due.user_id, origin="system")
        queued += 1
    return queued


# --- building -------------------------------------------------------------------------------------------------------

_HOUR_NAMES = tuple(n for n in counting.COUNT_NAMES if n != "day_precision")  # hour -1 holds exactly those
_HOUR_KEYS = ("day", "hour", "source_key", *counting.DIMENSIONS)

# One pass over the month's events (``e``) fills the hours, the days and the recordings of the month (``OFFSET 0`` keeps
# the planner from working out each event's day again for the condition on it).
_MONTH_SQL = f"""WITH e AS MATERIALIZED (
  SELECT * FROM (SELECT {counting.EVENT_SQL}
    FROM listening_events le
    WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi OFFSET 0) x
  WHERE x.day BETWEEN :first AND :last
), h AS (
  INSERT INTO listening_hours (user_id, {", ".join(_HOUR_KEYS)}, {", ".join(_HOUR_NAMES)})
  SELECT :user_id, {", ".join("e." + k for k in _HOUR_KEYS)}, {counting.counts_sql(_HOUR_NAMES)}
  FROM e GROUP BY {", ".join("e." + k for k in _HOUR_KEYS)}
), d AS (
  INSERT INTO timemachine_days (user_id, day, source_key, {", ".join(counting.COUNT_NAMES)}, first_at, last_at)
  SELECT :user_id, e.day, e.source_key, {counting.COUNTS_SQL}, min(e.started_at), max(e.started_at)
  FROM e GROUP BY e.day, e.source_key
)
INSERT INTO timemachine_months (user_id, month, source_key, recording_key, track_id, external_recording_id, title,
  artist, album, {", ".join(ROW_COUNTS)}, day_mask, first_at, last_at)
SELECT :user_id, :first, g.source_key, g.recording_key, g.track_id, g.ext_id,
  left(coalesce(t.title, g.title_s, er.title), 500),
  left(coalesce((SELECT string_agg(ar.name, ', ' ORDER BY ta.role <> 'primary', ta.position)
                 FROM track_artists ta JOIN artists ar ON ar.id = ta.artist_id
                 WHERE ta.track_id = t.id AND ta.role IN ('primary', 'featured')),
                g.artist_s, nullif(array_to_string(er.artists, ', '), '')), 500),
  left(coalesce(al.title, g.album_s, er.album), 500),
  {", ".join("g." + n for n in ROW_COUNTS)}, g.day_mask, g.first_at, g.last_at
FROM (
  SELECT e.source_key, CASE WHEN e.track_id IS NOT NULL THEN 't:' || e.track_id::text
                            ELSE 'x:' || e.ext_id::text END AS recording_key,
    e.track_id, e.ext_id, max(e.title_s) AS title_s, max(e.artist_s) AS artist_s, max(e.album_s) AS album_s,
    {counting.counts_sql(ROW_COUNTS)},
    coalesce(bit_or(1 << (extract(day FROM e.day)::int - 1)) FILTER (WHERE e.play), 0) AS day_mask,
    min(e.started_at) FILTER (WHERE e.play) AS first_at, max(e.started_at) FILTER (WHERE e.play) AS last_at
  FROM e WHERE e.track_id IS NOT NULL OR e.ext_id IS NOT NULL
  GROUP BY 1, 2, 3, 4
) g
LEFT JOIN tracks t ON t.id = g.track_id
LEFT JOIN albums al ON al.id = t.album_id
LEFT JOIN external_recordings er ON er.id = g.ext_id"""  # noqa: S608 - fixed SQL

# Plays known only by their names: their keys are made in Python (``keys.snapshot_key``).
_SNAPSHOTS_SQL = f"""SELECT e.source_key, e.title_s, e.artist_s, max(e.album_s) AS album, {counting.counts_sql(ROW_COUNTS)},
  coalesce(bit_or(1 << (extract(day FROM e.day)::int - 1)) FILTER (WHERE e.play), 0) AS day_mask,
  min(e.started_at) FILTER (WHERE e.play) AS first_at, max(e.started_at) FILTER (WHERE e.play) AS last_at
FROM (SELECT {counting.EVENT_SQL}
  FROM listening_events le
  WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi
    AND le.track_id IS NULL AND le.external_recording_id IS NULL) e
WHERE e.day BETWEEN :first AND :last
GROUP BY 1, 2, 3"""  # noqa: S608 - fixed SQL


def lock(db: Session, user_id: uuid.UUID) -> None:
    """The person's lock for the rest of the transaction: one build (or sealing) of their months at a time."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(:c, :k)"), {"c": jobs.LOCK_CLASS, "k": jobs.lock_key(user_id)}
    )


def build_month(db: Session, user_id: uuid.UUID, tz: str, month: date) -> None:
    """Replace one month's rollups from raw events, sessions apart (the caller holds the lock and commits)."""
    last = month_end(month)
    db.execute(
        delete(TimeMachineDirty).where(TimeMachineDirty.user_id == user_id, TimeMachineDirty.month == month)
    )
    for model in (TimeMachineDay, ListeningHour):
        db.execute(
            delete(model).where(
                model.user_id == user_id, model.day.between(month, last), model.sealed.is_(False)
            )
        )
    db.execute(
        delete(TimeMachineMonth).where(TimeMachineMonth.user_id == user_id, TimeMachineMonth.month == month,
                                       TimeMachineMonth.sealed.is_(False))
    )  # fmt: skip
    lo, hi = event_bounds(month, last)
    params = {"user_id": user_id, "tz": tz, "lo": lo, "hi": hi, "first": month, "last": last}
    db.execute(text(_MONTH_SQL), params)
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for r in db.execute(text(_SNAPSHOTS_SQL), params).mappings():
        key = keys.snapshot_key(r["title_s"], r["artist_s"])
        slot = merged.get((r["source_key"], key))
        if slot is None:
            merged[(r["source_key"], key)] = {
                "user_id": user_id, "month": month, "source_key": r["source_key"], "recording_key": key,
                "track_id": None, "external_recording_id": None, "title": (r["title_s"] or None),
                "artist": (r["artist_s"] or None), "album": r["album"], "day_mask": int(r["day_mask"]),
                "first_at": r["first_at"], "last_at": r["last_at"], **{n: int(r[n]) for n in ROW_COUNTS},
            }  # fmt: skip
            continue
        for name in ROW_COUNTS:
            slot[name] += int(r[name])
        slot["day_mask"] |= int(r["day_mask"])
        if r["first_at"] is not None and (slot["first_at"] is None or r["first_at"] < slot["first_at"]):
            slot["first_at"] = r["first_at"]
        if r["last_at"] is not None and (slot["last_at"] is None or r["last_at"] > slot["last_at"]):
            slot["last_at"] = r["last_at"]
    for row in merged.values():
        for label in ("title", "artist", "album"):
            if row[label] is not None:
                row[label] = str(row[label])[:500]
    store_rows(db, "timemachine_months", merged.values())


def store_rows(db: Session, table: str, rows: Iterable[dict[str, Any]]) -> None:
    """Insert rollup rows (all with the same columns; ``table``: one of ours) as one value: a statement with a
    thousand rows of 25 parameters takes longer to plan than to run."""
    found = list(rows)
    if not found:
        return
    columns = ", ".join(found[0])
    db.execute(
        text(f"""INSERT INTO {table} ({columns})
SELECT {columns} FROM jsonb_populate_recordset(NULL::{table}, CAST(:rows AS jsonb))"""),  # noqa: S608 - fixed names
        {"rows": json.dumps(found, default=lambda v: v.isoformat() if isinstance(v, date) else str(v))},
    )


def build_sessions(db: Session, user_id: uuid.UUID, tz: str, gap: int, first: date, last: date) -> None:
    """Replace the stored sessions that began on the local days ``first``…``last``."""
    from sonara.services.timemachine import sessions

    db.execute(delete(ListeningSession).where(ListeningSession.user_id == user_id,
                                              ListeningSession.day.between(first, last),
                                              ListeningSession.sealed.is_(False)))  # fmt: skip
    store_rows(db, "listening_sessions", sessions.store(db, user_id, tz, gap, first, last))


def _first_month(db: Session, user_id: uuid.UUID, tz: str) -> date | None:
    row = db.execute(select(ListeningEvent.started_at, ListeningEvent.time_precision)
                     .where(ListeningEvent.user_id == user_id)
                     .order_by(ListeningEvent.started_at).limit(1)).first()  # fmt: skip
    return month_start(local_day(row[0], row[1], tz)) if row is not None else None


Checkpoint = Callable[..., None]


def _current_tz(db: Session, user_id: uuid.UUID) -> str:
    db.get(UserPreferences, user_id, populate_existing=True)
    return preferences.zone_name(db, user_id)


def _current_gap(db: Session, user_id: uuid.UUID) -> int:
    db.get(UserPreferences, user_id, populate_existing=True)
    return preferences.get(db, user_id).session_gap_min


def _refresh(db: Session, user_id: uuid.UUID) -> TimeMachineState:
    lock(db, user_id)
    state = db.get(TimeMachineState, user_id, populate_existing=True)
    assert state is not None
    return state


MAX_RESTARTS = 3
ANALYZE_AFTER_MONTHS = 12  # months rebuilt in one build after which the rollup tables are analyzed
# ... in the columns reads choose and group by: titles and counters take most of the time and change no plan
ANALYZED = (f"timemachine_days (user_id, day, source_key), timemachine_months (user_id, month, source_key, recording_key, "
            f"track_id, plays, day_mask), listening_hours (user_id, {', '.join(_HOUR_KEYS)}), "
            "listening_sessions (user_id, day)")  # fmt: skip


def build(db: Session, user: User, *, checkpoint: Checkpoint | None = None, now: datetime | None = None
          ) -> dict[str, Any]:  # fmt: skip
    """Bring the person's rollups up to date (see the module docstring): everything again when the time zone or
    algorithm changed or the watermark was dropped, else the dirty months and the months the watermark passed.
    Commits per month; ``checkpoint(**progress)`` runs after each (a job's ``ctx.checkpoint``: it may stop the job).
    Stored sessions follow (see the module docstring). Returns counts."""
    from sonara.services.timemachine import config, coverage, events, sessions

    user_id = user.id
    ensure_state(db, user_id, build=False)
    db.commit()
    built, split, restarts, full = 0, 0, 0, False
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
            _drop(db, user_id)
            first = _first_month(db, user_id, tz)
            state.tz, state.algorithm_version = tz, ALGORITHM_VERSION
            state.complete_through = min(first, target) if first is not None else target
            state.sessions_through = state.complete_through - sessions.BEFORE
            state.session_gap_min = _current_gap(db, user_id)
            state.status = "building"
            state.data_version += 1
            db.commit()
            continue
        ct = state.complete_through
        gap = _current_gap(db, user_id)
        if state.session_gap_min != gap or state.sessions_through is None:
            # sessions split with another gap: they alone start over
            db.execute(
                delete(ListeningSession).where(
                    ListeningSession.user_id == user_id, ListeningSession.sealed.is_(False)
                )
            )
            first = _first_month(db, user_id, tz)
            state.session_gap_min = gap
            state.sessions_through = (min(first, ct) if first is not None else ct) - sessions.BEFORE
            db.commit()
            continue
        db.execute(
            delete(TimeMachineDirty).where(TimeMachineDirty.user_id == user_id, TimeMachineDirty.month >= ct)
        )
        month = db.scalar(select(TimeMachineDirty.month).where(TimeMachineDirty.user_id == user_id)
                          .order_by(TimeMachineDirty.month).limit(1))  # fmt: skip
        if month is None and ct < target:
            month = ct
        if month is None:
            through, until = state.sessions_through, ct - sessions.BEFORE
            if through < until:
                state.sessions_through = min(_next_month(through), until)
                build_sessions(db, user_id, tz, gap, through, state.sessions_through - timedelta(days=1))
                split += 1
            db.commit()
            if through >= until:
                break
            if checkpoint is not None:
                checkpoint(sessions=split, month=through.isoformat())
            continue
        build_month(db, user_id, tz, month)
        if month == ct:
            state.complete_through = _next_month(ct)
            if state.sessions_through >= ct - sessions.BEFORE:
                state.sessions_through = state.complete_through - sessions.BEFORE
        reach = min(month_end(month) + sessions.AFTER, state.sessions_through - timedelta(days=1))
        if month - sessions.BEFORE <= reach:
            build_sessions(db, user_id, tz, gap, month - sessions.BEFORE, reach)
        state.data_version += 1
        db.commit()
        built += 1
        if checkpoint is not None:
            checkpoint(months=built, month=month.isoformat())
    if built >= ANALYZE_AFTER_MONTHS:
        # A first build or full rebuild writes most of the person's rollups at once: refresh the planner's statistics
        # now rather than whenever autovacuum gets there (reads planned without them were twice as slow at 1M plays).
        db.execute(text(f"ANALYZE {ANALYZED}"))
        db.commit()
    state = _refresh(db, user_id)
    state.status = "ready"
    state.last_built_at = utcnow()
    state.coverage = coverage.compute(db, user_id, state.tz)
    data_version = state.data_version
    timemachine = config.enabled(db) and preferences.enabled_for(db, user_id)
    if timemachine:
        state.followed_version = data_version
    db.commit()
    follow_ups = after_rebuild.run(db, user, timemachine=timemachine)
    from sonara.services.insights import signals as insights_signals

    if timemachine:
        events.coverage_updated(db, user_id, data_version=data_version, status="ready")  # tells Insights too
    else:
        insights_signals.send(db, "updated", user_id, data_version=data_version)
    if built and (
        full or built >= ANALYZE_AFTER_MONTHS
    ):  # a first count or a large import, not one new month
        insights_signals.send(db, "aggregated", user_id, months=built)
    db.commit()
    return {
        "months": built,
        "sessions": split,
        "full": full,
        "data_version": data_version,
        "follow_ups": follow_ups,
    }


def rebuild_now(db: Session, user: User, *, now: datetime | None = None) -> dict[str, Any]:
    """Build the person's rollups in this session right away (tests, the benchmark and the command line; requests
    queue the job instead). Commits."""
    return build(db, user, now=now)


def _rebuild(ctx: jobs.JobContext) -> dict[str, Any]:
    return build(ctx.db, ctx.user, checkpoint=lambda **p: ctx.checkpoint(**p))


jobs.register("aggregate", _rebuild)
