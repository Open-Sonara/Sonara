"""What the rediscovery area (BR: Forgotten Favorites, milestones, missing recordings, artist journeys) shares: run
markers, quiet runs, staleness, the day and precision of a counted play, exclusions it creates and the jobs it queues.

**Runs** (``timemachine_runs``): every computation of forgotten favorites, milestones or missing recordings records
when it ran and with which ``data_version`` and scope :func:`signature` (time zone, sources, exclusions and the
thresholds that shape the result). A result is **stale** when either changed, its algorithm changed, or it's older
than its cadence (:data:`DUE_AFTER`: milestones and missing recordings daily, forgotten favorites weekly); readers
then queue a recomputation and answer with what's stored meanwhile.

**Quiet runs** (decisions §11.2): the first computation for a person, and every computation after an import of
listening history (a Migration job that added plays for the person since the previous run), send no per-item
events. Imported history is never treated as live.

**Days of plays.** Rollups keep a recording's first and last counted play as instants; a play known only to the day
is stored at midnight UTC and keeps that date in every time zone. :func:`known_day` gives the local day and precision
of such an instant, reading the events of that day (bounded) when it can't tell from the instant alone.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import TimeMachineExclusion, TimeMachineJob, TimeMachineRun, TimeMachineState, Track, User
from sonara.services import restrictions
from sonara.services.timemachine import config, history, jobs, preferences, registry
from sonara.services.timemachine.history import HistoryScope

__all__ = [
    "DUE_AFTER",
    "INLINE_MAX_EVENTS",
    "KINDS",
    "Run",
    "active_job",
    "add_exclusion",
    "at_day",
    "begin",
    "finish",
    "hidden_tracks",
    "imported_since",
    "job_key",
    "known_day",
    "last_run",
    "queue",
    "queue_due",
    "requeue",
    "signature",
    "small_history",
    "stale",
]

KINDS = ("forgotten", "milestones", "missing")
DUE_AFTER: dict[str, timedelta] = {
    "forgotten": timedelta(days=7),
    "milestones": timedelta(days=1),
    "missing": timedelta(days=1),
}
# A person whose history has at most this many listening events gets forgotten favorites and missing recordings
# computed during the request when nothing is stored yet; larger histories use the job.
INLINE_MAX_EVENTS = 20_000
_MIDNIGHT = time.min


# --- signatures and runs --------------------------------------------------------------------------------------------


def signature(sc: HistoryScope, extra: Any = None) -> str:
    """A short hash of what shapes a result besides the events themselves: the time zone, the sources that count,
    the exclusions and ``extra`` (an area's thresholds)."""
    ex = sc.exclusions
    payload = {
        "tz": sc.tz,
        "imported": sc.sources.imported,
        "excluded_sources": sorted(sc.sources.excluded),
        "keys": sorted(ex.recording_keys),
        "ranges": [[a.isoformat(), b.isoformat()] for a, b in ex.ranges],
        "artists": sorted(str(a) for a in ex.artist_ids),
        "albums": sorted(str(a) for a in ex.album_ids),
        "extra": extra,
    }
    raw = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def last_run(db: Session, user_id: uuid.UUID, kind: str) -> TimeMachineRun | None:
    return db.get(TimeMachineRun, (user_id, kind), populate_existing=True)


@dataclass
class Run:
    """One computation: ``first`` (never computed before), ``imported`` (history was imported since the previous
    run) and ``quiet`` (either: no per-item events)."""

    kind: str
    user_id: uuid.UUID
    started_at: datetime
    previous: TimeMachineRun | None
    first: bool
    imported: bool
    summary: dict[str, Any] = field(default_factory=dict)

    @property
    def quiet(self) -> bool:
        return self.first or self.imported


def begin(db: Session, user: User, kind: str, *, now: datetime | None = None) -> Run:
    """Start a computation of ``kind`` for the person (see the module docstring)."""
    previous = last_run(db, user.id, kind)
    first = previous is None
    imported = previous is not None and imported_since(db, user.id, previous.computed_at)
    return Run(kind, user.id, now or utcnow(), previous, first, imported)


def finish(db: Session, run: Run, sc: HistoryScope, *, extra: Any = None, summary: dict[str, Any] | None = None
           ) -> None:  # fmt: skip
    """Record the computation (flushes; the caller commits)."""
    values = {"computed_at": run.started_at, "data_version": sc.data_version, "signature": signature(sc, extra),
              "algorithm_version": registry.ALGORITHM_VERSIONS.get(run.kind, 1), "summary": summary or {}}  # fmt: skip
    db.execute(insert(TimeMachineRun).values(user_id=run.user_id, kind=run.kind, **values)
               .on_conflict_do_update(index_elements=[TimeMachineRun.user_id, TimeMachineRun.kind], set_=values))  # fmt: skip


def imported_since(db: Session, user_id: uuid.UUID, since: datetime) -> bool:
    """Whether a Migration job added listening events for the person since ``since`` (it finished, or was still
    running, after it). One index probe per recent job."""
    return bool(db.scalar(text("""SELECT EXISTS (
  SELECT 1 FROM migration_jobs j
  WHERE greatest(j.finished_at, j.heartbeat_at, j.started_at, j.created_at) >= :since
    AND EXISTS (SELECT 1 FROM listening_events le WHERE le.migration_job_id = j.id AND le.user_id = :user_id))"""),
                          {"since": since, "user_id": user_id}))  # fmt: skip


def stale(db: Session, user: User, kind: str, sc: HistoryScope, *, extra: Any = None,
          now: datetime | None = None) -> bool:  # fmt: skip
    """Whether the stored result of ``kind`` no longer matches the person's history, scope or cadence."""
    run = last_run(db, user.id, kind)
    if run is None:
        return True
    return (run.data_version != sc.data_version or run.signature != signature(sc, extra)
            or run.algorithm_version != registry.ALGORITHM_VERSIONS.get(kind, 1)
            or run.computed_at < (now or utcnow()) - DUE_AFTER[kind])  # fmt: skip


def small_history(db: Session, user_id: uuid.UUID) -> bool:
    """Whether the person's history is small enough to compute during a request: the stored coverage counts, or
    while the first count is pending a bounded count of their events (at most :data:`INLINE_MAX_EVENTS` + 1 index
    entries)."""
    state = db.get(TimeMachineState, user_id)
    coverage = (state.coverage or {}) if state is not None else {}
    if "events" in coverage:
        return int(coverage.get("events") or 0) <= INLINE_MAX_EVENTS
    found = db.scalar(text("""SELECT count(*) FROM (SELECT 1 FROM listening_events le WHERE le.user_id = :user_id
  LIMIT :cap) AS bounded"""), {"user_id": user_id, "cap": INLINE_MAX_EVENTS + 1})  # fmt: skip
    return int(found or 0) <= INLINE_MAX_EVENTS


# --- jobs -----------------------------------------------------------------------------------------------------------


def job_key(kind: str, user_id: uuid.UUID) -> str:
    return f"{kind}:{user_id}"


def active_job(db: Session, kind: str, user_id: uuid.UUID) -> TimeMachineJob | None:
    return jobs.active(db, job_key(kind, user_id))


def queue(db: Session, user_id: uuid.UUID, kind: str, *, origin: str = "system",
          actor_id: uuid.UUID | None = None) -> TimeMachineJob | None:  # fmt: skip
    """Queue the person's ``kind`` computation (or return the active one); None while Time Machine is off for the
    server or the person."""
    if kind not in KINDS:
        raise ValueError(f"not a rediscovery job kind: {kind!r}")
    if not config.enabled(db) or not preferences.enabled_for(db, user_id):
        return None
    return jobs.create(db, kind, user_id=user_id, job_key=job_key(kind, user_id), origin=origin,
                       actor_id=actor_id)  # fmt: skip


def requeue(db: Session, user: User, kind: str) -> TimeMachineJob | None:
    """After a rollup rebuild (an ``after_rebuild`` follow-up): queue the ``kind`` recomputation when a result is
    stored (it may be stale now). People who never had one get their first from a read or the daily run."""
    if last_run(db, user.id, kind) is None:
        return None
    return queue(db, user.id, kind)


def queue_due(db: Session, user: User, *, now: datetime | None = None) -> list[str]:
    """Queue every rediscovery computation of the person that is stale (see :func:`stale`); returns their kinds.
    The daily run calls this through ``forgotten.detect_rediscovered``."""
    from sonara.services.timemachine import forgotten, milestones, missing

    sc = history.scope(db, user, ensure=False, now=now)
    if sc.status == "empty" and history.first_last(db, sc) is None:
        return []
    extras = {"forgotten": forgotten.thresholds(db, user), "milestones": milestones.thresholds(),
              "missing": missing.thresholds()}  # fmt: skip
    queued = []
    for kind in KINDS:
        if stale(db, user, kind, sc, extra=extras[kind], now=now) and queue(db, user.id, kind) is not None:
            queued.append(kind)
    return queued


# --- days of plays --------------------------------------------------------------------------------------------------


def known_day(db: Session, sc: HistoryScope, at: datetime, *, key: str | None = None,
              cache: dict[date, list[history.EventRow]] | None = None) -> tuple[date, str]:  # fmt: skip
    """The local day and precision (``second``, ``minute`` or ``day``) of the counted play at instant ``at`` (a
    rollup's ``first_at``/``last_at``; ``key`` narrows it to one recording). An instant at midnight UTC may be a
    play known only to the day (it keeps its UTC date); the events of the candidate days are read to tell (bounded,
    cached per day in ``cache``)."""
    utc = at.astimezone(UTC)
    guesses = [history.local_day(at, None, sc.tz)]
    if utc.time() == _MIDNIGHT and utc.date() not in guesses:
        guesses.insert(0, utc.date())
    found = cache if cache is not None else {}
    for day in guesses:
        if day not in found:
            found[day] = [e for e in history.day_events(db, sc, day, day) if e.counted]
        for event in found[day]:
            if event.started_at == at and (key is None or event.key == key):
                return event.local_day, event.time_precision
    return guesses[-1], "second"


def at_day(day: date) -> datetime:
    """The instant that stands for a whole day (midnight UTC, as day-precision plays are stored)."""
    return datetime.combine(day, _MIDNIGHT, tzinfo=UTC)


# --- visibility -----------------------------------------------------------------------------------------------------


def hidden_tracks(db: Session, sc: HistoryScope, track_ids: Iterable[uuid.UUID | None]) -> set[uuid.UUID]:
    """The library tracks among ``track_ids`` that exist and the person's restrictions hide (left out of lists and
    counted). Tracks that no longer exist aren't hidden: they show as references."""
    ids = list({t for t in track_ids if t is not None})
    if not ids or not sc.restrictions.active:
        return set()
    table = Track.__table__
    existing = set(db.scalars(select(table.c.id).where(in_values(table.c.id, ids))))
    visible = set(db.scalars(select(table.c.id).where(in_values(table.c.id, ids),
                                                      restrictions.track_clause(sc.restrictions, table))))  # fmt: skip
    return existing - visible


# --- exclusions -----------------------------------------------------------------------------------------------------


def add_exclusion(
    db: Session, user: User, key: str, reason: str, *, title: str | None = None, artist: str | None = None
) -> TimeMachineExclusion:
    """Keep the recording ``key`` out (an exclusion of kind ``recording`` with ``reason`` ``excluded`` or
    ``missing_ignored``) through BP's exclusions (``exclusions.create``: the label saved, the stored comparisons
    cleared, ``timemachine.coverage.updated`` sent); ``title`` and ``artist`` are what the computed row knows the
    recording by. The existing one when it's there: a recording excluded from Time Machine stays excluded when it is
    also ignored in Missing recordings."""
    from sonara.services.timemachine import exclusions

    if reason not in registry.EXCLUSION_REASONS:
        raise ValueError(f"unknown exclusion reason {reason!r}")
    if reason == "missing_ignored":
        excluded = db.scalar(select(TimeMachineExclusion).where(
            TimeMachineExclusion.user_id == user.id, TimeMachineExclusion.kind == "recording",
            TimeMachineExclusion.ref_key == key, TimeMachineExclusion.reason == "excluded"))  # fmt: skip
        if excluded is not None:
            return excluded
    row, _ = exclusions.create(db, user, {"kind": "recording", "key": key, "reason": reason},
                               known=(title, artist))  # fmt: skip
    return row
