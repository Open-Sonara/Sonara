"""Durable Time Machine jobs (``timemachine_jobs``, decisions §5.4): rollup builds, listening-era analyses, large
soundtracks, forgotten favorites, milestones, missing recordings, historical Rewinds, the daily run and data deletion.
Celery (task ``timemachine.job`` on queue ``timemachine``) carries only the id; the row is the source of truth.

**Writing a handler.** ``register(kind, handler)`` at import time of your module (every module of the
``sonara.services.timemachine`` package is imported before jobs run, so nothing else needs editing). A handler takes
a :class:`JobContext` and returns a dict merged into ``job.result`` (the job then completes)::

    def _forgotten(ctx: JobContext) -> dict[str, Any]:
        sc = history.scope(ctx.db, ctx.user)          # the job's person (None for system jobs)
        for chunk in chunks_after(ctx.progress.get("cursor")):
            ...                                       # one unit of work
            ctx.checkpoint(cursor=chunk.last, done=n) # commit, honour cancel, hand off after 15 min
        return {"candidates": n}

    jobs.register("forgotten", _forgotten)

Handlers run with the imported-history scope ``timemachine`` and, for a person's job, that person's library
restrictions (``restrictions.scoped``). ``ctx.checkpoint`` commits, refreshes the heartbeat, publishes throttled
``timemachine.job.progress`` to the owner, and stops the handler when the job was cancelled, another worker took it
over or the run budget (15 min) is used up (the job is re-enqueued and resumes from ``progress``). ``ctx.wait(reason,
retry_in=…)`` commits the work done so far and parks it; ``ctx.retry(message)`` retries with backoff (1 min, 2, 4…
at most 6 h, :data:`MAX_ATTEMPTS` tries); ``ctx.fail(message)`` fails it; a ``SonaraError`` fails it; other
exceptions retry (their work is rolled back).

**Concurrency.** At most ``timemachine.max_concurrent_jobs`` jobs run at once (session advisory locks ``(41, 1..N)``
held by a dedicated connection); a job that finds no free slot waits (``waiting_for="slot"``) and is woken when another
finishes. When Time Machine is off for the server, or for the job's person, a job ends ``cancelled`` without running
(except ``delete_data``: deleting a person's data always runs).
The scheduler's tick calls :func:`reconcile`; the hourly ``timemachine.tick`` calls :func:`tick`.

**Tests.** ``tests/timemachine_helpers.run_jobs_inline(dispatched)`` runs queued ``timemachine.job`` messages
in-process.
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import pkgutil
import threading
import time
import uuid
import zlib
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from typing import Any, NoReturn
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import TimeMachineJob, User
from sonara.services.timemachine import registry
from sonara.worker import dispatch

logger = logging.getLogger("sonara.timemachine.jobs")

TASK = "timemachine.job"
QUEUE = "timemachine"
STALE_AFTER = timedelta(minutes=10)
HEARTBEAT_EVERY_S = 30.0
RUN_BUDGET_S = 900.0  # a run hands a long job on to a new task after this long (tests may lower it)
MAX_ATTEMPTS = 5
RETRY_BASE = timedelta(minutes=1)
RETRY_MAX = timedelta(hours=6)
SLOT_RETRY = timedelta(minutes=1)
LOCK_CLASS = 41
FINAL = ("completed", "failed", "cancelled")
STOPPED_TOO_OFTEN = "The worker stopped too many times."
DISABLED = "Time Machine is turned off."
# What runs even while Time Machine is off: deleting a person's data, and counting listening history for everyone
# (Statistics, Rewind and Insights read the same rollups).
RUN_WHILE_OFF = ("delete_data", "aggregate")
FLOW_ORIGIN = "_flow_origin"  # params key: the Sonara Flow step a job was started from (recursion limits)

Handler = Callable[["JobContext"], dict[str, Any] | None]

_handlers: dict[str, Handler] = {}
_loaded = False
_load_lock = threading.Lock()

# The partial unique index on job_key as a literal predicate (bound parameters break ON CONFLICT matching once
# psycopg prepares the statement; TD30).
_ACTIVE_KEY = text(
    "job_key IS NOT NULL AND status IN (" + ", ".join(f"'{s}'" for s in registry.ACTIVE_JOB_STATUSES) + ")"
)

__all__ = [
    "LOCK_CLASS",
    "MAX_ATTEMPTS",
    "QUEUE",
    "RUN_BUDGET_S",
    "STALE_AFTER",
    "TASK",
    "JobContext",
    "active",
    "cancel",
    "create",
    "create_or_get",
    "handler_for",
    "load_modules",
    "lock_key",
    "reconcile",
    "register",
    "run",
    "tick",
    "visible",
    "wake",
]


def lock_key(user_id: uuid.UUID) -> int:
    """The second key of a person's rollup lock ``(41, key)``: ``zlib.crc32("user:" + id)`` as a signed int32."""
    value = zlib.crc32(f"user:{user_id}".encode())
    return value - (1 << 32) if value >= (1 << 31) else value


