"""Durable Insights jobs (``insights_jobs``, decisions §9): large queries, reports, exports, recounts, achievements,
modules, library snapshots, playlists, clean-up and checks. Celery (task ``insights.job`` on queue ``insights``) carries
only the id; the row is the source of truth. Built like Blend's jobs.

**Writing a handler.** Register it at import time (every module of the package is imported before jobs run)::

    @jobs.handler("export")
    def run(ctx: JobContext) -> dict[str, Any]:
        with ctx.as_person():                        # the person's restrictions and imported-history choice
            answer = query.run(ctx.db, ctx.user, asked, background=True)
        ctx.checkpoint(percent=50)                   # commit, honour a cancel, tell clients
        ...
        return {"export_id": str(row.id)}            # merged into job.result, committed together with the work

**Whose job.** ``user_id`` is the person whose numbers it reads. The handler's session starts without restrictions:
whatever reads for a person does so inside ``ctx.as_person()``, or it would see what they may not. A job about the server has
no ``user_id`` but a ``permission``: only holders see it.

``ctx.checkpoint`` commits, refreshes the heartbeat and tells clients (at most every 2 s); it stops the handler when the
job was cancelled, taken over by another worker, or ran longer than 15 minutes (it continues in a new run from
``ctx.progress``). A handler that can do so calls ``ctx.give_way()`` behind a checkpoint: after a minute it lets the jobs
run that wait for a slot. ``ctx.wait(reason, retry_in=…)`` parks the job, ``ctx.retry(message)`` tries again with backoff
(:data:`MAX_FAILURES` failures at most; claims aren't counted), ``ctx.fail(message, code=…)`` gives up. A ``SonaraError``
fails the job; other exceptions count as a failure and retry.

While Insights is off, for the server or for the person, jobs end ``cancelled``; only handlers registered with
``while_off`` run (deleting what was promised to be deleted). :func:`start_over` is for jobs that have read something that is
gone now (a deleted history): they stop, store nothing and begin again.

At most ``insights.max_concurrent_jobs`` run at once (advisory locks ``(45, 1..N)``). **Tests:**
``tests/insights_helpers.run_jobs_inline(dispatched)`` runs queued messages in-process.
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import pkgutil
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from datetime import date, datetime, timedelta
from typing import Any, NoReturn

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import InsightsJob, User
from sonara.services.insights import config, preferences, registry, scope
from sonara.worker import dispatch

logger = logging.getLogger("sonara.insights.jobs")

TASK = "insights.job"
QUEUE = "insights"
STALE_AFTER = timedelta(minutes=10)
HEARTBEAT_EVERY_S = 30.0
RUN_BUDGET_S = 900.0  # a run hands a long job on to a new task after this long (tests may lower it)
TURN_S = 60.0  # how long a job that gives way runs while others wait
MAX_FAILURES = 3
RETRY_BASE = timedelta(minutes=1)
RETRY_MAX = timedelta(hours=1)
SLOT_RETRY = timedelta(minutes=1)
KEEP_FINISHED = timedelta(days=7)
LOCK_CLASS = 45
FINAL = ("completed", "failed", "cancelled")
STOPPED_TOO_OFTEN = "The worker stopped too many times."
DISABLED = "Insights is turned off."
NO_ACCOUNT = "This account can't be used any more."
FLOW_ORIGIN = "_flow_origin"  # params key: the Sonara Flow step a job was started from (recursion limits)
AGAIN = (
    "_again"  # params key of a running job asked to stop: it is queued again from the beginning (start_over)
)

Handler = Callable[["JobContext"], dict[str, Any] | None]

_handlers: dict[str, Handler] = {}
_while_off: set[str] = set()
_loaded = False
_loading = False  # only the thread that holds the lock sees this as true
_load_lock = threading.RLock()

# The partial unique index on job_key as a literal predicate (bound parameters break ON CONFLICT matching once psycopg
# prepares the statement).
_ACTIVE_KEY = text(
    "job_key IS NOT NULL AND status IN (" + ", ".join(f"'{s}'" for s in registry.ACTIVE_JOB_STATUSES) + ")"
)

__all__ = [
    "LOCK_CLASS",
    "MAX_FAILURES",
    "QUEUE",
    "TASK",
    "JobContext",
    "active",
    "cancel",
    "create",
    "create_or_get",
    "forget",
    "handler",
    "handler_for",
    "listing",
    "load_modules",
    "on_end",
    "prune",
    "reconcile",
    "register",
    "run",
    "start_over",
    "visible",
    "wake",
]


# --- registration ---------------------------------------------------------------------------------------------------


def register(kind: str, fn: Handler, *, while_off: bool = False) -> None:
    """Register the handler of a job kind (one per kind; the same function again is harmless). ``while_off``: it also
    runs while Insights is turned off."""
    if kind not in registry.JOB_KINDS:
        raise ValueError(f"unknown Insights job kind {kind!r}")
    current = _handlers.get(kind)
    if current is not None and (current.__module__, current.__qualname__) != (fn.__module__, fn.__qualname__):
        raise ValueError(f"a handler for Insights {kind} jobs is already registered")
    _handlers[kind] = fn
    (_while_off.add if while_off else _while_off.discard)(kind)


def handler(kind: str, *, while_off: bool = False) -> Callable[[Handler], Handler]:
    """:func:`register` as a decorator."""

    def decorate(fn: Handler) -> Handler:
        register(kind, fn, while_off=while_off)
        return fn

    return decorate


def load_modules() -> None:
    """Import every module of ``services/insights`` once, so what they register (datasets, handlers, tick steps, signal
    handlers, comparison sections) is there. Requests that arrive meanwhile wait: a server that has just started would
    tell them otherwise that half of the data doesn't exist."""
    global _loaded, _loading
    if _loaded:
        return
    with _load_lock:
        if _loaded or _loading:  # loading: a module looks something up while it is imported (same thread)
            return
        import sonara.services.insights as package

        _loading = True
        try:
            for info in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
                if not info.name.rsplit(".", 1)[-1].startswith("_"):
                    importlib.import_module(info.name)
            _loaded = True
        finally:
            _loading = False


