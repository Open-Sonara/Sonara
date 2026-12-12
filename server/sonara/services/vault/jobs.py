"""Durable Vault jobs (``vault_jobs``): backups, verification, restores, restore tests, retention, garbage
collection, protection, purges… Celery (task ``vault.job`` on queue ``vault``) carries only the id; the row is the
source of truth.

**Writing a handler.** ``register(kind, handler)`` at import time of your module (any module of the
``sonara.services.vault`` package is imported before jobs run, so nothing else needs editing). A handler takes a
:class:`JobContext` and returns a dict merged into ``job.result`` (the job then completes)::

    def _verify(ctx: JobContext) -> dict[str, Any]:
        for item in items_after(ctx.progress.get("cursor")):
            ...                                     # do one unit of work
            ctx.checkpoint(cursor=item.id, checked=n)  # commit, honour cancel/pause, hand off after 30 min
        return {"checked": n}

    jobs.register("verify", _verify)

``ctx.checkpoint`` commits (keep each unit of work consistent before calling it), refreshes the heartbeat, publishes
throttled ``vault.job`` progress, and raises internally to stop when the job was cancelled or paused or the run budget
(30 min) is used up (the job is re-enqueued and resumes from ``progress``). ``ctx.wait(reason, retry_in=…)`` parks the
job (``waiting``, ``waiting_for``, ``next_attempt_at``); ``ctx.retry(message)`` retries with backoff;
``ctx.fail(message)`` fails it at once. Store errors that escape a handler are handled the same way:
``TransferBlocked`` waits for the transfer window (10 min), ``QuotaReached`` waits an hour, ``StoreUnavailable`` and
unexpected errors retry with backoff (1, 2, 4… minutes, at most :data:`MAX_ATTEMPTS` attempts), ``SonaraError`` fails.
A policy's backup job (``params.retries``, the policy's ``failure.retries`` when it was queued) is instead tried again
that many times after failed tries (``result.failed_tries``; a worker that stopped counts as one, waits, pauses and
hand-offs don't): :func:`tries_left`.

**Concurrency.** At most ``vault.max_concurrent_jobs`` jobs run at once (session advisory locks ``(40, 1..N)`` held
by a dedicated connection for the run); a job that finds no free slot waits (``waiting_for="slot"``) and is woken when
another finishes. The scheduler's tick calls :func:`reconcile` (stale heartbeats, lost messages, due waits).

**Tests.** ``tests/vault_helpers.run_jobs_inline(dispatched)`` runs the queued ``vault.job`` messages in-process.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, NoReturn

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import VaultJob
from sonara.services.vault import registry
from sonara.worker import dispatch

logger = logging.getLogger("sonara.vault.jobs")

TASK = "vault.job"
QUEUE = "vault"
STALE_AFTER = timedelta(minutes=10)
HEARTBEAT_EVERY_S = 30.0
RUN_BUDGET_S = 1800.0  # a run hands a long job on to a new task after this long (tests may lower it)
MAX_ATTEMPTS = 5
RETRY_BASE = timedelta(minutes=1)
RETRY_MAX = timedelta(hours=6)
SLOT_RETRY = timedelta(minutes=1)
LOCK_CLASS = 40
FINAL = ("completed", "failed", "cancelled")
STOPPED_TOO_OFTEN = "The worker stopped too many times."

Handler = Callable[["JobContext"], dict[str, Any] | None]
PolicyRunner = Callable[[Session, uuid.UUID], Any]

_handlers: dict[str, Handler] = {}
_policy_runner: list[PolicyRunner] = []
_loaded = False
_load_lock = threading.Lock()

# The partial unique index on job_key as a literal predicate (bound parameters break ON CONFLICT matching once
# psycopg prepares the statement; see services/quality/jobs.py).
_ACTIVE_KEY = text(
    "job_key IS NOT NULL AND status IN (" + ", ".join(f"'{s}'" for s in registry.JOB_ACTIVE) + ")"
)

__all__ = [
    "MAX_ATTEMPTS",
    "QUEUE",
    "RUN_BUDGET_S",
    "STALE_AFTER",
    "TASK",
    "JobContext",
    "active",
    "cancel",
    "clean_work_dirs",
    "create",
    "create_or_get",
    "load_modules",
    "pause",
    "reconcile",
    "register",
    "register_policy_runner",
    "resume",
    "run",
    "run_policy",
    "tries_left",
    "wake",
]


# --- registration -------------------------------------------------------------------------------------------------


def register(kind: str, handler: Handler) -> None:
    """Register the handler of a job kind (one per kind; registering the same function again is harmless)."""
    if kind not in registry.JOB_KINDS:
        raise ValueError(f"unknown Vault job kind {kind!r}")
    current = _handlers.get(kind)
    if (
        current is not None
        and current is not handler
        and getattr(current, "__qualname__", None) != getattr(handler, "__qualname__", None)
    ):
        raise ValueError(f"a handler for Vault {kind} jobs is already registered")
    _handlers[kind] = handler


def register_policy_runner(runner: PolicyRunner) -> None:
    """Register what the scheduled task ``vault.policy`` calls with a policy id (the policies builder's). The last
    registration wins."""
    _policy_runner[:] = [runner]


def load_modules() -> None:
    """Import every module of ``sonara.services.vault`` once, so their ``register`` calls have run."""
    global _loaded
    if _loaded:
        return
    with _load_lock:
        if _loaded:
            return
        import sonara.services.vault as package

        for info in pkgutil.iter_modules(package.__path__):
            if not info.name.startswith("_"):
                importlib.import_module(f"{package.__name__}.{info.name}")
        _loaded = True


def handler_for(kind: str) -> Handler | None:
    load_modules()
    return _handlers.get(kind)


# --- creating and controlling -------------------------------------------------------------------------------------


def _enqueue(db: Session, job_id: uuid.UUID) -> None:
    dispatch.enqueue_after_commit(db, TASK, queue=QUEUE, job_id=str(job_id))


def create_or_get(
    db: Session,
    kind: str,
    *,
    job_key: str | None = None,
    origin: str = "manual",
    actor_id: uuid.UUID | None = None,
    params: dict[str, Any] | None = None,
    policy_id: uuid.UUID | None = None,
    point_id: uuid.UUID | None = None,
    destination_id: uuid.UUID | None = None,
    restore_id: uuid.UUID | None = None,
    test_id: uuid.UUID | None = None,
    operation_id: uuid.UUID | None = None,
    priority: int = 0,
    enqueue: bool = True,
) -> tuple[VaultJob, bool]:
    """A new queued job, or the active job holding ``job_key`` (queued, running, waiting or paused): returns
    (job, created). Sent to a worker after commit unless ``enqueue`` is false."""
    if kind not in registry.JOB_KINDS:
        raise ValueError(f"unknown Vault job kind {kind!r}")
    if origin not in registry.JOB_ORIGINS:
        raise ValueError(f"unknown Vault job origin {origin!r}")
    values = {"id": uuid.uuid4(), "kind": kind, "status": "queued", "job_key": job_key, "origin": origin,
              "created_by_id": actor_id, "params": params or {}, "policy_id": policy_id, "point_id": point_id,
              "destination_id": destination_id, "restore_id": restore_id, "test_id": test_id,
              "operation_id": operation_id, "priority": max(-100, min(100, priority))}  # fmt: skip
    stmt = insert(VaultJob).values(**values)
    if job_key is not None:
        stmt = stmt.on_conflict_do_nothing(index_elements=[VaultJob.job_key], index_where=_ACTIVE_KEY)
    inserted = db.execute(stmt.returning(VaultJob.id)).scalar()
    if inserted is None:
        assert job_key is not None
        existing = active(db, job_key)
        if existing is None:  # it finished in between: try once more
            return create_or_get(db, kind, job_key=job_key, origin=origin, actor_id=actor_id, params=params,
                                 policy_id=policy_id, point_id=point_id, destination_id=destination_id,
                                 restore_id=restore_id, test_id=test_id, operation_id=operation_id,
                                 priority=priority, enqueue=enqueue)  # fmt: skip
        return existing, False
    job = db.get(VaultJob, inserted)
    assert job is not None
    if enqueue:
        _enqueue(db, job.id)
    from sonara.services.vault import events

    events.job_changed(db, job)
    return job, True


def create(db: Session, kind: str, **kwargs: Any) -> VaultJob:
    """Like :func:`create_or_get`, returning only the job (the active one when ``job_key`` is taken)."""
    return create_or_get(db, kind, **kwargs)[0]


def active(db: Session, job_key: str) -> VaultJob | None:
    """The active job holding ``job_key``."""
    return db.scalar(
        select(VaultJob).where(VaultJob.job_key == job_key, VaultJob.status.in_(registry.JOB_ACTIVE))
    )


def _changed(db: Session, job: VaultJob) -> None:
    from sonara.services.vault import events

    events.job_changed(db, job)


def cancel(db: Session, job: VaultJob) -> VaultJob:
    """Cancel a job: at once when it isn't running, else at its next checkpoint. Permission checks are the
    caller's."""
    if job.status in FINAL:
        return job
    if job.status == "running":
        job.cancel_requested = True
    else:
        job.status, job.finished_at, job.waiting_for, job.next_attempt_at = "cancelled", utcnow(), None, None
        _cleanup(job.id)
    db.flush()
    _changed(db, job)
    return job


def pause(db: Session, job: VaultJob) -> VaultJob:
    """Pause a job: at once when queued or waiting, else at its next checkpoint (``progress`` is kept)."""
    if job.status in ("queued", "waiting"):
        job.status, job.waiting_for, job.next_attempt_at = "paused", None, None
    elif job.status == "running":
        job.pause_requested = True
    db.flush()
    _changed(db, job)
    return job


def resume(db: Session, job: VaultJob) -> VaultJob:
    """Resume a paused job (queued again, continuing from its ``progress``)."""
    if job.status == "paused":
        job.status, job.pause_requested, job.worker_id = "queued", False, None
        db.flush()
        _enqueue(db, job.id)
        _changed(db, job)
    elif job.status == "running":
        job.pause_requested = False
        db.flush()
    return job


def wake(db: Session, job: VaultJob) -> bool:
    """Queue a waiting job now (what it waited for arrived). False when it wasn't waiting."""
    if job.status != "waiting":
        return False
    job.status, job.waiting_for, job.next_attempt_at, job.worker_id = "queued", None, None, None
    db.flush()
    _enqueue(db, job.id)
    _changed(db, job)
    return True


# --- running --------------------------------------------------------------------------------------------------


class _Stop(Exception):
    pass


class _Cancelled(_Stop):
    pass


class _Paused(_Stop):
    pass


class _HandOff(_Stop):
    pass


class _Wait(_Stop):
    def __init__(self, waiting_for: str, retry_at: datetime | None, detail: str | None) -> None:
        super().__init__(waiting_for)
        self.waiting_for, self.retry_at, self.detail = waiting_for, retry_at, detail


class _Retry(_Stop):
    def __init__(self, message: str, delay: timedelta | None) -> None:
        super().__init__(message)
        self.message, self.delay = message, delay


class _Fail(_Stop):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class JobContext:
    """What a handler gets: the session, the job row and the controls."""

    def __init__(self, db: Session, job: VaultJob, *, worker_id: str) -> None:
        self.db = db
        self.job = job
        self.worker_id = worker_id
        self._started = time.monotonic()
        self._work_dir: Any = None

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.job.params or {})

    @property
    def progress(self) -> dict[str, Any]:
        return dict(self.job.progress or {})

    @property
    def work_dir(self) -> Any:
        """``<backup dir>/vault/work/<job id>/``: spools and partial files; kept while the job waits or hands off,
        removed when it ends."""
        if self._work_dir is None:
            from sonara.services.vault import paths

            self._work_dir = paths.job_work_dir(self.job.id)
        return self._work_dir

    def step(self, step: str) -> None:
        """Enter a named step (committed, published)."""
        self.checkpoint(step=step, publish=True)

    def checkpoint(self, *, step: str | None = None, publish: bool = False, **progress: Any) -> None:
        """Merge ``progress`` (counts, bytes, the resume ``cursor``…), set ``step``, commit, refresh the heartbeat,
        publish throttled progress, then stop the handler when the job was cancelled or paused or the run budget is
        used up. Call it between consistent units of work."""
        job = self.job
        if progress:
            job.progress = {**(job.progress or {}), **{k: (str(v) if isinstance(v, uuid.UUID) else v)
                                                       for k, v in progress.items()}}  # fmt: skip
        if step is not None:
            job.step = step[:32]
        job.heartbeat_at = utcnow()
        self.db.flush()
        from sonara.services.vault import events

        if publish:
            events.job_changed(self.db, job)  # sent when the commit below succeeds
        else:
            events.job_progress(self.db, job)
        self.db.commit()
        flags = self.db.execute(select(VaultJob.cancel_requested, VaultJob.pause_requested, VaultJob.worker_id)
                                .where(VaultJob.id == job.id)).one()  # fmt: skip
        if flags.cancel_requested:
            raise _Cancelled()
        if flags.worker_id != self.worker_id:
            raise _Cancelled()  # another worker took it over (reconcile thought this one dead)
        if flags.pause_requested:
            raise _Paused()
        if time.monotonic() - self._started > RUN_BUDGET_S:
            raise _HandOff()

    def should_stop(self) -> bool:
        """Whether the job was asked to stop (cancel or pause), without raising."""
        flags = self.db.execute(select(VaultJob.cancel_requested, VaultJob.pause_requested)
                                .where(VaultJob.id == self.job.id)).one()  # fmt: skip
        return bool(flags.cancel_requested or flags.pause_requested)

    def wait(self, waiting_for: str, *, retry_in: timedelta | None = None, retry_at: datetime | None = None,
             detail: str | None = None) -> NoReturn:  # fmt: skip
        """Park the job until ``retry_at``/``retry_in`` (None: until :func:`wake`). ``waiting_for`` is a short
        reason (``slot``, ``transfer``, ``quota``, ``destination``, ``approval``, ``retry``…)."""
        when = retry_at or (utcnow() + retry_in if retry_in is not None else None)
        raise _Wait(waiting_for[:32], when, detail)

    def retry(self, message: str, *, delay: timedelta | None = None) -> NoReturn:
        """Try again later with backoff (fails when no tries are left: :func:`tries_left`)."""
        raise _Retry(message, delay)

    def fail(self, message: str) -> NoReturn:
        """Fail the job now (no retry)."""
        raise _Fail(message)


