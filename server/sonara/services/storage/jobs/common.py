"""The durable job machinery migrations and replication share.

A job is a row (``storage_migration_jobs`` / ``storage_replication_jobs``) with item rows (``storage_job_items``).
States: ``estimating`` → ``ready`` (or ``scheduled`` with ``schedule_at``) → ``running`` → ``completed``,
``completed_with_errors`` or ``failed``; ``pausing`` → ``paused`` (after the item in progress); ``cancelled``;
migrations also ``rolling_back`` → ``rolled_back``.

Workers claim a job with a conditional update (``worker_id``, ``heartbeat_at``), keep a heartbeat (also during a long
copy), and process pending items one at a time, each with up to :data:`MAX_ITEM_ATTEMPTS` attempts and a growing
pause between them. A destination that becomes unavailable or full pauses the job (the item goes back to pending) and
tells administrators, instead of failing every remaining item. :func:`reconcile` (scheduler loop and
``storage.jobs``) gives jobs of dead workers to another worker and resends lost messages.

The background transfer manager (``services.storage.background``, Phase 34) adds: items run inside
``background.transfer("replication"|"migration")`` (bandwidth limits); a job waits for a slot when its kind's
``max_jobs`` are running (checked when a worker claims it); and a job pauses before its next item while its kind
is paused, outside its transfer window or while remote streams are active, resuming by itself
(``background.resume_waiting``). Waiting jobs carry an ``error`` starting with ``background.WAIT_PREFIX``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import PurePosixPath
from typing import Any, Literal, cast

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    Artist,
    MediaAssetLocation,
    StorageJobItem,
    StorageLocation,
    StorageMigrationJob,
    StorageReplicationJob,
    Track,
    TrackArtist,
    User,
)
from sonara.services import audit
from sonara.services.storage.background import BackgroundBusy
from sonara.services.storage.base import (
    ChecksumMismatch,
    ObjectNotFound,
    ProviderUnavailable,
    QuotaExceeded,
    StorageAdapter,
    StorageError,
)

logger = logging.getLogger("sonara.storage.jobs")

JobModel = StorageMigrationJob | StorageReplicationJob
STALE_AFTER = timedelta(minutes=5)
LOST_MESSAGE_AFTER = timedelta(minutes=2)
ESTIMATE_STALE_AFTER = timedelta(minutes=15)
HEARTBEAT_EVERY_S = 30.0
MAX_ITEM_ATTEMPTS = 3
RETRY_BASE_S = 2.0  # tests set 0
RETRY_MAX_S = 30.0
RUN_BUDGET_S = 1800.0  # a worker task hands a long job on to a new task after this long
ACTIVE_STATES = ("estimating", "ready", "scheduled", "running", "pausing", "paused", "rolling_back")
WORKING_STATES = ("running", "pausing", "rolling_back")
FINISHED_STATES = ("completed", "completed_with_errors", "failed", "cancelled", "rolled_back")
IN_PROGRESS_ITEMS = ("copying", "verifying", "switching")


@dataclass(frozen=True)
class JobKind:
    name: Literal["migration", "replication"]
    model: Any  # StorageMigrationJob or StorageReplicationJob (mypy can't follow a union of classes here)
    run_task: str
    estimate_task: str

    @property
    def item_fk(self) -> Any:
        return (
            StorageJobItem.migration_job_id if self.name == "migration" else StorageJobItem.replication_job_id
        )


MIGRATION = JobKind("migration", StorageMigrationJob, "storage.migration_run", "storage.job_estimate")
REPLICATION = JobKind("replication", StorageReplicationJob, "storage.replication_run", "storage.job_estimate")
KINDS = {"migration": MIGRATION, "replication": REPLICATION}


def kind_of(job: JobModel) -> JobKind:
    return MIGRATION if isinstance(job, StorageMigrationJob) else REPLICATION


class ItemSkipped(Exception):
    """The item doesn't need doing (or can't be done as planned, e.g. the file moved meanwhile)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class PauseJob(Exception):
    """Stop the whole job (the destination is unavailable or full); the item goes back to pending."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def worker_name() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"[:128]


# --- lookups and briefs -------------------------------------------------------------------------------------------


def get_job(db: Session, kind: JobKind, job_id: uuid.UUID) -> JobModel:
    job = db.get(kind.model, job_id)
    if job is None:
        raise NotFound(f"Storage {kind.name} not found.")
    return cast(JobModel, job)


def location_brief(location: StorageLocation | None) -> dict[str, Any] | None:
    if location is None:
        return None
    return {"id": str(location.id), "name": location.name}


def track_briefs(db: Session, track_ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, dict[str, Any]]:
    """``{id, title, artists}`` of tracks, in two queries."""
    ids = list(dict.fromkeys(t for t in track_ids if t is not None))
    if not ids:
        return {}
    out: dict[uuid.UUID, dict[str, Any]] = {
        tid: {"id": str(tid), "title": title, "artists": []}
        for tid, title in db.execute(select(Track.id, Track.title).where(Track.id.in_(ids)))
    }
    rows = db.execute(select(TrackArtist.track_id, Artist.name).join(Artist, Artist.id == TrackArtist.artist_id)
                      .where(TrackArtist.track_id.in_(ids), TrackArtist.role.in_(("primary", "featured")))
                      .order_by(TrackArtist.track_id, TrackArtist.role, TrackArtist.position))  # fmt: skip
    for tid, name in rows:
        if tid in out:
            out[tid]["artists"].append(name)
    return out


def size_text(size: int | None) -> str:
    value = float(size or 0)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} bytes" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


# --- keys and copies ----------------------------------------------------------------------------------------------


def numbered_key(key: str, counter: int) -> str:
    path = PurePosixPath(key)
    suffix = path.suffix if "/" not in path.suffix else ""
    stem = key[: len(key) - len(suffix)] if suffix else key
    return f"{stem} ({counter}){suffix}"


def free_key(adapter: StorageAdapter, wanted: str) -> str:
    """``wanted``, or ``name (2).ext``, ``name (3).ext``… : the first key nothing is stored under."""
    candidate = wanted
    for counter in range(2, 102):
        try:
            adapter.head(candidate)
        except ObjectNotFound:
            return candidate
        candidate = numbered_key(wanted, counter)
    raise Conflict("No free name was found for this file on the destination.")


def protection_holds(row: MediaAssetLocation | None) -> bool:
    """Phase 36: whether a copy is protected right now (``protected`` and before its ``retain_until``; null keeps it
    indefinitely). Sonara Quality sets it on backup copies; copy deletion, migration and replication pruning leave such
    copies alone. Enforced by Sonara, not by a provider object lock."""
    if row is None or not row.protected or row.state == "deleted":
        return False
    return row.retain_until is None or row.retain_until > utcnow()


def is_backup_copy(row: MediaAssetLocation | None) -> bool:
    """Phase 36: a copy holding a Sonara Quality backup (role ``backup``) that isn't deleted: replication and
    migration never reuse, replace or promote it."""
    return row is not None and row.role == "backup" and row.state != "deleted"


def copy_row(
    db: Session, asset_type: str, asset_id: uuid.UUID, location_id: uuid.UUID
) -> MediaAssetLocation | None:
    return db.scalar(select(MediaAssetLocation).where(MediaAssetLocation.asset_type == asset_type,
                                                      MediaAssetLocation.asset_id == asset_id,
                                                      MediaAssetLocation.location_id == location_id))  # fmt: skip


def upsert_copy(db: Session, asset_type: str, asset_id: uuid.UUID, location_id: uuid.UUID, **values: Any
                ) -> MediaAssetLocation:  # fmt: skip
    """The copy row of an asset on a location, created or updated (a location holds one copy of an asset). A stale
    row of another asset under the same key (its object is gone) is retired first."""
    key = values.get("object_key")
    if key is not None:
        for stale in db.scalars(select(MediaAssetLocation).where(
                MediaAssetLocation.location_id == location_id, MediaAssetLocation.object_key == key,
                MediaAssetLocation.state != "deleted",
                (MediaAssetLocation.asset_type != asset_type) | (MediaAssetLocation.asset_id != asset_id))):  # fmt: skip
            stale.state = "deleted"
        db.flush()
    row = copy_row(db, asset_type, asset_id, location_id)
    if row is None:
        row = MediaAssetLocation(asset_type=asset_type, asset_id=asset_id, location_id=location_id, **values)
        db.add(row)
    else:
        for name, value in values.items():
            setattr(row, name, value)
    db.flush()
    return row


# --- notifications ------------------------------------------------------------------------------------------------


def notify_admins(db: Session, title: str, body: str, *, data: dict[str, Any], group_key: str) -> None:
    from sonara.services import notifications

    try:
        notifications.notify_permission(
            db, "storage.manage", "system", title, body, data=data, group_key=group_key
        )
    except Exception:
        logger.warning("storage notification not sent", exc_info=True)


# --- transitions --------------------------------------------------------------------------------------------------


def _enqueue_run(db: Session, job: JobModel) -> None:
    from sonara.worker import dispatch

    task = "storage.migration_rollback" if job.state == "rolling_back" else kind_of(job).run_task
    dispatch.enqueue_after_commit(db, task, queue="default", job_id=str(job.id))


def enqueue_estimate(db: Session, job: JobModel) -> None:
    from sonara.worker import dispatch

    dispatch.enqueue_after_commit(db, "storage.job_estimate", queue="default", kind=kind_of(job).name,
                                  job_id=str(job.id))  # fmt: skip


def _audit(db: Session, job: JobModel, verb: str, actor: User | None, ip: str | None, **details: Any) -> None:
    kind = kind_of(job)
    audit.record(db, f"storage.{kind.name}.{verb}", actor=actor, target_type=f"storage_{kind.name}",
                 target_id=job.id, ip_address=ip, details={"name": job.name, **details})  # fmt: skip


def check_destination(db: Session, job: JobModel) -> StorageLocation:
    location = db.get(StorageLocation, job.destination_location_id) if job.destination_location_id else None
    if location is None:
        raise Conflict("The destination location was deleted.")
    if not location.enabled:
        raise Conflict(f"The destination “{location.name}” is disabled. Enable it first.")
    if location.mode != "read_write":
        raise Conflict(f"The destination “{location.name}” is read-only.")
    return location


def start(db: Session, job: JobModel, *, actor: User | None, ip: str | None = None) -> JobModel:
    """Start a ready or scheduled job now."""
    if job.state not in ("ready", "scheduled"):
        raise Conflict(f"This job can't be started while it's {job.state.replace('_', ' ')}.")
    check_destination(db, job)
    destination = (job.estimate or {}).get("destination") or {}
    if destination.get("ok") is False:
        problems = (
            "; ".join((job.estimate or {}).get("problems") or []) or "The destination doesn't have room."
        )
        raise Conflict(
            f"The job can't start: {problems}", details={"problems": (job.estimate or {}).get("problems")}
        )
    job.state, job.worker_id, job.heartbeat_at, job.error = "running", None, None, None
    db.flush()
    _audit(db, job, "start", actor, ip)
    _enqueue_run(db, job)
    return job


def pause(db: Session, job: JobModel, *, actor: User | None, ip: str | None = None) -> JobModel:
    """Pause after the item in progress (at once when no worker has it)."""
    if job.state == "running":
        job.state = "pausing" if job.worker_id else "paused"
    elif job.state == "scheduled":
        job.state = "paused"
    elif job.state not in ("pausing", "paused"):
        raise Conflict(f"This job can't be paused while it's {job.state.replace('_', ' ')}.")
    db.flush()
    _audit(db, job, "pause", actor, ip)
    return job


def resume(db: Session, job: JobModel, *, actor: User | None, ip: str | None = None) -> JobModel:
    """Continue a paused job with its remaining items; a finished job with failed items tries those again."""
    kind = kind_of(job)
    if job.state in ("failed", "completed_with_errors"):
        failed = int(db.scalar(select(func.count()).select_from(StorageJobItem)
                               .where(kind.item_fk == job.id, StorageJobItem.state == "failed")) or 0)  # fmt: skip
        if not failed:
            raise Conflict("This job has no failed files to try again.")
        db.execute(update(StorageJobItem).where(kind.item_fk == job.id, StorageJobItem.state == "failed")
                   .values(state="pending", attempts=0, error=None, finished_at=None))  # fmt: skip
        job.items_failed = max(0, job.items_failed - failed)
        job.finished_at = None
    elif job.state != "paused":
        raise Conflict(f"This job can't be resumed while it's {job.state.replace('_', ' ')}.")
    check_destination(db, job)
    job.state, job.worker_id, job.heartbeat_at, job.error = "running", None, None, None
    db.flush()
    _audit(db, job, "resume", actor, ip)
    _enqueue_run(db, job)
    return job


def cancel(db: Session, job: JobModel, *, actor: User | None, ip: str | None = None) -> JobModel:
    """Stop a job; files not done yet are skipped. Done files stay where they are (a migration can be rolled back)."""
    kind = kind_of(job)
    if job.state not in ("estimating", "ready", "scheduled", "running", "pausing", "paused"):
        raise Conflict(f"This job can't be cancelled while it's {job.state.replace('_', ' ')}.")
    skipped = db.execute(update(StorageJobItem).where(kind.item_fk == job.id, StorageJobItem.state == "pending")
                         .values(state="skipped", error="Cancelled.", finished_at=utcnow())).rowcount  # type: ignore[attr-defined]  # fmt: skip
    job.items_skipped += int(skipped or 0)
    job.state, job.finished_at = "cancelled", utcnow()
    db.flush()
    _audit(db, job, "cancel", actor, ip, skipped=int(skipped or 0))
    return job


# --- the worker ---------------------------------------------------------------------------------------------------


def claim(db: Session, kind: JobKind, job_id: uuid.UUID, worker: str, *, state: str = "running") -> bool:
    model = kind.model
    now = utcnow()
    claimed = db.execute(update(model).where(
        model.id == job_id, model.state == state,
        or_(model.worker_id.is_(None), model.worker_id == worker, model.heartbeat_at.is_(None),
            model.heartbeat_at < now - STALE_AFTER))
        .values(worker_id=worker, heartbeat_at=now, started_at=func.coalesce(model.started_at, now))
        .returning(model.id)).first()  # fmt: skip
    if claimed is not None:
        from sonara.services.storage import background

        # a note that it waited for a slot is over once a worker has it
        db.execute(update(model).where(model.id == job_id, model.error.startswith(background.WAIT_PREFIX))
                   .values(error=None))  # fmt: skip
        # items a dead worker left half done go back to pending (nothing was switched for them: a switch commits
        # with the item's "done")
        db.execute(update(StorageJobItem).where(kind.item_fk == job_id, StorageJobItem.state.in_(IN_PROGRESS_ITEMS))
                   .values(state="pending"))  # fmt: skip
    return claimed is not None


class Heartbeat:
    """Keeps a claimed job's heartbeat fresh while one long item runs (a thread with its own sessions)."""

    def __init__(self, kind: JobKind, job_id: uuid.UUID, worker: str) -> None:
        self.kind, self.job_id, self.worker = kind, job_id, worker
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="storage-job-heartbeat", daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(HEARTBEAT_EVERY_S):
            try:
                with session_scope() as db:
                    model = self.kind.model
                    db.execute(update(model).where(model.id == self.job_id, model.worker_id == self.worker)
                               .values(heartbeat_at=utcnow()))  # fmt: skip
            except Exception:
                logger.debug("storage job heartbeat failed", exc_info=True)

    def __enter__(self) -> Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()


