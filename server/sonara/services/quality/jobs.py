"""Durable Sonara Quality jobs (``quality_jobs``): analysis and verification passes, spectrograms, classification,
upgrade searches, upgrades, rollbacks, backups and their verification and cleanup, variant refreshes, previews and
reports. Celery carries the job id (task ``quality.job``); the row is the source of truth (ARCHITECTURE §3.7).

Life of a job: :func:`create` (``queued``; an active job with the same ``job_key`` is returned instead, so asking
twice never runs twice; :func:`~sonara.services.quality.base.track_key` serializes mutations of one track) → a worker
claims it (``running``, ``heartbeat_at``) and calls the handler registered for its kind → ``completed`` with
``result``, ``failed`` with ``error``, ``ready`` for a preview that waits for a person to confirm it (until
``expires_at``), or ``waiting`` (``waiting_for``: an approval, a backup location, room, the window, a budget, a
download) until :func:`wake` or ``next_attempt_at``. :func:`pause` stops a job at its next :func:`heartbeat`
(``pausing`` → ``paused``) and :func:`resume` queues it again; :func:`cancel` stops it for good. Handlers of
multi-step kinds (upgrade, rollback) record ``step`` and ``intent`` before each irreversible step (:func:`set_step`)
so a handler started again after a crash resumes or undoes.

The scheduler's :func:`reconcile` requeues jobs whose worker died (failing them after :data:`MAX_ATTEMPTS`), sends
again queued jobs whose message was lost, wakes waiting jobs whose ``next_attempt_at`` passed and expires previews.

Handlers are registered by the builder that owns the kind (:func:`handler`); a kind without one fails with
``not_supported``. A handler gets ``(db, job)``, may call :func:`heartbeat`, :func:`set_progress` and
:func:`set_step`, and returns the result dict; it sets ``job.state`` to ``ready``, ``waiting`` or ``paused`` itself
when it stops there. Jobs started by a Sonara Flow step keep the step's ``origin``; :func:`run` executes the handler
inside it, so the events it causes carry it (Flow's recursion protection applies).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import QualityJob, User
from sonara.models.quality import JOB_ACTIVE, JOB_KINDS, JOB_STEPS, JOB_WAITING_FOR
from sonara.services.collections.jobs import flow_origin, inside_origin
from sonara.worker import dispatch

logger = logging.getLogger("sonara.quality.jobs")

STALE_AFTER = timedelta(minutes=10)
MAX_ATTEMPTS = 3
PREVIEW_TTL = timedelta(hours=24)
TASK = "quality.job"
# Analysis work runs on the "analysis" queue (below playback); everything else on "default". Downloads an upgrade
# needs go through the acquisition engine (its own "acquisition" queue).
ANALYSIS_KINDS = frozenset({"analyze", "analyze_scan", "verify", "verify_scan", "spectrogram"})
Handler = Callable[[Session, QualityJob], dict[str, Any]]
_HANDLERS: dict[str, Handler] = {}
# What carries out a ``ready`` preview when a person confirms it (POST /quality/jobs/{id}/confirm), per kind:
# ``backup_cleanup`` (QL), ``optimize_preview`` (QS). Gets (db, user, job), returns the job doing the work.
Confirmer = Callable[[Session, User, QualityJob], QualityJob]
_CONFIRMERS: dict[str, Confirmer] = {}

# Which module registers which kind (imported by _load_handlers): analyze, analyze_scan, spectrogram (analysis,
# spectrogram: QA), verify, verify_scan (integrity: QA), classify (status: QP), search (candidates: QU), upgrade
# (upgrade: QL), rollback (rollback: QL), backup, backup_verify, backup_cleanup (backups: QL), variant_refresh,
# optimize_preview (variants, optimize: QS), report (digest: QC).
HANDLER_MODULES = ("analysis", "integrity", "spectrogram", "status", "candidates", "upgrade", "rollback", "backups",
                   "variants", "optimize", "digest")  # fmt: skip


def handler(kind: str) -> Callable[[Handler], Handler]:
    """Register the function that runs jobs of ``kind`` (one per kind)."""
    if kind not in JOB_KINDS:
        raise ValueError(f"unknown quality job kind {kind!r}")

    def register(fn: Handler) -> Handler:
        _HANDLERS[kind] = fn
        return fn

    return register


def confirmer(kind: str) -> Callable[[Confirmer], Confirmer]:
    """Register what confirms a ready preview of ``kind`` (one per kind)."""
    if kind not in JOB_KINDS:
        raise ValueError(f"unknown quality job kind {kind!r}")

    def register(fn: Confirmer) -> Confirmer:
        _CONFIRMERS[kind] = fn
        return fn

    return register


def confirm(db: Session, user: User, job: QualityJob) -> QualityJob:
    """Confirm a ``ready`` preview (``POST /quality/jobs/{id}/confirm``): the confirmer registered for its kind
    checks permissions and starts the work. 409 when it isn't ready (or expired), ``not_supported`` when its kind has
    no confirmer yet."""
    _can_control(user, job)
    if job.state != "ready" or (job.expires_at is not None and job.expires_at < utcnow()):
        raise Conflict("This preview can't be confirmed any more.", details={"state": job.state})
    _load_handlers()
    fn = _CONFIRMERS.get(job.kind)
    if fn is None:
        from sonara.services.quality.base import not_built

        not_built(f"Confirming quality {job.kind.replace('_', ' ')} previews")
    return fn(db, user, job)


def _load_handlers() -> None:
    """Import the modules that register handlers (each builder's module registers its kinds at import)."""
    import importlib

    for name in HANDLER_MODULES:
        importlib.import_module(f"sonara.services.quality.{name}")


# The partial unique index on ``job_key`` as a literal predicate: with bound parameters, Postgres can't match the ON
# CONFLICT clause to the index once a pooled connection's statement runs as a prepared generic plan (psycopg prepares a
# query after five executions; the error then is "no unique or exclusion constraint matching").
_ACTIVE_KEY = text(
    "job_key IS NOT NULL AND state IN (" + ", ".join(f"'{state}'" for state in JOB_ACTIVE) + ")"
)


def queue_for(kind: str) -> str:
    return "analysis" if kind in ANALYSIS_KINDS else "default"


def _enqueue(db: Session, job_id: uuid.UUID, kind: str) -> None:
    dispatch.enqueue_after_commit(db, TASK, queue=queue_for(kind), job_id=str(job_id))


def create(db: Session, kind: str, *, user: User | None, track_id: uuid.UUID | None = None,
           audio_file_id: uuid.UUID | None = None, candidate_id: uuid.UUID | None = None,
           params: dict[str, Any] | None = None, job_key: str | None = None, origin: dict[str, Any] | None = None,
           expires_at: datetime | None = None, enqueue: bool = True) -> tuple[QualityJob, bool]:  # fmt: skip
    """A new queued job, or the active one with the same ``job_key``; returns (job, created). Sent to a worker after
    commit unless ``enqueue`` is false. ``origin`` defaults to the current Sonara Flow step's."""
    if kind not in JOB_KINDS:
        raise ValueError(f"unknown quality job kind {kind!r}")
    if origin is None:
        origin = flow_origin()
    values = {"id": uuid.uuid4(), "kind": kind, "created_by_id": user.id if user else None, "state": "queued",
              "job_key": job_key, "track_id": track_id, "audio_file_id": audio_file_id, "candidate_id": candidate_id,
              "params": params or {}, "origin": origin, "expires_at": expires_at}  # fmt: skip
    stmt = insert(QualityJob).values(**values)
    if job_key is not None:
        stmt = stmt.on_conflict_do_nothing(
            index_elements=[QualityJob.job_key],
            index_where=_ACTIVE_KEY,
        )
    inserted = db.execute(stmt.returning(QualityJob.id)).scalar()
    if inserted is None:
        existing = active(db, job_key) if job_key is not None else None
        if existing is None:  # it finished in between: try once more
            return create(db, kind, user=user, track_id=track_id, audio_file_id=audio_file_id,
                          candidate_id=candidate_id, params=params, job_key=job_key, origin=origin,
                          expires_at=expires_at, enqueue=enqueue)  # fmt: skip
        return existing, False
    job = db.get(QualityJob, inserted)
    assert job is not None
    if enqueue:
        _enqueue(db, job.id, kind)
    return job, True


def active(db: Session, job_key: str) -> QualityJob | None:
    """The active job holding ``job_key`` (queued, running, pausing, paused, waiting or ready), if any."""
    return db.scalar(
        select(QualityJob).where(QualityJob.job_key == job_key, QualityJob.state.in_(JOB_ACTIVE))
    )


def can_see(user: User, job: QualityJob) -> bool:
    """A person sees the jobs they started; ``quality.manage`` sees every job."""
    return job.created_by_id == user.id or user.has_permission("quality.manage")


def get(db: Session, user: User, job_id: uuid.UUID) -> QualityJob:
    """A job the user may see (:func:`can_see`). 404 otherwise."""
    job = db.get(QualityJob, job_id)
    if job is None or not can_see(user, job):
        raise NotFound("Job not found.")
    return job


def list_jobs(db: Session, user: User, *, kind: str | None = None, state: str | None = None,
              track_id: uuid.UUID | None = None, active_only: bool = False, before: tuple[datetime, uuid.UUID] | None = None,
              limit: int = 50) -> list[QualityJob]:  # fmt: skip
    """Jobs the user may see, newest first (keyset pagination on ``(created_at, id)``)."""
    query = select(QualityJob)
    if not user.has_permission("quality.manage"):
        query = query.where(QualityJob.created_by_id == user.id)
    if kind is not None:
        query = query.where(QualityJob.kind == kind)
    if state is not None:
        query = query.where(QualityJob.state == state)
    if active_only:
        query = query.where(QualityJob.state.in_(JOB_ACTIVE))
    if track_id is not None:
        query = query.where(QualityJob.track_id == track_id)
    if before is not None:
        created, job_id = before
        query = query.where((QualityJob.created_at < created)
                            | ((QualityJob.created_at == created) & (QualityJob.id < job_id)))  # fmt: skip
    return list(db.scalars(query.order_by(QualityJob.created_at.desc(), QualityJob.id.desc()).limit(limit)))


def _can_control(user: User, job: QualityJob) -> None:
    if not can_see(user, job):
        raise NotFound("Job not found.")


def cancel(db: Session, user: User, job: QualityJob) -> QualityJob:
    """Stop a job that hasn't finished (a running handler sees it at its next :func:`heartbeat` and stops; a
    multi-step handler undoes what it started, from its ``intent``)."""
    _can_control(user, job)
    if job.state not in JOB_ACTIVE:
        raise Conflict("This job has already finished.", details={"state": job.state})
    job.state, job.finished_at = "cancelled", utcnow()
    db.flush()
    from sonara.services.quality import events

    events.job_changed(db, job)
    return job


def pause(db: Session, user: User, job: QualityJob) -> QualityJob:
    """Pause a queued, waiting or running job (a running one stops at its next :func:`heartbeat`: ``pausing``, then
    ``paused`` when its handler returns)."""
    _can_control(user, job)
    if job.state in ("queued", "waiting"):
        job.state = "paused"
    elif job.state == "running":
        job.state = "pausing"
    elif job.state not in ("pausing", "paused"):
        raise Conflict("Only queued, waiting or running jobs can be paused.", details={"state": job.state})
    db.flush()
    from sonara.services.quality import events

    events.job_changed(db, job)
    return job


def resume(db: Session, user: User, job: QualityJob) -> QualityJob:
    """Queue a paused job again (its handler continues from ``progress``, ``step`` and ``intent``)."""
    _can_control(user, job)
    if job.state != "paused":
        raise Conflict("Only paused jobs can be resumed.", details={"state": job.state})
    job.state, job.worker_id, job.heartbeat_at = "queued", None, None
    db.flush()
    _enqueue(db, job.id, job.kind)
    from sonara.services.quality import events

    events.job_changed(db, job)
    return job


def wake(db: Session, job: QualityJob) -> bool:
    """Queue a waiting job again now (its approval arrived, a backup location was configured…). False when it
    wasn't waiting."""
    if job.state != "waiting":
        return False
    job.state, job.waiting_for, job.next_attempt_at, job.worker_id = "queued", None, None, None
    db.flush()
    _enqueue(db, job.id, job.kind)
    return True


def wait(db: Session, job: QualityJob, waiting_for: str, *, retry_at: datetime | None = None,
         detail: str | None = None) -> None:  # fmt: skip
    """Called by a handler: park the job ``waiting`` for something (``JOB_WAITING_FOR``); :func:`reconcile` queues it
    again at ``retry_at`` (None: only :func:`wake` does). The handler returns right after."""
    if waiting_for not in JOB_WAITING_FOR:
        raise ValueError(f"unknown waiting reason {waiting_for!r}")
    job.state, job.waiting_for, job.next_attempt_at = "waiting", waiting_for, retry_at
    if detail is not None:
        job.result = {**(job.result or {}), "waiting_detail": detail}
    db.flush()


def heartbeat(db: Session, job: QualityJob) -> bool:
    """Record that the worker is alive (committed at once) and say whether the job should go on (False when it was
    cancelled or paused meanwhile: the handler stops, keeping ``progress``/``intent`` for a resume)."""
    db.execute(update(QualityJob).where(QualityJob.id == job.id, QualityJob.state == "running")
               .values(heartbeat_at=utcnow()))  # fmt: skip
    db.commit()
    db.refresh(job, ["state"])
    return job.state == "running"


def set_progress(db: Session, job: QualityJob, value: float, **result: Any) -> None:
    """Progress (0-1) and partial results, with a throttled ``quality.progress`` real-time snapshot."""
    job.progress = max(0.0, min(1.0, value))
    if result:
        job.result = {**(job.result or {}), **result}
    db.flush()
    from sonara.services.quality import events

    events.progress(db, job)


def set_step(db: Session, job: QualityJob, step: str, **intent: Any) -> None:
    """Record the step a multi-step job enters and what reconcile must know to resume or undo it (merged into
    ``intent``), committed at once: write it *before* the irreversible part of the step."""
    if step not in JOB_STEPS:
        raise ValueError(f"unknown quality job step {step!r}")
    job.step = step
    if intent:
        job.intent = {**(job.intent or {}), **{k: (str(v) if isinstance(v, uuid.UUID) else v)
                                                for k, v in intent.items()}}  # fmt: skip
    db.flush()
    db.commit()
    from sonara.services.quality import events

    events.job_changed(db, job)


def run(job_id: uuid.UUID, *, worker_id: str | None = None) -> str:
    """Celery entry point: claim the job, run its handler, record the outcome. Returns the final state."""
    from sonara.db.session import session_scope

    _load_handlers()
    with session_scope() as db:
        claimed = db.execute(
            update(QualityJob)
            .where(QualityJob.id == job_id, QualityJob.state == "queued")
            .values(state="running", worker_id=worker_id, heartbeat_at=utcnow(),
                    started_at=func.coalesce(QualityJob.started_at, utcnow()), attempts=QualityJob.attempts + 1)
            .returning(QualityJob.id)
        ).scalar()  # fmt: skip
        if claimed is None:
            return "skipped"
        job_row = db.get(QualityJob, job_id)
        if job_row is not None:
            from sonara.services.quality import events

            events.job_changed(db, job_row)
    with session_scope() as db:
        job = db.get(QualityJob, job_id)
        assert job is not None
        fn = _HANDLERS.get(job.kind)
        try:
            if fn is None:
                from sonara.services.quality.base import not_built

                not_built(f"Quality {job.kind.replace('_', ' ')} jobs")
            with inside_origin(job.origin):
                result = fn(db, job)
        except SonaraError as exc:
            db.rollback()
            _finish(job_id, "failed", error=exc.message)
            return "failed"
        except Exception as exc:
            db.rollback()
            logger.exception("quality job failed", extra={"job_id": str(job_id), "kind": job.kind})
            _finish(job_id, "failed", error=f"{type(exc).__name__}: {exc}")
            raise
        wanted = job.state  # a handler may stop at "ready", "waiting" or "paused"
        with db.no_autoflush:
            stored = db.execute(select(QualityJob.state).where(QualityJob.id == job_id)).scalar()
        if stored == "cancelled":
            db.rollback()
            return "cancelled"
        job.result = {**(job.result or {}), **(result or {})}
        if stored == "pausing" or wanted == "paused":
            state = "paused"
        elif wanted in ("ready", "waiting"):
            state = wanted
        else:
            state = "completed"
        job.state = state
        if state == "ready":
            job.expires_at = job.expires_at or utcnow() + PREVIEW_TTL
            job.progress = 1.0
        elif state == "completed":
            job.progress, job.finished_at = 1.0, utcnow()
        db.flush()
        from sonara.services.quality import events

        events.job_changed(db, job)
        return state


def _finish(job_id: uuid.UUID, state: str, *, error: str | None = None) -> None:
    from sonara.db.session import session_scope

    with session_scope() as db:
        db.execute(update(QualityJob).where(QualityJob.id == job_id, QualityJob.state.in_(("running", "pausing")))
                   .values(state=state, error=error, finished_at=utcnow()))  # fmt: skip
        job = db.get(QualityJob, job_id)
        if job is not None:
            from sonara.services.quality import events

            events.job_changed(db, job)


def reconcile(db: Session) -> int:
    """Scheduler tick: requeue running jobs whose worker stopped sending heartbeats (or fail them after
    :data:`MAX_ATTEMPTS`), pause pausing ones whose worker died, send lost queued jobs again, queue waiting jobs whose
    ``next_attempt_at`` passed and cancel previews nobody confirmed in time. Cheap when the table is empty."""
    now = utcnow()
    stale = list(db.scalars(select(QualityJob).where(
        QualityJob.state.in_(("running", "pausing")), QualityJob.heartbeat_at < now - STALE_AFTER,
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in stale:
        if job.state == "pausing":
            job.state, job.worker_id = "paused", None
            continue
        if job.attempts >= MAX_ATTEMPTS:
            job.state, job.error, job.finished_at = "failed", "The worker stopped too many times.", now
            continue
        job.state, job.worker_id, job.heartbeat_at = "queued", None, now
        _enqueue(db, job.id, job.kind)
    # queued jobs whose message was lost (heartbeat_at marks the last time one was sent again)
    lost = list(db.scalars(select(QualityJob).where(
        QualityJob.state == "queued", QualityJob.created_at < now - STALE_AFTER,
        (QualityJob.heartbeat_at.is_(None)) | (QualityJob.heartbeat_at < now - STALE_AFTER),
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in lost:
        job.heartbeat_at = now
        _enqueue(db, job.id, job.kind)
    due = list(db.scalars(select(QualityJob).where(
        QualityJob.state == "waiting", QualityJob.next_attempt_at.isnot(None), QualityJob.next_attempt_at <= now,
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in due:
        job.state, job.waiting_for, job.next_attempt_at, job.heartbeat_at = "queued", None, None, now
        _enqueue(db, job.id, job.kind)
    expired = db.execute(update(QualityJob).where(QualityJob.state == "ready", QualityJob.expires_at < now)
                         .values(state="cancelled", error="Not confirmed in time.", finished_at=now)
                         .returning(QualityJob.id)).all()  # fmt: skip
    return len(stale) + len(lost) + len(due) + len(expired)


__all__ = [
    "ANALYSIS_KINDS",
    "HANDLER_MODULES",
    "MAX_ATTEMPTS",
    "PREVIEW_TTL",
    "STALE_AFTER",
    "TASK",
    "active",
    "can_see",
    "cancel",
    "confirm",
    "confirmer",
    "create",
    "get",
    "handler",
    "heartbeat",
    "list_jobs",
    "pause",
    "queue_for",
    "reconcile",
    "resume",
    "run",
    "set_progress",
    "set_step",
    "wait",
    "wake",
]