class _Heartbeat:
    """Keeps the heartbeat fresh while one long unit of work runs (a thread with its own sessions)."""

    def __init__(self, job_id: uuid.UUID, worker: str) -> None:
        self.job_id, self.worker = job_id, worker
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="vault-job-heartbeat", daemon=True)

    def _run(self) -> None:
        from sonara.db.session import session_scope

        while not self._stop.wait(HEARTBEAT_EVERY_S):
            try:
                with session_scope() as db:
                    db.execute(update(VaultJob).where(VaultJob.id == self.job_id, VaultJob.worker_id == self.worker)
                               .values(heartbeat_at=utcnow()))  # fmt: skip
            except Exception:
                logger.debug("vault job heartbeat failed", exc_info=True)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()


class _Slot:
    """A job slot: a session-level advisory lock ``(40, n)`` for n in 1..max_concurrent_jobs, held by a dedicated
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
            logger.debug("vault job slot release failed", exc_info=True)
        finally:
            self.conn.close()
            self.conn = None


def _worker_name(worker_id: str | None) -> str:
    import os
    import socket

    return (worker_id or f"{socket.gethostname()}:{os.getpid()}")[:100] + f":{uuid.uuid4().hex[:8]}"


def _policy_retries(job: VaultJob) -> int | None:
    value = (job.params or {}).get("retries")
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10 else None


def failed_tries(job: VaultJob) -> int:
    """How many tries of a policy's backup job failed so far (0 for other jobs)."""
    value = (job.result or {}).get("failed_tries")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def tries_left(job: VaultJob) -> bool:
    """Whether a failure now may be tried again: a policy's backup job while fewer tries failed than the policy's
    ``failure.retries`` (``params.retries``), any other job while it has run fewer than :data:`MAX_ATTEMPTS`
    times."""
    retries = _policy_retries(job)
    if retries is None:
        return job.attempts < MAX_ATTEMPTS
    return failed_tries(job) < retries