# --- registration ---------------------------------------------------------------------------------------------------


def register(kind: str, handler: Handler) -> None:
    """Register the handler of a job kind (one per kind; registering the same function again is harmless)."""
    if kind not in registry.JOB_KINDS:
        raise ValueError(f"unknown Time Machine job kind {kind!r}")
    current = _handlers.get(kind)
    if (
        current is not None
        and current is not handler
        and getattr(current, "__qualname__", None) != getattr(handler, "__qualname__", None)
    ):
        raise ValueError(f"a handler for Time Machine {kind} jobs is already registered")
    _handlers[kind] = handler


def load_modules() -> None:
    """Import every module of ``sonara.services.timemachine`` once, so their registrations have run."""
    global _loaded
    if _loaded:
        return
    with _load_lock:
        if _loaded:
            return
        import sonara.services.timemachine as package

        for info in pkgutil.iter_modules(package.__path__):
            if not info.name.startswith("_"):
                importlib.import_module(f"{package.__name__}.{info.name}")
        _loaded = True


def handler_for(kind: str) -> Handler | None:
    load_modules()
    return _handlers.get(kind)


# --- creating and controlling ---------------------------------------------------------------------------------------


def _enqueue(db: Session, job_id: uuid.UUID) -> None:
    dispatch.enqueue_after_commit(db, TASK, queue=QUEUE, job_id=str(job_id))


def _changed(db: Session, job: TimeMachineJob) -> None:
    from sonara.services.timemachine import events

    events.job_changed(db, job)


def create_or_get(
    db: Session,
    kind: str,
    *,
    user_id: uuid.UUID | None,
    job_key: str | None = None,
    params: dict[str, Any] | None = None,
    origin: str = "user",
    actor_id: uuid.UUID | None = None,
    priority: int = 0,
    enqueue: bool = True,
) -> tuple[TimeMachineJob, bool]:
    """A new queued job, or the active job holding ``job_key`` (queued, running or waiting): ``(job, created)``.
    Sent to a worker after commit unless ``enqueue`` is false. Use keys like ``"<kind>:<user id>[:<more>]"``."""
    if kind not in registry.JOB_KINDS:
        raise ValueError(f"unknown Time Machine job kind {kind!r}")
    if origin not in registry.JOB_ORIGINS:
        raise ValueError(f"unknown Time Machine job origin {origin!r}")
    params = _with_flow_origin(params)
    values = {"id": uuid.uuid4(), "kind": kind, "status": "queued", "job_key": job_key, "origin": origin,
              "user_id": user_id, "created_by_id": actor_id, "params": params or {},
              "priority": max(-100, min(100, priority))}  # fmt: skip
    stmt = insert(TimeMachineJob).values(**values)
    if job_key is not None:
        stmt = stmt.on_conflict_do_nothing(index_elements=[TimeMachineJob.job_key], index_where=_ACTIVE_KEY)
    inserted = db.execute(stmt.returning(TimeMachineJob.id)).scalar()
    if inserted is None:
        assert job_key is not None
        existing = active(db, job_key)
        if existing is None:  # it finished in between: try once more
            return create_or_get(db, kind, user_id=user_id, job_key=job_key, params=params, origin=origin,
                                 actor_id=actor_id, priority=priority, enqueue=enqueue)  # fmt: skip
        return existing, False
    job = db.get(TimeMachineJob, inserted)
    assert job is not None
    if enqueue:
        _enqueue(db, job.id)
    _changed(db, job)
    return job, True