def handler_for(kind: str) -> Handler | None:
    load_modules()
    return _handlers.get(kind)


# --- creating and controlling ---------------------------------------------------------------------------------------


def _enqueue(db: Session, job_id: uuid.UUID) -> None:
    dispatch.enqueue_after_commit(db, TASK, queue=QUEUE, job_id=str(job_id))


def _changed(db: Session, job: InsightsJob) -> None:
    from sonara.services.insights import events

    events.job_changed(db, job)


def _with_flow_origin(params: dict[str, Any] | None) -> dict[str, Any]:
    """A job started from a Sonara Flow step keeps the step's origin: its events carry it, so a workflow on
    ``insights.report_ready`` that runs a report stops at Flow's chain limit."""
    from sonara.services.collections.jobs import flow_origin

    out = dict(params or {})
    raw = flow_origin()
    if raw is not None and FLOW_ORIGIN not in out:
        out[FLOW_ORIGIN] = raw
    return out


def create_or_get(
    db: Session,
    kind: str,
    *,
    user_id: uuid.UUID | None = None,
    permission: str | None = None,
    job_key: str | None = None,
    params: dict[str, Any] | None = None,
    origin: str = "system",
    actor_id: uuid.UUID | None = None,
    priority: int = 0,
    enqueue: bool = True,
) -> tuple[InsightsJob, bool]:
    """A new queued job, or the active one holding ``job_key``: ``(job, created)``. Sent to a worker after commit unless
    ``enqueue`` is false. Keys look like ``"<kind>:<whose>[:<more>]"``: whatever makes two jobs the same must be in
    it, above all the person. ``params`` are never shown to anyone, but they're stored."""
    if kind not in registry.JOB_KINDS:
        raise ValueError(f"unknown Insights job kind {kind!r}")
    if origin not in registry.JOB_ORIGINS:
        raise ValueError(f"unknown Insights job origin {origin!r}")
    values = {"kind": kind, "status": "queued", "job_key": job_key, "origin": origin, "user_id": user_id,
              "permission": permission, "requested_by_id": actor_id, "params": _with_flow_origin(params),
              "priority": max(-100, min(100, priority))}  # fmt: skip
    for _ in range(3):
        stmt = insert(InsightsJob).values(id=uuid.uuid4(), **values)
        if job_key is not None:
            stmt = stmt.on_conflict_do_nothing(index_elements=[InsightsJob.job_key], index_where=_ACTIVE_KEY)
        inserted = db.execute(stmt.returning(InsightsJob.id)).scalar()
        if inserted is not None:
            job = db.get(InsightsJob, inserted)
            assert job is not None
            if enqueue:
                _enqueue(db, job.id)
            _changed(db, job)
            return job, True
        assert job_key is not None
        existing = active(db, job_key)
        if existing is not None:
            return existing, False
        # it finished in between: try again
    raise RuntimeError("could not create an Insights job")