ProcessItem = Callable[[Session, Any, StorageJobItem], int]


def run(kind: JobKind, job_id: uuid.UUID, process: ProcessItem, *, worker_id: str | None = None,
        state: str = "running", on_empty: Callable[[Session, Any], None] | None = None) -> str:  # fmt: skip
    """Claim a job and process its pending items until none are left, the job is paused or cancelled, or another
    worker took it over. ``process(db, job, item)`` does one item and returns its bytes."""
    from sonara.services.storage import background

    worker = worker_id or worker_name()
    with session_scope() as db:
        if state == "running":
            waiting = background.job_slot(db, kind.model, job_id)
            if waiting is not None:
                # stays queued: woken when a job of its kind finishes, or resent by reconcile
                db.execute(update(kind.model).where(kind.model.id == job_id, kind.model.state == "running",
                                                    kind.model.worker_id.is_(None))
                           .values(error=waiting[:2000], updated_at=utcnow()))  # fmt: skip
                return "waiting"
        if not claim(db, kind, job_id, worker, state=state):
            return "skipped"
    started = time.monotonic()
    while True:
        with session_scope() as db:
            job = db.scalar(select(kind.model).where(kind.model.id == job_id).with_for_update())
            if job is None:
                return "gone"
            if job.state != state or job.worker_id != worker:
                if job.state == "pausing" and job.worker_id == worker:
                    job.state, job.worker_id = "paused", None
                return str(job.state)
            if time.monotonic() - started > RUN_BUDGET_S:
                # give the worker slot back now and then (long jobs continue in a new task, well within time limits)
                job.worker_id, job.heartbeat_at = None, None
                _enqueue_run(db, job)
                return "continued"
            job.heartbeat_at = utcnow()
            item = db.scalar(select(StorageJobItem).where(kind.item_fk == job_id, StorageJobItem.state == "pending")
                             .order_by(StorageJobItem.id).limit(1))  # fmt: skip
            if item is None:
                finish(db, job)
                return str(job.state)
            item_id = item.id
        with Heartbeat(kind, job_id, worker), background.transfer(kind.name):
            outcome = run_item(kind, job_id, item_id, process)
        if outcome == "paused":
            return "paused"