def _with_flow_origin(params: dict[str, Any] | None) -> dict[str, Any] | None:
    """A job started from a Sonara Flow step keeps the step's origin (``params["_flow_origin"]``): its events carry
    it, so Flow's recursion limits hold across the job (a workflow on ``historical_mix_generated`` that generates a
    soundtrack stops at the chain limit)."""
    from sonara.services.collections.jobs import flow_origin

    raw = flow_origin()
    if raw is None:
        return params
    return {**(params or {}), FLOW_ORIGIN: raw}


def create(db: Session, kind: str, **kwargs: Any) -> TimeMachineJob:
    """Like :func:`create_or_get`, returning only the job (the active one when ``job_key`` is taken)."""
    return create_or_get(db, kind, **kwargs)[0]


def active(db: Session, job_key: str) -> TimeMachineJob | None:
    """The active job holding ``job_key``."""
    return db.scalar(select(TimeMachineJob).where(TimeMachineJob.job_key == job_key,
                                                  TimeMachineJob.status.in_(registry.ACTIVE_JOB_STATUSES)))  # fmt: skip


def visible(db: Session, user: User, job_id: uuid.UUID) -> TimeMachineJob:
    """A job of ``user`` (NotFound for other people's and system jobs: no probing)."""
    from sonara.core.errors import NotFound

    job = db.get(TimeMachineJob, job_id)
    if job is None or job.user_id != user.id:
        raise NotFound("Job not found.")
    return job


def cancel(db: Session, job: TimeMachineJob) -> TimeMachineJob:
    """Cancel a job: at once when it isn't running, else at its next checkpoint. Ownership is the caller's check."""
    if job.status in FINAL:
        return job
    if job.status == "running":
        job.cancel_requested = True
    else:
        job.status, job.finished_at, job.waiting_for, job.next_attempt_at = "cancelled", utcnow(), None, None
    db.flush()
    _changed(db, job)
    return job


def wake(db: Session, job: TimeMachineJob) -> bool:
    """Queue a waiting job now. False when it wasn't waiting."""
    if job.status != "waiting":
        return False
    job.status, job.waiting_for, job.next_attempt_at, job.worker_id = "queued", None, None, None
    db.flush()
    _enqueue(db, job.id)
    _changed(db, job)
    return True


# --- running --------------------------------------------------------------------------------------------------------


class _Stop(Exception):
    pass


class _Cancelled(_Stop):
    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or "cancelled")
        self.message = message


class _HandOff(_Stop):
    pass


class _Wait(_Stop):
    def __init__(self, waiting_for: str, retry_at: datetime | None) -> None:
        super().__init__(waiting_for)
        self.waiting_for, self.retry_at = waiting_for, retry_at


class _Retry(_Stop):
    def __init__(self, message: str, delay: timedelta | None) -> None:
        super().__init__(message)
        self.message, self.delay = message, delay