def create(db: Session, kind: str, **kwargs: Any) -> InsightsJob:
    """Like :func:`create_or_get`, returning only the job."""
    return create_or_get(db, kind, **kwargs)[0]


def active(db: Session, job_key: str) -> InsightsJob | None:
    """The active job holding ``job_key``."""
    return db.scalar(
        select(InsightsJob)
        .where(InsightsJob.job_key == job_key, InsightsJob.status.in_(registry.ACTIVE_JOB_STATUSES))
        .execution_options(populate_existing=True)
    )


def _mine(user: User) -> Any:
    """Which jobs somebody may see: about themselves, or started by them; those with a permission only while they hold
    it."""
    own = or_(
        InsightsJob.user_id == user.id,
        InsightsJob.user_id.is_(None) & (InsightsJob.requested_by_id == user.id),
    )
    granted = InsightsJob.permission.in_(sorted(user.permission_codes))
    return or_(InsightsJob.permission.is_(None) & own, InsightsJob.user_id.is_(None) & granted,
               (InsightsJob.user_id == user.id) & granted)  # fmt: skip


def visible(db: Session, user: User, job_id: uuid.UUID) -> InsightsJob:
    """A job the person may see. NotFound otherwise."""
    job = db.scalar(select(InsightsJob).where(InsightsJob.id == job_id, _mine(user)))
    if job is None:
        raise NotFound("Job not found.")
    return job


def listing(
    db: Session, user: User, *, kinds: Iterable[str] | None = None, limit: int = 20
) -> list[InsightsJob]:
    """The latest jobs the person may see, newest first."""
    stmt = select(InsightsJob).where(_mine(user))
    if kinds is not None:
        stmt = stmt.where(InsightsJob.kind.in_(tuple(kinds)))
    return list(db.scalars(stmt.order_by(InsightsJob.created_at.desc(), InsightsJob.id.desc()).limit(limit)))