def _count_failure(job: VaultJob) -> None:
    """A try of a policy's backup job failed and it will be tried again: counted in ``result.failed_tries``."""
    if _policy_retries(job) is not None:
        job.result = {**(job.result or {}), "failed_tries": failed_tries(job) + 1}


def _backoff(attempts: int, delay: timedelta | None) -> timedelta:
    if delay is not None:
        return delay
    return min(RETRY_MAX, RETRY_BASE * (1 << min(max(0, attempts - 1), 20)))


def _cleanup(job_id: uuid.UUID) -> None:
    from sonara.services.vault import paths

    try:
        paths.remove(paths.work_dir() / str(job_id))
    except Exception:
        logger.debug("vault job work dir not removed", exc_info=True)


def run(job_id: uuid.UUID, *, worker_id: str | None = None) -> str:
    """Celery entry point: take a job slot, claim the job, run its handler, record the outcome. Returns the status
    it ended in (or ``skipped`` when it wasn't queued)."""
    from sonara.db.session import session_scope
    from sonara.services.vault import config, events

    load_modules()
    worker = _worker_name(worker_id)
    with session_scope() as db:
        limit = config.settings(db).max_concurrent_jobs
    slot = _Slot(limit)
    if not slot.acquire():
        with session_scope() as db:
            parked = db.execute(update(VaultJob).where(VaultJob.id == job_id, VaultJob.status == "queued")
                                .values(status="waiting", waiting_for="slot", next_attempt_at=utcnow() + SLOT_RETRY)
                                .returning(VaultJob.id)).scalar()  # fmt: skip
            if parked is not None:
                job_row = db.get(VaultJob, job_id)
                if job_row is not None:
                    events.job_changed(db, job_row)
        return "waiting" if parked is not None else "skipped"
    try:
        return _run_claimed(job_id, worker)
    finally:
        slot.release()
        _wake_slot_waiter()