class _Fail(_Stop):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class JobContext:
    """What a handler gets: the session, the job row, its person and the controls."""

    def __init__(self, db: Session, job: TimeMachineJob, *, worker_id: str) -> None:
        self.db = db
        self.job = job
        self.worker_id = worker_id
        self._started = time.monotonic()
        self._user: User | None = None

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.job.params or {})

    @property
    def progress(self) -> dict[str, Any]:
        return dict(self.job.progress or {})

    @property
    def user(self) -> User:
        """The job's person (system jobs have none: ValueError)."""
        if self._user is None:
            if self.job.user_id is None:
                raise ValueError("a system job has no person")
            self._user = self.db.get(User, self.job.user_id)
            if self._user is None:
                raise _Cancelled("The person was deleted.")
        return self._user

    def step(self, step: str) -> None:
        """Enter a named step (committed, published)."""
        self.checkpoint(step=step, publish=True)

    def checkpoint(self, *, step: str | None = None, publish: bool = False, **progress: Any) -> None:
        """Merge ``progress`` (counts, the resume ``cursor``…), set ``step``, commit, refresh the heartbeat, publish
        throttled progress, then stop the handler when the job was cancelled, taken over or out of run budget. Call
        it between consistent units of work."""
        from sonara.services.timemachine import events

        job = self.job
        if progress:
            job.progress = {**(job.progress or {}), **{k: (str(v) if isinstance(v, uuid.UUID | date) else v)
                                                       for k, v in progress.items()}}  # fmt: skip
        if step is not None:
            job.step = step[:32]
        job.heartbeat_at = utcnow()
        self.db.flush()
        if publish:
            events.job_changed(self.db, job)  # sent when the commit below succeeds
        else:
            events.job_progress(self.db, job)
        self.db.commit()
        flags = self.db.execute(select(TimeMachineJob.cancel_requested, TimeMachineJob.worker_id)
                                .where(TimeMachineJob.id == job.id)).one()  # fmt: skip
        if flags.cancel_requested or flags.worker_id != self.worker_id:
            raise _Cancelled()
        if time.monotonic() - self._started > RUN_BUDGET_S:
            raise _HandOff()

    def should_stop(self) -> bool:
        """Whether the job was asked to stop, without raising."""
        return bool(
            self.db.scalar(select(TimeMachineJob.cancel_requested).where(TimeMachineJob.id == self.job.id))
        )

    def wait(self, waiting_for: str, *, retry_in: timedelta | None = None,
             retry_at: datetime | None = None) -> NoReturn:  # fmt: skip
        """Park the job until ``retry_at``/``retry_in`` (None: until :func:`wake`). The work done so far is committed
        first (as :meth:`checkpoint` does), so what the handler stored or queued before waiting (the first count of a
        history that ``history.scope`` queued, say) stays."""
        when = retry_at or (utcnow() + retry_in if retry_in is not None else None)
        self.db.flush()
        self.db.commit()
        raise _Wait(waiting_for[:32], when)

    def retry(self, message: str, *, delay: timedelta | None = None) -> NoReturn:
        """Try again later with backoff (fails once :data:`MAX_ATTEMPTS` tries ran)."""
        raise _Retry(message, delay)

    def fail(self, message: str) -> NoReturn:
        """Fail the job now (no retry)."""
        raise _Fail(message)


class _Heartbeat:
    """Keeps the heartbeat fresh while one long unit of work runs (a thread with its own sessions)."""

    def __init__(self, job_id: uuid.UUID, worker: str) -> None:
        self.job_id, self.worker = job_id, worker
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="timemachine-job-heartbeat", daemon=True)

    def _run(self) -> None:
        from sonara.db.session import session_scope

        while not self._stop.wait(HEARTBEAT_EVERY_S):
            try:
                with session_scope() as db:
                    db.execute(update(TimeMachineJob)
                               .where(TimeMachineJob.id == self.job_id, TimeMachineJob.worker_id == self.worker)
                               .values(heartbeat_at=utcnow()))  # fmt: skip
            except Exception:
                logger.debug("time machine job heartbeat failed", exc_info=True)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()