def _lock(db: Session, job_id: uuid.UUID) -> InsightsJob | None:
    db.flush()  # populate_existing would drop changes that aren't written yet
    return db.scalar(
        select(InsightsJob)
        .where(InsightsJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _without(values: dict[str, Any] | None, *keys: str) -> dict[str, Any]:
    return {k: v for k, v in (values or {}).items() if k not in keys}


def cancel(db: Session, job: InsightsJob) -> InsightsJob:
    """Cancel a job: at once when it isn't running, else at its next checkpoint. Whether the caller may is their
    check."""
    row = _lock(db, job.id)
    if row is None or row.status in FINAL:
        return job if row is None else row
    if row.status != "running":
        _finish(db, row, "cancelled")
        return row
    row.cancel_requested = True
    row.params = _without(row.params, AGAIN)  # cancelled, not started over
    db.flush()
    _changed(db, row)
    return row


def start_over(db: Session, user_id: uuid.UUID | None, kinds: Iterable[str] | None = None) -> int:
    """Have a person's active jobs begin again: what they have read may be gone (somebody deleted listening history). A
    running one stops at its next checkpoint, so it stores nothing more, and is queued again as the same job; one
    that is queued or waits starts from the beginning when it runs. ``user_id`` None: the server's own jobs. Returns how
    many it touched."""
    stmt = select(InsightsJob).where(
        InsightsJob.user_id == user_id, InsightsJob.status.in_(registry.ACTIVE_JOB_STATUSES)
    )
    if kinds is not None:
        stmt = stmt.where(InsightsJob.kind.in_(tuple(kinds)))
    rows = db.scalars(
        stmt.order_by(InsightsJob.id).with_for_update().execution_options(populate_existing=True)
    ).all()
    for row in rows:
        if row.status == "running":
            row.cancel_requested = True
            row.params = {**(row.params or {}), AGAIN: True}
        else:
            row.progress = {}
    db.flush()
    return len(rows)


def forget(db: Session, user_id: uuid.UUID, kinds: Iterable[str] = ("query",)) -> int:
    """Delete a person's finished jobs of these kinds with their results (their history changed or was deleted)."""
    result = db.execute(
        delete(InsightsJob).where(
            InsightsJob.user_id == user_id,
            InsightsJob.kind.in_(tuple(kinds)),
            InsightsJob.status.in_(FINAL),
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)


def wake(db: Session, job: InsightsJob) -> bool:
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


class _Gone(_Stop):
    """The job's row or its person was deleted."""


class _Cancelled(_Stop):
    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or "cancelled")
        self.message = message


class _HandOff(_Stop):
    pass


class _GiveWay(_Stop):
    """Other jobs wait, and this one had its turn."""


class _Lost(_Stop):
    """Another worker took the job over."""


class _Wait(_Stop):
    def __init__(self, waiting_for: str, retry_at: datetime | None) -> None:
        super().__init__(waiting_for)
        self.waiting_for, self.retry_at = waiting_for, retry_at


class _Retry(_Stop):
    def __init__(self, message: str, delay: timedelta | None, code: str = "internal_error") -> None:
        super().__init__(message)
        self.message, self.delay, self.code = message, delay, code


class _Fail(_Stop):
    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.message, self.code = message, code


class JobContext:
    """What a handler gets: the session (without anyone's restrictions), the job and the controls."""

    def __init__(self, db: Session, job: InsightsJob, *, worker_id: str) -> None:
        self.db = db
        self.job = job
        self.worker_id = worker_id
        self._started = time.monotonic()

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.job.params or {})

    @property
    def progress(self) -> dict[str, Any]:
        return dict(self.job.progress or {})

    @property
    def user(self) -> User:
        """The person the job is about (ValueError for jobs about the server)."""
        if self.job.user_id is None:
            raise ValueError("this job has no person")
        user = self.db.get(User, self.job.user_id)
        if user is None:
            raise _Gone()
        return user

    def as_person(self, user: User | None = None) -> contextlib.AbstractContextManager[None]:
        """Read for the job's person, or for ``user`` (somebody who gets a report): their library restrictions, and
        imported history as far as they let Statistics and Insights use it."""
        return scope.as_person(self.db, user or self.user)

    def check(self) -> None:
        """Stop here when the job was cancelled or taken over (without committing)."""
        flags = self.db.execute(
            select(InsightsJob.cancel_requested, InsightsJob.worker_id).where(InsightsJob.id == self.job.id)
        ).one_or_none()
        if flags is None:
            raise _Gone()
        if flags.worker_id != self.worker_id:
            raise _Lost()
        if flags.cancel_requested:
            raise _Cancelled()

    def step(self, step: str) -> None:
        """Enter a named step (committed, published)."""
        self.checkpoint(step=step, publish=True)

    def checkpoint(self, *, step: str | None = None, publish: bool = False, **progress: Any) -> None:
        """Merge ``progress`` (``percent``, counts, where to go on), commit, refresh the heartbeat, tell clients, then
        stop the handler when it should (see the module). Call it between consistent units of work, outside
        :meth:`as_person`'s read-only answers. ``progress`` is stored and shown: ids and numbers, no names."""
        from sonara.services.insights import events

        job = self.job
        if progress:
            shown = {k: str(v) if isinstance(v, uuid.UUID | date) else v for k, v in progress.items()}
            job.progress = {**(job.progress or {}), **shown}
        if step is not None:
            job.step = step[:32]
        job.heartbeat_at = utcnow()
        self.db.flush()
        if publish:
            events.job_changed(self.db, job)
        else:
            events.job_progress(self.db, job)
        self.db.commit()
        for row in list(self.db.identity_map.values()):  # roles and restrictions may have changed meanwhile
            if isinstance(row, User):
                self.db.expire(row)
        self.check()
        if time.monotonic() - self._started > RUN_BUDGET_S:
            raise _HandOff()

    def give_way(self) -> None:
        """Let other jobs run when some wait and this one had its turn (:data:`TURN_S`); it goes on from ``progress``
        in a new run when they had theirs. For work that takes minutes, behind a checkpoint it can go on from."""
        if time.monotonic() - self._started < TURN_S:
            return
        waiting = or_(InsightsJob.status == "queued",
                      (InsightsJob.status == "waiting") & (InsightsJob.waiting_for == "slot"))  # fmt: skip
        if self.db.scalar(select(InsightsJob.id).where(InsightsJob.id != self.job.id, waiting).limit(1)):
            raise _GiveWay()

    def wait(
        self, waiting_for: str, *, retry_in: timedelta | None = None, retry_at: datetime | None = None
    ) -> NoReturn:
        """Park the job until ``retry_at``/``retry_in`` (None: until :func:`wake`); the work so far is committed."""
        when = retry_at or (utcnow() + retry_in if retry_in is not None else None)
        self.db.flush()
        self.db.commit()
        raise _Wait(waiting_for[:32], when)

    def retry(
        self, message: str, *, delay: timedelta | None = None, code: str = "temporary_problem"
    ) -> NoReturn:
        """Try again later (a failure: :data:`MAX_FAILURES` at most)."""
        raise _Retry(message, delay, code)

    def fail(self, message: str, *, code: str) -> NoReturn:
        """Fail the job now. ``message`` is shown to the person: what happened and what to do about it."""
        raise _Fail(message, code)


class _Heartbeat:
    """Keeps the heartbeat fresh while one long unit of work runs (a thread with its own sessions)."""

    def __init__(self, job_id: uuid.UUID, worker: str) -> None:
        self.job_id, self.worker = job_id, worker
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="insights-job-heartbeat", daemon=True)

    def _run(self) -> None:
        from sonara.db.session import session_scope

        while not self._stop.wait(HEARTBEAT_EVERY_S):
            try:
                with session_scope() as db:
                    db.execute(
                        update(InsightsJob)
                        .where(InsightsJob.id == self.job_id, InsightsJob.worker_id == self.worker)
                        .values(heartbeat_at=utcnow())
                    )
            except Exception:
                logger.debug("insights job heartbeat failed", exc_info=True)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()