def _run_claimed(job_id: uuid.UUID, worker: str) -> str:
    from sonara.db.session import session_scope
    from sonara.services.vault import events

    with session_scope() as db:
        claimed = db.execute(
            update(VaultJob)
            .where(VaultJob.id == job_id, VaultJob.status == "queued")
            .values(status="running", worker_id=worker, heartbeat_at=utcnow(), waiting_for=None,
                    next_attempt_at=None, started_at=func.coalesce(VaultJob.started_at, utcnow()),
                    attempts=VaultJob.attempts + 1)
            .returning(VaultJob.id)
        ).scalar()  # fmt: skip
        if claimed is None:
            return "skipped"
        row = db.get(VaultJob, job_id)
        assert row is not None
        events.job_changed(db, row)
    with session_scope() as db, _Heartbeat(job_id, worker):
        job = db.get(VaultJob, job_id)
        assert job is not None
        ctx = JobContext(db, job, worker_id=worker)
        fn = handler_for(job.kind)
        try:
            if fn is None:
                raise _Fail(f"Vault {job.kind.replace('_', ' ')} jobs aren't available in this version.")
            result = fn(ctx)
        except _Stop as stop:
            db.rollback()
            return _stopped(db, job_id, stop)
        except SonaraError as exc:
            db.rollback()
            return _end(db, job_id, "failed", error=exc.message)
        except Exception as exc:
            db.rollback()
            translated = _translate(exc)
            if translated is not None:
                return _stopped(db, job_id, translated)
            logger.exception("vault job failed", extra={"job_id": str(job_id), "kind": job.kind})
            return _stopped(db, job_id, _Retry(f"{type(exc).__name__}: {exc}", None))
        job.result = {**(job.result or {}), **(result or {})}
        return _end(db, job_id, "completed")