class _Slot:
    """A job slot: a session-level advisory lock ``(41, n)`` for n in 1..max_concurrent_jobs, held by a dedicated
    connection while the job runs."""

    def __init__(self, limit: int) -> None:
        self.limit = max(1, limit)
        self.conn: Any = None
        self.key: int | None = None

    def acquire(self) -> bool:
        from sonara.db.session import get_engine

        self.conn = get_engine().connect()
        for key in range(1, self.limit + 1):
            if self.conn.execute(
                text("SELECT pg_try_advisory_lock(:c, :k)"), {"c": LOCK_CLASS, "k": key}
            ).scalar():
                self.conn.commit()
                self.key = key
                return True
        self.conn.rollback()
        self.conn.close()
        self.conn = None
        return False

    def release(self) -> None:
        if self.conn is None:
            return
        try:
            if self.key is not None:
                self.conn.execute(text("SELECT pg_advisory_unlock(:c, :k)"), {"c": LOCK_CLASS, "k": self.key})
                self.conn.commit()
        except Exception:
            logger.debug("time machine job slot release failed", exc_info=True)
        finally:
            self.conn.close()
            self.conn = None


def _worker_name(worker_id: str | None) -> str:
    import os
    import socket

    return (worker_id or f"{socket.gethostname()}:{os.getpid()}")[:100] + f":{uuid.uuid4().hex[:8]}"


def _backoff(attempts: int, delay: timedelta | None) -> timedelta:
    if delay is not None:
        return delay
    return min(RETRY_MAX, RETRY_BASE * (1 << min(max(0, attempts - 1), 20)))


def _turned_off(db: Session, job: TimeMachineJob) -> bool:
    from sonara.services.timemachine import config, preferences

    if job.kind in RUN_WHILE_OFF:
        return False
    if not config.enabled(db):
        return True
    return job.user_id is not None and not preferences.enabled_for(db, job.user_id)


def run(job_id: uuid.UUID, *, worker_id: str | None = None) -> str:
    """Celery entry point: take a job slot, claim the job, run its handler, record the outcome. Returns the status
    it ended in (``skipped`` when it wasn't queued)."""
    from sonara.db.session import session_scope
    from sonara.services.timemachine import config

    load_modules()
    worker = _worker_name(worker_id)
    with session_scope() as db:
        limit = config.settings(db).max_concurrent_jobs
    slot = _Slot(limit)
    if not slot.acquire():
        with session_scope() as db:
            parked = db.execute(update(TimeMachineJob)
                                .where(TimeMachineJob.id == job_id, TimeMachineJob.status == "queued")
                                .values(status="waiting", waiting_for="slot", next_attempt_at=utcnow() + SLOT_RETRY)
                                .returning(TimeMachineJob.id)).scalar()  # fmt: skip
            if parked is not None:
                row = db.get(TimeMachineJob, job_id)
                if row is not None:
                    _changed(db, row)
        return "waiting" if parked is not None else "skipped"
    try:
        return _run_claimed(job_id, worker)
    finally:
        slot.release()
        _wake_slot_waiter()


@contextlib.contextmanager
def _as_person(db: Session, job: TimeMachineJob) -> Iterator[None]:
    """The imported-history scope ``timemachine`` and, for a person's job, their library restrictions."""
    from sonara.services import imported_history, restrictions

    with imported_history.using("timemachine"):
        user = db.get(User, job.user_id) if job.user_id is not None else None
        if user is None:
            yield
            return
        with restrictions.scoped(db, user):
            yield


@contextlib.contextmanager
def _inside_flow_origin(job: TimeMachineJob) -> Iterator[None]:
    from sonara.services.collections.jobs import inside_origin

    with inside_origin((job.params or {}).get(FLOW_ORIGIN)):
        yield