def _backoff(attempt: int) -> float:
    return float(min(RETRY_MAX_S, RETRY_BASE_S * float(2 ** max(0, attempt - 1))))


def run_item(kind: JobKind, job_id: uuid.UUID, item_id: uuid.UUID, process: ProcessItem) -> str:
    """One item with retries. Returns ``done``, ``skipped``, ``failed`` or ``paused``."""
    destination_id: uuid.UUID | None = None
    for attempt in range(1, MAX_ITEM_ATTEMPTS + 1):
        try:
            with session_scope() as db:
                job = db.get(kind.model, job_id)
                item = db.get(StorageJobItem, item_id)
                if job is None or item is None:
                    return "skipped"
                destination_id = job.destination_location_id
                restricted = _restricted(db, job, item)
                if restricted is not None:
                    raise PauseJob(restricted)
                item.state, item.attempts, item.error = "copying", item.attempts + 1, None
                item.started_at = item.started_at or utcnow()
                db.commit()
                size = int(process(db, job, item) or 0)
                item.state, item.finished_at, item.error = "done", utcnow(), item.error
                db.execute(update(kind.model).where(kind.model.id == job_id)
                           .values(items_done=kind.model.items_done + 1, bytes_done=kind.model.bytes_done + size))  # fmt: skip
            return "done"
        except ItemSkipped as exc:
            _end_item(kind, job_id, item_id, "skipped", exc.message)
            return "skipped"
        except BackgroundBusy as exc:
            from sonara.services.storage import background

            _pause_for(kind, job_id, item_id, f"{background.WAIT_PREFIX}{exc.message}", attempt_back=True)
            return "paused"
        except PauseJob as exc:
            _pause_for(kind, job_id, item_id, exc.message)
            return "paused"
        except QuotaExceeded as exc:
            if exc.location_id is not None and exc.location_id == destination_id:
                _pause_for(kind, job_id, item_id, f"The destination is full: {exc.message}")
                return "paused"
            _end_item(kind, job_id, item_id, "failed", exc.message)
            return "failed"
        except (ProviderUnavailable, ChecksumMismatch) as exc:
            if attempt < MAX_ITEM_ATTEMPTS:
                time.sleep(_backoff(attempt))
                continue
            if (
                isinstance(exc, ProviderUnavailable)
                and exc.location_id is not None
                and exc.location_id == destination_id
            ):
                _pause_for(kind, job_id, item_id, f"The destination is unavailable: {exc.message}")
                return "paused"
            _end_item(kind, job_id, item_id, "failed", exc.message)
            return "failed"
        except StorageError as exc:
            _end_item(kind, job_id, item_id, "failed", exc.message)
            return "failed"
        except Conflict as exc:
            _end_item(kind, job_id, item_id, "failed", exc.message)
            return "failed"
        except Exception as exc:
            logger.exception(
                "storage job item failed", extra={"job_id": str(job_id), "item_id": str(item_id)}
            )
            _end_item(kind, job_id, item_id, "failed", f"Unexpected error ({type(exc).__name__}).")
            return "failed"
    return "failed"  # pragma: no cover - the loop always returns


