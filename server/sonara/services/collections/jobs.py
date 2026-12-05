"""Durable Collections jobs (``collection_jobs``): scans, catalog refreshes of one collection, completion previews,
completions, replication requests, reports, imports, exports and cleanups. Celery carries the job id (task
``collections.job``); the row is the source of truth (ARCHITECTURE §3.7).

Life of a job: :func:`create` (``queued``; an active job with the same ``job_key`` is returned instead, so asking
twice never runs twice) → a worker claims it (``running``, ``heartbeat_at``) and calls the handler registered for its
kind → ``completed`` with ``result``, ``failed`` with ``error``, or ``ready`` for a preview that waits for a person
to confirm it (until ``expires_at``). :func:`cancel` stops a job that hasn't finished. The scheduler's
:func:`reconcile` requeues jobs whose worker died and expires old previews.

Handlers are registered by the builder that owns the kind (:func:`handler`); a kind without one fails with
``not_supported``. A handler gets ``(db, job)``, may call :func:`heartbeat` and :func:`set_progress`, and returns the
result dict; it sets ``job.state = "ready"`` itself for previews. Jobs started by a Sonara Flow step keep the step's
``origin``; :func:`run` executes the handler inside it, so the events it causes carry it.
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import Collection, CollectionJob, User
from sonara.models.collections import JOB_ACTIVE, JOB_KINDS
from sonara.worker import dispatch

logger = logging.getLogger("sonara.collections.jobs")

STALE_AFTER = timedelta(minutes=10)
MAX_ATTEMPTS = 3
PREVIEW_TTL = timedelta(hours=24)
QUEUE = "default"
Handler = Callable[[Session, CollectionJob], dict[str, Any]]
# The partial unique index on ``job_key`` as literal SQL: with bound parameters, Postgres can't match the ON CONFLICT
# clause to the index once a pooled connection runs the statement as a prepared generic plan (psycopg prepares a
# query after five runs; the error then is "no unique or exclusion constraint matching the ON CONFLICT").
_ACTIVE_KEY = text(
    "job_key IS NOT NULL AND state IN (" + ", ".join(f"'{state}'" for state in JOB_ACTIVE) + ")"
)
_HANDLERS: dict[str, Handler] = {}


def handler(kind: str) -> Callable[[Handler], Handler]:
    """Register the function that runs jobs of ``kind`` (one per kind)."""
    if kind not in JOB_KINDS:
        raise ValueError(f"unknown collection job kind {kind!r}")

    def register(fn: Handler) -> Handler:
        _HANDLERS[kind] = fn
        return fn

    return register


# Who registers which kind: scan (requirements, B1), refresh (refresh, B2), reconcile (missing, B3), preview
# (preview, B3), complete (acquire, B3), replicate (storage, B4), report, cleanup_preview, cleanup (lifecycle, B5),
# import, export (portable, B5); watch_refresh, watch_preview, watch_report (services/watch/jobs.py, Phase 37).
def _load_handlers() -> None:
    """Import the modules that register handlers (each builder's module registers its kinds at import)."""
    from sonara.services.collections import (  # noqa: F401 - imported for their @handler registrations
        acquire,
        lifecycle,
        missing,
        portable,
        preview,
        refresh,
        requirements,
        storage,
    )
    from sonara.services.watch import jobs as watch_jobs  # noqa: F401 - Sonara Watch's kinds (Phase 37)


def create(db: Session, kind: str, *, collection: Collection | None, user: User | None,
           params: dict[str, Any] | None = None, job_key: str | None = None, origin: dict[str, Any] | None = None,
           expires_at: Any = None, enqueue: bool = True) -> tuple[CollectionJob, bool]:  # fmt: skip
    """A new queued job, or the active one with the same ``job_key``; returns (job, created). Sent to a worker after
    commit unless ``enqueue`` is false. ``origin`` defaults to the current Sonara Flow step's."""
    if kind not in JOB_KINDS:
        raise ValueError(f"unknown collection job kind {kind!r}")
    if origin is None:
        origin = flow_origin()
    values = {"id": uuid.uuid4(), "kind": kind, "collection_id": collection.id if collection else None,
              "created_by_id": user.id if user else None, "state": "queued", "job_key": job_key,
              "params": params or {}, "origin": origin, "expires_at": expires_at}  # fmt: skip
    stmt = insert(CollectionJob).values(**values)
    if job_key is not None:
        stmt = stmt.on_conflict_do_nothing(
            index_elements=[CollectionJob.job_key],
            index_where=_ACTIVE_KEY,
        )
    inserted = db.execute(stmt.returning(CollectionJob.id)).scalar()
    if inserted is None:
        existing = db.scalar(select(CollectionJob).where(CollectionJob.job_key == job_key,
                                                         CollectionJob.state.in_(JOB_ACTIVE)))  # fmt: skip
        if existing is None:  # it finished in between: try once more
            return create(db, kind, collection=collection, user=user, params=params, job_key=job_key,
                          origin=origin, expires_at=expires_at, enqueue=enqueue)  # fmt: skip
        return existing, False
    job = db.get(CollectionJob, inserted)
    assert job is not None
    if enqueue:
        dispatch.enqueue_after_commit(db, "collections.job", queue=QUEUE, job_id=str(job.id))
    return job, True


def get(db: Session, user: User, job_id: uuid.UUID) -> CollectionJob:
    """A job the user may see: one they started, or one of a collection they can see. 404 otherwise."""
    from sonara.services.collections import access

    job = db.get(CollectionJob, job_id)
    if job is None:
        raise NotFound("Job not found.")
    if job.created_by_id == user.id:
        return job
    if job.collection_id is not None:
        collection = db.get(Collection, job.collection_id)
        if collection is not None and access.access(db, user, collection) is not None:
            return job
    raise NotFound("Job not found.")


def cancel(db: Session, user: User, job: CollectionJob) -> CollectionJob:
    """Stop a job that hasn't finished (a running handler sees it at its next :func:`heartbeat`)."""
    from sonara.services.collections import access

    if job.created_by_id != user.id:
        collection = db.get(Collection, job.collection_id) if job.collection_id else None
        if collection is None or not access.can_manage(access.access(db, user, collection)):
            raise NotFound("Job not found.")
    if job.state not in JOB_ACTIVE:
        raise Conflict("This job has already finished.", details={"state": job.state})
    job.state, job.finished_at = "cancelled", utcnow()
    db.flush()
    return job


def heartbeat(db: Session, job: CollectionJob) -> bool:
    """Record that the worker is alive (committed at once) and say whether the job should go on (False when it was
    cancelled meanwhile)."""
    now = utcnow()
    db.execute(update(CollectionJob).where(CollectionJob.id == job.id, CollectionJob.state == "running")
               .values(heartbeat_at=now))  # fmt: skip
    db.commit()
    db.refresh(job, ["state"])
    return job.state == "running"


def set_progress(db: Session, job: CollectionJob, value: float, **result: Any) -> None:
    """Progress (0-1) and partial results, with a throttled ``collection.progress`` event."""
    job.progress = max(0.0, min(1.0, value))
    if result:
        job.result = {**(job.result or {}), **result}
    db.flush()
    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    if collection is not None:
        from sonara.services.collections import events

        events.progress(db, collection, str(job.id), {"job_id": str(job.id), "kind": job.kind,
                                                      "progress": job.progress})  # fmt: skip


def flow_origin() -> dict[str, Any] | None:
    """The current Sonara Flow step's origin, as ``collection_jobs.origin`` and ``download_jobs.origin`` keep it."""
    from sonara.services.flow.context import current_origin

    origin = current_origin.get()
    if origin is None:
        return None
    return {"execution_id": str(origin.execution_id), "workflow_id": str(origin.workflow_id),
            "correlation_id": str(origin.correlation_id), "depth": origin.depth,
            "ancestry": [str(a) for a in origin.ancestry], "test": origin.test}  # fmt: skip


@contextlib.contextmanager
def inside_origin(raw: dict[str, Any] | None) -> Iterator[None]:
    """Run inside a stored Flow origin (so events carry it and Flow's chain limits apply); a no-op without one."""
    from sonara.services.flow.context import Origin, current_origin

    if not raw:
        yield
        return
    try:
        origin = Origin(execution_id=uuid.UUID(str(raw["execution_id"])), workflow_id=uuid.UUID(str(raw["workflow_id"])),
                        correlation_id=uuid.UUID(str(raw["correlation_id"])), depth=int(raw.get("depth") or 0),
                        ancestry=tuple(uuid.UUID(str(a)) for a in raw.get("ancestry") or ()),
                        test=bool(raw.get("test")))  # fmt: skip
    except (KeyError, TypeError, ValueError):
        yield
        return
    token = current_origin.set(origin)
    try:
        yield
    finally:
        current_origin.reset(token)


def run(job_id: uuid.UUID, *, worker_id: str | None = None) -> str:
    """Celery entry point: claim the job, run its handler, record the outcome. Returns the final state."""
    from sonara.db.session import session_scope

    _load_handlers()
    with session_scope() as db:
        claimed = db.execute(
            update(CollectionJob)
            .where(CollectionJob.id == job_id, CollectionJob.state == "queued")
            .values(state="running", worker_id=worker_id, heartbeat_at=utcnow(), started_at=utcnow(),
                    attempts=CollectionJob.attempts + 1)
            .returning(CollectionJob.id)
        ).scalar()  # fmt: skip
        if claimed is None:
            return "skipped"
    with session_scope() as db:
        job = db.get(CollectionJob, job_id)
        assert job is not None
        fn = _HANDLERS.get(job.kind)
        try:
            if fn is None:
                from sonara.services.collections.base import not_built

                not_built(f"Collection {job.kind.replace('_', ' ')} jobs")
            with inside_origin(job.origin):
                result = fn(db, job)
        except SonaraError as exc:
            db.rollback()
            _finish(job_id, "failed", error=exc.message)
            return "failed"
        except Exception as exc:
            db.rollback()
            logger.exception("collection job failed", extra={"job_id": str(job_id), "kind": job.kind})
            _finish(job_id, "failed", error=f"{type(exc).__name__}: {exc}")
            raise
        wanted = job.state  # a preview handler sets "ready"
        with db.no_autoflush:
            stored = db.execute(select(CollectionJob.state).where(CollectionJob.id == job_id)).scalar()
        if stored == "cancelled":
            db.rollback()
            return "cancelled"
        state = "ready" if wanted == "ready" else "completed"
        job.state, job.result, job.progress = state, {**(job.result or {}), **(result or {})}, 1.0
        if state == "ready":
            job.expires_at = job.expires_at or utcnow() + PREVIEW_TTL
        else:
            job.finished_at = utcnow()
        return state


def _finish(job_id: uuid.UUID, state: str, *, error: str | None = None) -> None:
    from sonara.db.session import session_scope

    with session_scope() as db:
        db.execute(update(CollectionJob).where(CollectionJob.id == job_id, CollectionJob.state == "running")
                   .values(state=state, error=error, finished_at=utcnow()))  # fmt: skip


def reconcile(db: Session) -> int:
    """Scheduler tick: requeue running jobs whose worker stopped sending heartbeats (or fail them after
    :data:`MAX_ATTEMPTS`), and cancel previews nobody confirmed in time. Cheap when the table is empty."""
    now = utcnow()
    stale = list(db.scalars(select(CollectionJob).where(
        CollectionJob.state == "running", CollectionJob.heartbeat_at < now - STALE_AFTER).with_for_update(skip_locked=True)))  # fmt: skip
    for job in stale:
        if job.attempts >= MAX_ATTEMPTS:
            job.state, job.error, job.finished_at = "failed", "The worker stopped too many times.", now
            continue
        job.state, job.worker_id, job.heartbeat_at = "queued", None, now
        dispatch.enqueue_after_commit(db, "collections.job", queue=QUEUE, job_id=str(job.id))
    # queued jobs whose message was lost (heartbeat_at marks the last time one was sent again)
    lost = list(db.scalars(select(CollectionJob).where(
        CollectionJob.state == "queued", CollectionJob.created_at < now - STALE_AFTER,
        (CollectionJob.heartbeat_at.is_(None)) | (CollectionJob.heartbeat_at < now - STALE_AFTER),
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in lost:
        job.heartbeat_at = now
        dispatch.enqueue_after_commit(db, "collections.job", queue=QUEUE, job_id=str(job.id))
    expired = db.execute(update(CollectionJob).where(CollectionJob.state == "ready", CollectionJob.expires_at < now)
                         .values(state="cancelled", error="Not confirmed in time.", finished_at=now)
                         .returning(CollectionJob.id)).all()  # fmt: skip
    return len(stale) + len(lost) + len(expired)