def _translate(exc: Exception) -> _Stop | None:
    from sonara.services.vault.store import QuotaReached, StoreUnavailable, TransferBlocked

    if isinstance(exc, TransferBlocked):
        return _Wait("transfer", utcnow() + timedelta(minutes=10), exc.reason)
    if isinstance(exc, QuotaReached):
        return _Wait("quota", utcnow() + timedelta(hours=1), str(exc))
    if isinstance(exc, StoreUnavailable):
        return _Retry(str(exc), None)
    return None


def _stopped(db: Session, job_id: uuid.UUID, stop: _Stop) -> str:
    from sonara.services.vault import events

    job = db.get(VaultJob, job_id, populate_existing=True)
    assert job is not None
    if isinstance(stop, _Cancelled):
        return _end(db, job_id, "cancelled")
    if isinstance(stop, _Fail):
        return _end(db, job_id, "failed", error=stop.message)
    if isinstance(stop, _Retry):
        if not tries_left(job):
            return _end(db, job_id, "failed", error=stop.message)
        _count_failure(job)
        # a policy's backup backs off by its failed tries (waits, pauses and hand-offs don't add to them)
        tries = failed_tries(job) if _policy_retries(job) is not None else job.attempts
        job.status, job.waiting_for = "waiting", "retry"
        job.next_attempt_at, job.error = utcnow() + _backoff(tries, stop.delay), stop.message[:2000]
    elif isinstance(stop, _Wait):
        job.status, job.waiting_for, job.next_attempt_at = "waiting", stop.waiting_for, stop.retry_at
        if stop.detail:
            job.result = {**(job.result or {}), "waiting_detail": stop.detail[:500]}
    elif isinstance(stop, _Paused):
        job.status, job.pause_requested = "paused", False
    elif isinstance(stop, _HandOff):
        job.status = "queued"
        _enqueue(db, job_id)
    job.worker_id = None
    if job.cancel_requested:  # asked to cancel meanwhile
        return _end(db, job_id, "cancelled")
    db.flush()
    db.commit()
    events.job_changed(db, job)
    return job.status