class _Slot:
    """A job slot: a session-level advisory lock ``(45, n)`` for n in 1..max_concurrent_jobs, held by a connection of
    its own while the job runs."""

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
            logger.debug("insights job slot release failed", exc_info=True)
        finally:
            self.conn.close()
            self.conn = None


def _worker_name(worker_id: str | None) -> str:
    import os
    import socket

    return (worker_id or f"{socket.gethostname()}:{os.getpid()}")[:100] + f":{uuid.uuid4().hex[:8]}"


def _backoff(failures: int, delay: timedelta | None) -> timedelta:
    if delay is not None:
        return delay
    return min(RETRY_MAX, RETRY_BASE * (1 << min(max(0, failures - 1), 10)))


def run(job_id: uuid.UUID, *, worker_id: str | None = None) -> str:
    """Celery entry point: take a job slot, claim the job, run its handler, record the outcome. Returns the status it
    ended in (``skipped``: it wasn't queued; ``gone``: it was deleted meanwhile; ``lost``: another worker has it)."""
    from sonara.db.session import session_scope

    load_modules()
    worker = _worker_name(worker_id)
    with session_scope() as db:
        limit = config.settings(db).max_concurrent_jobs
    slot = _Slot(limit)
    if not slot.acquire():
        with session_scope() as db:
            parked = db.execute(
                update(InsightsJob)
                .where(InsightsJob.id == job_id, InsightsJob.status == "queued")
                .values(status="waiting", waiting_for="slot", next_attempt_at=utcnow() + SLOT_RETRY)
                .returning(InsightsJob.id)
            ).scalar()
            row = db.get(InsightsJob, parked) if parked is not None else None
            if row is not None:
                _changed(db, row)
        return "waiting" if parked is not None else "skipped"
    try:
        return _run_claimed(job_id, worker)
    finally:
        slot.release()
        _wake_slot_waiter()


def _claim(db: Session, job_id: uuid.UUID, worker: str) -> InsightsJob | None:
    job = _lock(db, job_id)
    if job is None or job.status != "queued":
        return None
    now = utcnow()
    job.status, job.worker_id, job.heartbeat_at = "running", worker, now
    job.waiting_for, job.next_attempt_at = None, None
    job.started_at = job.started_at or now
    job.attempts += 1
    db.flush()
    _changed(db, job)
    return job


@contextlib.contextmanager
def _inside_flow_origin(job: InsightsJob) -> Iterator[None]:
    from sonara.services.collections.jobs import inside_origin

    with inside_origin((job.params or {}).get(FLOW_ORIGIN)):
        yield


def _check_allowed(db: Session, job: InsightsJob) -> None:
    """Whether the job may run now: Insights is on, for the server and for its person, and the account works."""
    if job.user_id is not None:
        user = db.get(User, job.user_id)
        if user is None:
            raise _Gone()
        if not user.is_active and job.kind not in _while_off:
            raise _Cancelled(NO_ACCOUNT)
    if job.kind in _while_off:
        return
    if not config.enabled(db) or (job.user_id is not None and not preferences.get(db, job.user_id).enabled):
        raise _Cancelled(DISABLED)