def _end_item(kind: JobKind, job_id: uuid.UUID, item_id: uuid.UUID, state: str, message: str) -> None:
    with session_scope() as db:
        item = db.get(StorageJobItem, item_id)
        if item is None:
            return
        item.state, item.error, item.finished_at = state, message[:2000], utcnow()
        column = "items_failed" if state == "failed" else "items_skipped"
        db.execute(update(kind.model).where(kind.model.id == job_id)
                   .values({column: getattr(kind.model, column) + 1}))  # fmt: skip


RESTRICTED_PREFIX = "Waiting while background work on "


def _restricted(db: Session, job: JobModel, item: StorageJobItem) -> str | None:
    """Why the next item must wait: background work on its source or destination is restricted by a cost or traffic
    limit (``costs.background_allowed``), or the background transfer manager holds the job's kind back (a pause, its
    transfer window, remote streams). The job pauses and resumes by itself once that's over."""
    from sonara.services.storage import background, costs

    purpose = "replication" if isinstance(job, StorageReplicationJob) else "migration"
    for location_id in (job.destination_location_id, item.source_location_id):
        location = db.get(StorageLocation, location_id) if location_id else None
        reason = (
            costs.background_block_reason(db, location, purpose=purpose) if location is not None else None
        )
        if location is not None and reason is not None:
            return f"{RESTRICTED_PREFIX}“{location.name}” is restricted ({reason.rstrip('.')})."
    return background.blocked_reason(db, kind_of(job).name)