def _end(db: Session, job_id: uuid.UUID, status: str, *, error: str | None = None) -> str:
    from sonara.services.vault import events

    job = db.get(VaultJob, job_id)
    assert job is not None
    job.status, job.finished_at, job.worker_id = status, utcnow(), None
    job.waiting_for, job.next_attempt_at = None, None
    if error is not None:
        job.error = error[:2000]
    db.flush()
    db.commit()
    events.job_changed(db, job)
    _cleanup(job_id)
    return status


def _wake_slot_waiter() -> None:
    """A slot came free: queue the most important job waiting for one."""
    from sonara.db.session import session_scope

    try:
        with session_scope() as db:
            job = db.scalar(select(VaultJob).where(VaultJob.status == "waiting", VaultJob.waiting_for == "slot")
                            .order_by(VaultJob.priority.desc(), VaultJob.created_at)
                            .limit(1).with_for_update(skip_locked=True))  # fmt: skip
            if job is not None:
                wake(db, job)
    except Exception:
        logger.debug("waking a vault job waiting for a slot failed", exc_info=True)


def reconcile(db: Session) -> int:
    """Scheduler tick: requeue running jobs whose worker stopped sending heartbeats (a failed try; failed when no tries
    are left, :func:`tries_left`: a backup is then announced as a failed run), send lost queued jobs again and queue
    waiting jobs whose ``next_attempt_at`` passed. One indexed lookup when nothing is pending."""
    now = utcnow()
    stale = list(db.scalars(select(VaultJob).where(
        VaultJob.status == "running", VaultJob.heartbeat_at < now - STALE_AFTER,
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in stale:
        if job.cancel_requested:
            job.status, job.finished_at, job.worker_id = "cancelled", now, None
        elif not tries_left(job):
            job.status, job.error, job.finished_at, job.worker_id = (
                "failed", STOPPED_TOO_OFTEN, now, None)  # fmt: skip
            if job.kind == "backup":
                from sonara.services.vault import engine

                engine.lost_run(db, job, STOPPED_TOO_OFTEN)
        else:
            _count_failure(job)
            job.status, job.worker_id, job.heartbeat_at = "queued", None, now
            _enqueue(db, job.id)
    lost = list(db.scalars(select(VaultJob).where(
        VaultJob.status == "queued", VaultJob.created_at < now - STALE_AFTER,
        (VaultJob.heartbeat_at.is_(None)) | (VaultJob.heartbeat_at < now - STALE_AFTER),
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in lost:
        job.heartbeat_at = now
        _enqueue(db, job.id)
    due = list(db.scalars(select(VaultJob).where(
        VaultJob.status == "waiting", VaultJob.next_attempt_at.is_not(None), VaultJob.next_attempt_at <= now,
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in due:
        job.status, job.waiting_for, job.next_attempt_at, job.heartbeat_at = "queued", None, None, now
        _enqueue(db, job.id)
    return len(stale) + len(lost) + len(due)


# --- housekeeping -------------------------------------------------------------------------------------------------

SCRATCH_MAX_AGE_S = 2 * 86400


def clean_work_dirs(db: Session) -> dict[str, Any]:
    """Maintenance step ``jobs.work_cleanup``: remove ``work/<job id>/`` folders of jobs that ended or no longer exist
    (a worker that died, a job ``reconcile`` failed) and scratch folders untouched for two days. Active jobs' folders
    are kept."""
    from sonara.services.vault import paths

    root = paths.work_dir()
    active_ids = {
        str(i) for i in db.scalars(select(VaultJob.id).where(VaultJob.status.in_(registry.JOB_ACTIVE)))
    }
    cutoff = time.time() - SCRATCH_MAX_AGE_S
    removed = 0
    for entry in sorted(root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        try:
            is_job = str(uuid.UUID(entry.name)) == entry.name
        except ValueError:
            is_job = False
        if (is_job and entry.name in active_ids) or (not is_job and entry.stat().st_mtime > cutoff):
            continue
        paths.remove(entry)
        removed += 1
    return {"removed": removed}


def _register_maintenance() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("jobs.work_cleanup", clean_work_dirs, order=900)


_register_maintenance()


# --- scheduled policies -------------------------------------------------------------------------------------------


def run_policy(policy_id: uuid.UUID) -> dict[str, Any]:
    """The scheduled task ``vault.policy``: hand the policy to the registered runner (the policies builder's)."""
    from sonara.db.session import session_scope

    load_modules()
    if not _policy_runner:
        logger.warning("no Vault policy runner is registered; scheduled policy %s skipped", policy_id)
        return {"skipped": "no_runner"}
    with session_scope() as db:
        result = _policy_runner[0](db, policy_id)
    return result if isinstance(result, dict) else {"result": str(result) if result is not None else None}