def _run_claimed(job_id: uuid.UUID, worker: str) -> str:
    from sonara.db.session import session_scope

    with session_scope() as db:
        if _claim(db, job_id, worker) is None:
            return "skipped"
    with session_scope() as db, _Heartbeat(job_id, worker):
        job = db.get(InsightsJob, job_id)
        if job is None:
            return "gone"
        kind = job.kind
        fn = handler_for(kind)
        ctx = JobContext(db, job, worker_id=worker)
        with _inside_flow_origin(job):
            stop: _Stop | None = None
            result: dict[str, Any] = {}
            try:
                _check_allowed(db, job)
                ctx.check()
                if fn is None:
                    raise _Fail("This isn't available in this version of Sonara.", "not_available")
                result = fn(ctx) or {}
                db.flush()
            except _Stop as exc:
                stop = exc
            except SonaraError as exc:
                stop = _Fail(exc.message, exc.code)
            except Exception as exc:
                logger.exception("insights job failed", extra={"job_id": str(job_id), "kind": kind})
                stop = _Retry(type(exc).__name__, None)  # its words may name music: they're for the log only
            if stop is not None:
                db.rollback()
            return _stopped(db, job_id, stop, worker, result=result)


def _again(job: InsightsJob, stop: _Stop | None) -> bool:
    """Whether a job that stopped is to start over (:func:`start_over`) rather than end ``cancelled``."""
    if not job.cancel_requested or not (job.params or {}).get(AGAIN):
        return False
    return not isinstance(stop, _Gone) and not (isinstance(stop, _Cancelled) and stop.message)


def _stopped(
    db: Session, job_id: uuid.UUID, stop: _Stop | None, worker: str, *, result: dict[str, Any]
) -> str:
    """Record how a run ended. ``stop`` None: the handler returned; its work is still uncommitted in ``db`` and is
    committed together with the job's end."""
    job = _lock(db, job_id)
    if job is None:  # deleted together with its person
        db.rollback()
        return "gone"
    if job.worker_id != worker or isinstance(stop, _Lost):  # someone else has it: leave it to them
        db.rollback()
        return "lost"
    if _again(job, stop):
        if stop is None:  # it finished with what it had read before that was deleted: none of it is kept
            db.rollback()
            job = _lock(db, job_id)
            if job is None:
                return "gone"
        _start_again(db, job)
    elif stop is None:
        job.result = {**_without(job.result, "code"), **result}
        _finish(db, job, "completed")
    elif isinstance(stop, _Cancelled | _Gone) or job.cancel_requested:
        _finish(db, job, "cancelled", error=getattr(stop, "message", None))
    elif isinstance(stop, _Fail):
        _finish(db, job, "failed", error=stop.message, code=stop.code)
    elif isinstance(stop, _Retry):
        job.failures += 1
        job.result = {**(job.result or {}), "code": stop.code}
        if job.failures >= MAX_FAILURES:
            _finish(db, job, "failed", error=stop.message, code=stop.code)
        else:
            _park(db, job, "retry", utcnow() + _backoff(job.failures, stop.delay), error=stop.message)
    elif isinstance(stop, _Wait):
        _park(db, job, stop.waiting_for, stop.retry_at)
    elif isinstance(stop, _GiveWay):
        _park(db, job, "slot", utcnow() + SLOT_RETRY)
    elif isinstance(stop, _HandOff):
        job.status, job.worker_id = "queued", None
        db.flush()
        _enqueue(db, job.id)
        _changed(db, job)
    status = job.status
    db.commit()
    return status


def _start_again(db: Session, job: InsightsJob) -> None:
    job.status, job.worker_id, job.cancel_requested, job.step = "queued", None, False, None
    job.params, job.progress = _without(job.params, AGAIN), {}
    job.waiting_for, job.next_attempt_at, job.heartbeat_at = None, None, utcnow()
    db.flush()
    _enqueue(db, job.id)
    _changed(db, job)


def _park(
    db: Session, job: InsightsJob, reason: str, until: datetime | None, *, error: str | None = None
) -> None:
    job.status, job.waiting_for, job.next_attempt_at, job.worker_id = "waiting", reason, until, None
    if error is not None:
        job.error = error[:2000]
    db.flush()
    _changed(db, job)