def _run_claimed(job_id: uuid.UUID, worker: str) -> str:
    from sonara.db.session import session_scope

    with session_scope() as db:
        claimed = db.execute(
            update(TimeMachineJob)
            .where(TimeMachineJob.id == job_id, TimeMachineJob.status == "queued")
            .values(status="running", worker_id=worker, heartbeat_at=utcnow(), waiting_for=None,
                    next_attempt_at=None, started_at=func.coalesce(TimeMachineJob.started_at, utcnow()),
                    attempts=TimeMachineJob.attempts + 1)
            .returning(TimeMachineJob.id)
        ).scalar()  # fmt: skip
        if claimed is None:
            return "skipped"
        row = db.get(TimeMachineJob, job_id)
        assert row is not None
        _changed(db, row)
    with session_scope() as db, _Heartbeat(job_id, worker):
        job = db.get(TimeMachineJob, job_id)
        assert job is not None
        if _turned_off(db, job):
            return _end(db, job_id, "cancelled", error=DISABLED)
        ctx = JobContext(db, job, worker_id=worker)
        fn = handler_for(job.kind)
        try:
            if fn is None:
                raise _Fail(
                    f"Time Machine {job.kind.replace('_', ' ')} jobs aren't available in this version."
                )
            with _as_person(db, job), _inside_flow_origin(job):
                result = fn(ctx)
        except _Stop as stop:
            db.rollback()
            return _stopped(db, job_id, stop)
        except SonaraError as exc:
            db.rollback()
            return _end(db, job_id, "failed", error=exc.message)
        except Exception as exc:
            db.rollback()
            logger.exception("time machine job failed", extra={"job_id": str(job_id), "kind": job.kind})
            return _stopped(db, job_id, _Retry(f"{type(exc).__name__}: {exc}", None))
        job.result = {**(job.result or {}), **(result or {})}
        return _end(db, job_id, "completed")


def _stopped(db: Session, job_id: uuid.UUID, stop: _Stop) -> str:
    job = db.get(TimeMachineJob, job_id, populate_existing=True)
    assert job is not None
    if isinstance(stop, _Cancelled):
        return _end(db, job_id, "cancelled", error=stop.message)
    if isinstance(stop, _Fail):
        return _end(db, job_id, "failed", error=stop.message)
    if isinstance(stop, _Retry):
        if job.attempts >= MAX_ATTEMPTS:
            return _end(db, job_id, "failed", error=stop.message)
        job.status, job.waiting_for = "waiting", "retry"
        job.next_attempt_at, job.error = utcnow() + _backoff(job.attempts, stop.delay), stop.message[:2000]
    elif isinstance(stop, _Wait):
        job.status, job.waiting_for, job.next_attempt_at = "waiting", stop.waiting_for, stop.retry_at
    elif isinstance(stop, _HandOff):
        job.status = "queued"
        _enqueue(db, job_id)
    job.worker_id = None
    if job.cancel_requested:  # asked to cancel meanwhile
        return _end(db, job_id, "cancelled")
    db.flush()
    db.commit()
    _changed(db, job)
    return job.status


def _end(db: Session, job_id: uuid.UUID, status: str, *, error: str | None = None) -> str:
    job = db.get(TimeMachineJob, job_id)
    assert job is not None
    job.status, job.finished_at, job.worker_id = status, utcnow(), None
    job.waiting_for, job.next_attempt_at = None, None
    if error is not None:
        job.error = error[:2000]
    db.flush()
    _changed(db, job)
    db.commit()
    return status


def _wake_slot_waiter() -> None:
    """A slot came free: queue the most important job waiting for one."""
    from sonara.db.session import session_scope

    try:
        with session_scope() as db:
            job = db.scalar(select(TimeMachineJob)
                            .where(TimeMachineJob.status == "waiting", TimeMachineJob.waiting_for == "slot")
                            .order_by(TimeMachineJob.priority.desc(), TimeMachineJob.created_at)
                            .limit(1).with_for_update(skip_locked=True))  # fmt: skip
            if job is not None:
                wake(db, job)
    except Exception:
        logger.debug("waking a time machine job waiting for a slot failed", exc_info=True)