def resume_restricted(db: Session, location_id: uuid.UUID) -> int:
    """Resume jobs that paused only because background work on ``location_id`` was restricted (``storage.costs``
    calls this when it lifts a restriction). Returns how many were resumed."""
    resumed = 0
    for kind in KINDS.values():
        for job in db.scalars(select(kind.model).where(kind.model.state == "paused",
                                                       kind.model.error.startswith(RESTRICTED_PREFIX))):  # fmt: skip
            try:
                resume(db, job, actor=None)
                resumed += 1
            except Conflict:
                continue
    return resumed


def _pause_for(kind: JobKind, job_id: uuid.UUID, item_id: uuid.UUID, message: str, *,
               attempt_back: bool = False) -> None:  # fmt: skip
    from sonara.services.storage import background

    with session_scope() as db:
        item = db.get(StorageJobItem, item_id)
        if item is not None:
            item.state, item.error = "pending", message[:2000]
            if attempt_back:  # waiting for a slot isn't a failed attempt
                item.attempts = max(0, item.attempts - 1)
        job = db.get(kind.model, job_id)
        if job is None:
            return
        job.state, job.worker_id, job.error = "paused", None, message[:2000]
        if message.startswith(background.WAIT_PREFIX):
            _wake_waiting(db, kind)
            return  # an expected wait (a window, a pause, remote streams): no notification
        then = ("It resumes by itself when the limit is lifted." if message.startswith(RESTRICTED_PREFIX)
                else "Resume it when the destination is back.")  # fmt: skip
        notify_admins(db, f"Storage {kind.name} paused", f"“{job.name or kind.name}” was paused. {message} {then}",
                      data={"job_id": str(job.id), "kind": kind.name}, group_key=f"storage-job:{job.id}")  # fmt: skip