_ENDED: dict[str, Callable[[Session, InsightsJob], None]] = {}


def on_end(
    kind: str,
) -> Callable[[Callable[[Session, InsightsJob], None]], Callable[[Session, InsightsJob], None]]:
    """Decorator: called when a job of this kind ends any other way than ``completed`` (failed for good, cancelled,
    given up after crashes), in the same transaction: the place to mark the report run or export it was for."""

    def decorate(fn: Callable[[Session, InsightsJob], None]) -> Callable[[Session, InsightsJob], None]:
        _ENDED[kind] = fn
        return fn

    return decorate


def _finish(
    db: Session, job: InsightsJob, status: str, *, error: str | None = None, code: str = "failed"
) -> None:
    job.status, job.finished_at, job.worker_id = status, utcnow(), None
    job.waiting_for, job.next_attempt_at = None, None
    job.error = None if status == "completed" or error is None else error[:2000]
    if status == "failed":
        job.result = {**(job.result or {}), "code": code}
    db.flush()
    if status != "completed":
        load_modules()
        if (ended := _ENDED.get(job.kind)) is not None:
            try:
                with db.begin_nested(), _inside_flow_origin(job):
                    ended(db, job)
            except Exception:
                logger.exception(
                    "what a job was for couldn't be told that it ended", extra={"kind": job.kind}
                )
    _changed(db, job)


def _wake_slot_waiter() -> None:
    """A slot came free: queue the most important job waiting for one, those that ran least first (a long job that gave
    way is older than those it made way for)."""
    from sonara.db.session import session_scope

    try:
        with session_scope() as db:
            job = db.scalar(
                select(InsightsJob)
                .where(InsightsJob.status == "waiting", InsightsJob.waiting_for == "slot")
                .order_by(InsightsJob.priority.desc(), InsightsJob.attempts, InsightsJob.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is not None:
                wake(db, job)
    except Exception:
        logger.debug("waking an insights job waiting for a slot failed", exc_info=True)


def reconcile(db: Session) -> int:
    """Scheduler tick: give running jobs whose worker stopped sending heartbeats another run (a failure; after
    :data:`MAX_FAILURES` they fail), send lost queued jobs again and queue waiting jobs whose time has come. One
    indexed lookup when nothing is pending. Returns how many it touched."""
    now = utcnow()
    stale_before = now - STALE_AFTER
    stale = or_(InsightsJob.heartbeat_at.is_(None), InsightsJob.heartbeat_at < stale_before)
    touched = 0
    for job in db.scalars(
        select(InsightsJob)
        .where(InsightsJob.status == "running", stale)
        .order_by(InsightsJob.created_at)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).all():
        touched += 1
        if _again(job, None):
            _start_again(db, job)
            continue
        if job.cancel_requested:
            _finish(db, job, "cancelled")
            continue
        job.failures += 1
        if job.failures >= MAX_FAILURES:
            _finish(db, job, "failed", error=STOPPED_TOO_OFTEN, code="worker_stopped")
            continue
        job.status, job.worker_id, job.heartbeat_at = "queued", None, now
        db.flush()
        _enqueue(db, job.id)
    for job in db.scalars(
        select(InsightsJob)
        .where(InsightsJob.status == "queued", InsightsJob.created_at < stale_before, stale)
        .with_for_update(skip_locked=True)
    ).all():
        job.heartbeat_at = now
        _enqueue(db, job.id)
        touched += 1
    for job in db.scalars(
        select(InsightsJob)
        .where(
            InsightsJob.status == "waiting",
            InsightsJob.next_attempt_at.is_not(None),
            InsightsJob.next_attempt_at <= now,
        )
        .with_for_update(skip_locked=True)
    ).all():
        job.status, job.waiting_for, job.next_attempt_at, job.heartbeat_at = "queued", None, None, now
        _enqueue(db, job.id)
        touched += 1
    db.flush()
    return touched


def prune(db: Session, *, now: datetime | None = None) -> int:
    """Delete jobs that ended more than :data:`KEEP_FINISHED` ago, with their results (a step of ``insights.tick``)."""
    result = db.execute(
        delete(InsightsJob).where(
            InsightsJob.status.in_(FINAL),
            func.coalesce(InsightsJob.finished_at, InsightsJob.created_at)
            < (now or utcnow()) - KEEP_FINISHED,
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)