def reconcile(db: Session) -> int:
    """Scheduler tick: requeue running jobs whose worker stopped sending heartbeats (failed after
    :data:`MAX_ATTEMPTS`), send lost queued jobs again and queue waiting jobs whose ``next_attempt_at`` passed. One
    indexed lookup when nothing is pending."""
    now = utcnow()
    stale = list(db.scalars(select(TimeMachineJob).where(
        TimeMachineJob.status == "running", TimeMachineJob.heartbeat_at < now - STALE_AFTER,
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in stale:
        if job.cancel_requested:
            job.status, job.finished_at, job.worker_id = "cancelled", now, None
        elif job.attempts >= MAX_ATTEMPTS:
            job.status, job.error, job.finished_at, job.worker_id = "failed", STOPPED_TOO_OFTEN, now, None
        else:
            job.status, job.worker_id, job.heartbeat_at = "queued", None, now
            _enqueue(db, job.id)
    lost = list(db.scalars(select(TimeMachineJob).where(
        TimeMachineJob.status == "queued", TimeMachineJob.created_at < now - STALE_AFTER,
        (TimeMachineJob.heartbeat_at.is_(None)) | (TimeMachineJob.heartbeat_at < now - STALE_AFTER),
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in lost:
        job.heartbeat_at = now
        _enqueue(db, job.id)
    due = list(db.scalars(select(TimeMachineJob).where(
        TimeMachineJob.status == "waiting", TimeMachineJob.next_attempt_at.is_not(None),
        TimeMachineJob.next_attempt_at <= now,
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in due:
        job.status, job.waiting_for, job.next_attempt_at, job.heartbeat_at = "queued", None, None, now
        _enqueue(db, job.id)
    return len(stale) + len(lost) + len(due)


# --- the hourly tick ------------------------------------------------------------------------------------------------


def tick(db: Session, *, now: datetime | None = None) -> dict[str, int]:
    """The hourly ``timemachine.tick`` (one schedule, never one row per person): queue an ``aggregate`` job for
    people whose rollups need work (``aggregates.queue_due``: changed months, a watermark behind, first use, another
    time zone or algorithm; for everyone with listening history, whether Time Machine is on or not), send the Time
    Machine notifications held for the end of quiet hours (``notify.deliver_due``), and queue a ``daily`` job
    for people whose daily run is due (``daily.due``: their local date changed since their last run, at or after
    their ``notify_hour``, outside their quiet hours) when they have automation on and some history, or
    notifications on (memory reminders). Nothing but the rollups happens while Time Machine is off for the server
    or the person. Returns the counts."""
    from sonara.models import TimeMachineState
    from sonara.services.timemachine import aggregates, config, notify, preferences

    load_modules()
    now = now or utcnow()
    queued = {"aggregate": aggregates.queue_due(db, now=now), "daily": 0, "delivered": 0}
    if not config.enabled(db):
        return queued
    queued["delivered"] = notify.deliver_due(db, now=now)
    if handler_for("daily") is None:
        return queued
    from sonara.services.timemachine import daily

    for state in list(db.scalars(select(TimeMachineState))):
        prefs = preferences.get(db, state.user_id)
        history = state.last_built_at is not None and int((state.coverage or {}).get("events") or 0) > 0
        if not daily.wants_run(prefs, has_history=history):
            continue
        local = now.astimezone(ZoneInfo(preferences.zone_name(db, state.user_id)))
        if not daily.due(prefs, local, state.last_daily_on):
            continue
        previous = state.last_daily_on
        _, created = create_or_get(
            db, "daily", user_id=state.user_id, job_key=f"daily:{state.user_id}", origin="system",
            params={"date": local.date().isoformat(), "previous": previous.isoformat() if previous else None},
        )  # fmt: skip
        if created:  # else an earlier run is still active: the next tick tries again
            state.last_daily_on = local.date()
            queued["daily"] += 1
    db.flush()
    return queued