@contextlib.contextmanager
def _flow_origin(job: JobModel) -> Iterator[None]:
    """Run inside the Flow origin of the step that started ``job`` (``job.origin``), so the events it causes carry it
    and Flow's chain and depth limits apply to the workflows they start."""
    from sonara.services.flow.context import Origin, current_origin

    raw = getattr(job, "origin", None) or None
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


def finish(db: Session, job: JobModel) -> None:
    """No items left: the job's final state, its event and the administrators' notification (row locked)."""
    kind = kind_of(job)
    if job.state == "rolling_back":
        job.state = "rolled_back"
    elif job.items_failed and not job.items_done:
        job.state = "failed"
    elif job.items_failed:
        job.state = "completed_with_errors"
    else:
        job.state = "completed"
    job.finished_at, job.worker_id = utcnow(), None
    destination = (
        db.get(StorageLocation, job.destination_location_id) if job.destination_location_id else None
    )
    name = job.name or ("Migration" if kind.name == "migration" else "Replication")
    _tell_sonara_migration(db, job, kind.name)
    if job.state == "rolled_back":
        if not _for_sonara_migration(job, kind.name):  # that migration's own notification covers it
            notify_admins(db, "Migration rolled back", f"“{name}”: files were put back where they were.",
                          data={"job_id": str(job.id), "kind": kind.name}, group_key=f"storage-job:{job.id}")  # fmt: skip
        return
    counts = {"items_done": job.items_done, "items_failed": job.items_failed, "bytes": job.bytes_done}
    where = location_brief(destination)
    with _flow_origin(job):
        _announce(db, job, kind.name, name, where, counts)
        _collections_after(db, job, kind.name)
    _wake_waiting(db, kind, exclude=job.id)
    _next_batch(db, job)


def _for_sonara_migration(job: JobModel, kind: str) -> bool:
    """A storage migration a Sonara Migration job started (``origin.migration_job_id``, Phase 38). Its hook events
    stay; Storage's own "Migration finished"/"rolled back" notifications don't: the migration's own notification
    covers the whole job (one per storage job would repeat it)."""
    origin = getattr(job, "origin", None)
    return kind == "migration" and isinstance(origin, dict) and bool(origin.get("migration_job_id"))


def _tell_sonara_migration(db: Session, job: JobModel, kind: str) -> None:
    """A storage migration a Sonara Migration job started (``origin.migration_job_id``) finished: wake that job, and
    after a rollback let it remove the libraries it created (in a savepoint: it never fails this job)."""
    if not _for_sonara_migration(job, kind):
        return
    from sonara.services.migrate import media as migration_media

    with db.begin_nested():
        migration_media.on_storage_job_finished(db, job)  # type: ignore[arg-type]


def _wake_waiting(db: Session, kind: JobKind, *, exclude: uuid.UUID | None = None) -> None:
    """A job of this kind stopped: send the oldest job that waits for a slot to a worker (``max_jobs``)."""
    from sonara.services.storage import background

    model = kind.model
    stmt = select(model).where(model.state == "running", model.worker_id.is_(None),
                               model.error.startswith(background.WAIT_PREFIX)).order_by(model.created_at).limit(1)  # fmt: skip
    if exclude is not None:
        stmt = stmt.where(model.id != exclude)
    waiting = db.scalar(stmt)
    if waiting is not None:
        _enqueue_run(db, waiting)


def _next_batch(db: Session, job: JobModel) -> None:
    """A rule's job that took only its first files (``estimate.more``: a run is capped at ``tiering.MAX_RULE_ITEMS``)
    starts the rule's next batch at once instead of at its next scheduled run, as long as this batch got files
    done (a batch where everything failed doesn't repeat itself)."""
    if job.trigger != "rule" or job.rule_id is None or not (job.estimate or {}).get("more"):
        return
    if job.state not in ("completed", "completed_with_errors") or not job.items_done:
        return
    from sonara.models import StorageRoutingRule
    from sonara.services.storage.jobs import tiering

    rule = db.get(StorageRoutingRule, job.rule_id)
    if rule is None or not rule.enabled:
        return
    try:
        with db.begin_nested():
            tiering.run_rule(db, rule, continuation=True)
    except Exception:
        logger.warning("the next batch of a storage rule didn't start", extra={"rule_id": str(rule.id)},
                       exc_info=True)  # fmt: skip


def _announce(db: Session, job: JobModel, kind: str, name: str, where: dict[str, Any] | None,
              counts: dict[str, int]) -> None:  # fmt: skip
    from sonara.services import hooks

    if kind == "migration":
        hooks.emit(db, "storage.migration_completed", {"job": {"id": str(job.id), "name": job.name},
                                                       "destination": where, "state": job.state, **counts})  # fmt: skip
        if _for_sonara_migration(job, kind):
            return  # the Sonara Migration job notifies (its hook event above still goes out)
        title = {"completed": "Migration finished", "completed_with_errors": "Migration finished with errors",
                 "failed": "Migration failed"}[job.state]  # fmt: skip
        notify_admins(db, title, f"“{name}”: {job.items_done} moved, {job.items_failed} failed, "
                      f"{job.items_skipped} skipped.", data={"job_id": str(job.id), "kind": kind},
                      group_key=f"storage-job:{job.id}")  # fmt: skip
    else:
        # Phase 35 (B4): a replication asked for a collection names it (collection_id resolves trigger.collection)
        asked = (job.origin or {}).get("collection_id")
        hooks.emit(db, "storage.replication_completed", {"job": {"id": str(job.id), "name": job.name},
                                                         "location": where, **counts,
                                                         **({"collection_id": str(asked)} if asked else {})})  # fmt: skip
        if job.items_failed:
            notify_admins(db, "Replication finished with errors", f"“{name}”: {job.items_done} copied, "
                          f"{job.items_failed} failed.", data={"job_id": str(job.id), "kind": kind},
                          group_key=f"storage-job:{job.id}")  # fmt: skip


def _collections_after(db: Session, job: JobModel, kind: str) -> None:
    """Phase 35 (B4): Sonara Collections' replication completeness follows the copies this job made or moved
    (``services/collections/storage.after_storage_job``). Never fails the job."""
    try:
        from sonara.services.collections import storage as collection_storage

        with db.begin_nested():
            collection_storage.after_storage_job(db, job, kind)
    except Exception:
        logger.warning(
            "collection replication status not updated", extra={"job_id": str(job.id)}, exc_info=True
        )


# --- reconciling --------------------------------------------------------------------------------------------------


def reconcile(db: Session) -> int:
    """Give jobs of workers that stopped responding to another worker, resend lost messages, and restart stuck
    estimates. Cheap: a few indexed queries (scheduler loop and ``storage.jobs``)."""
    now = utcnow()
    actions = 0
    for kind in (MIGRATION, REPLICATION):
        model = kind.model
        stale = db.scalars(select(model).where(model.state.in_(WORKING_STATES), model.worker_id.is_not(None),
                                               model.heartbeat_at < now - STALE_AFTER)
                           .with_for_update(skip_locked=True))  # fmt: skip
        for job in stale:
            actions += 1
            job.worker_id = None
            if job.state == "pausing":
                job.state = "paused"
                continue
            _enqueue_run(db, job)
        lost = db.scalars(select(model).where(model.state.in_(("running", "rolling_back")), model.worker_id.is_(None),
                                              model.updated_at < now - LOST_MESSAGE_AFTER)
                          .with_for_update(skip_locked=True))  # fmt: skip
        for job in lost:
            actions += 1
            job.updated_at = now
            _enqueue_run(db, job)
        stuck = db.scalars(select(model).where(model.state == "estimating", model.updated_at < now - ESTIMATE_STALE_AFTER)
                           .with_for_update(skip_locked=True))  # fmt: skip
        for job in stuck:
            actions += 1
            job.updated_at = now
            enqueue_estimate(db, job)
        due = db.scalars(select(model).where(model.state == "scheduled", model.schedule_at <= now)
                         .with_for_update(skip_locked=True))  # fmt: skip
        for job in due:
            actions += 1
            job.state, job.worker_id, job.heartbeat_at = "running", None, None
            _enqueue_run(db, job)
    db.flush()
    return actions


@contextlib.contextmanager
def suppress_storage_errors(what: str, **extra: Any) -> Any:
    """Log and swallow storage errors of a best-effort step (after the switch nothing may undo a done item)."""
    try:
        yield
    except Exception as exc:
        logger.warning(f"storage job step failed: {what}", extra={**extra, "error": type(exc).__name__})


__all__ = [
    "ACTIVE_STATES",
    "FINISHED_STATES",
    "KINDS",
    "MIGRATION",
    "REPLICATION",
    "ItemSkipped",
    "JobKind",
    "PauseJob",
    "cancel",
    "claim",
    "finish",
    "free_key",
    "get_job",
    "pause",
    "reconcile",
    "resume",
    "run",
    "start",
    "track_briefs",
    "upsert_copy",
]
