"""The migration engine (decisions §6, MX §30): durable jobs with stages, checkpoints, previews and approval, the run
loop, and reconcile. Celery carries job ids (task ``migrate.job`` on the ``migrate`` queue); the rows are the source
of truth.

**Life of a job.** :func:`create_job` (from a plan; ``queued`` with step ``validate``; a second active job of the same
source and kind is refused through ``job_key``) → a worker validates, discovers (live capability probe) and assembles
the **preview** from each enabled category's ``estimate`` (inside a savepoint that is always rolled back: a preview
never writes, MX44) → ``ready`` (expires after :data:`PREVIEW_TTL`) → a person :func:`approve` s it (refused when the
preview expired or the plan, the source or its capabilities changed since: :class:`PreviewStale`; destructive steps need
``migration.manage`` and an explicit confirmation; registered :func:`approval_check` s re-validate storage, quotas and
reachability) → ``queued`` with step ``apply`` → a worker claims it (``running``), takes the source's advisory lock
(namespace :data:`LOCK_NAMESPACE`, so two jobs never import one source at once) and runs every enabled category in
``categories.CATEGORIES`` order → ``completed``, ``completed_with_errors`` (anything failed, skipped or waiting for
review: a job with a failed or review item never ends ``completed``, MX62) or ``failed``.

**Categories** are registered by the builder who owns them (:func:`register_category`): ``estimate`` (preview),
``apply`` (writes one batch), optional ``fetch`` (default: the adapter's ``iter_records``, or ``changes_since`` for a
sync with a checkpoint), ``match`` (default: none), ``media``/``verify`` (extra steps after the records), ``finish``
(once per user at the end) and ``rollback`` (MP's rollback calls it with the category's journal entries). A category
without a registered handler isn't available on this server: its preview line says so and its stage is skipped, never
faked.

**Stages and checkpoints.** Each category has the stages ``fetch``, ``match`` and ``apply`` (advanced together, batch by
batch) plus ``media``/``verify`` when it has them. Records are handled in batches of at most ``migration.batch_size``
(1,000; a handler may ask up to :data:`IDENTITY_BATCH_MAX`), each batch its own transaction and checkpoint (the
``fetch`` row's ``cursor``: user index, the adapter's page cursor, records done in that page, the incremental
high-water mark). A batch whose ``apply`` raises is retried record by record so one bad record is an **item failure**
(kept on the stage, at most :data:`FAILURES_KEPT`), not a job failure. Exceptions in ``Page.records`` are item failures
too. ``migration.records_imported`` is sent once per batch (MX58).

**Control.** :func:`pause` (a running job stops after its batch: ``pausing`` → ``paused``), :func:`resume`,
:func:`cancel`, :func:`retry` (categories with failures run again; writers are idempotent through mappings).
A stage step may raise :class:`WaitFor` to park the job ``waiting`` (storage, window, budget, quota, source, review,
resources) until :func:`wake` or its retry time. A worker hands a long job on to a new task after
:data:`RUN_BUDGET_S` (MX50). :func:`reconcile` (scheduler tick) requeues jobs whose worker died, sends lost messages
again, wakes due waiting jobs and cancels previews nobody approved for a week.

Every job's work runs inside its migration context (``context.inside``): events it causes are marked and follow its
automation policy (decisions §9). Rollback and bundle export jobs (``kind`` ``rollback``, ``export_bundle``) are MP's:
the engine claims, locks and settles them and calls their runner (:data:`KIND_RUNNERS`).
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import logging
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, SonaraError, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    MigrationCheckpoint,
    MigrationJob,
    MigrationJobStage,
    MigrationJournalEntry,
    MigrationPlan,
    MigrationSource,
    User,
)
from sonara.models.migrate import JOB_ACTIVE, JOB_WAITING_FOR, STAGES
from sonara.services import audit
from sonara.services.collections.jobs import flow_origin, inside_origin
from sonara.services.migrate import context as mctx
from sonara.services.migrate import credentials, events, journal, plans, sources, uploads
from sonara.services.migrate.adapters.base import (
    Adapter,
    AdapterContext,
    CapabilityReport,
    CategoryEstimate,
    Page,
    Support,
)
from sonara.services.migrate.base import NotSupported, PreviewStale, SourceUnreachable, safe_message, settings
from sonara.services.migrate.categories import CATEGORIES, INFO, position
from sonara.services.migrate.records import record_key
from sonara.services.migrate.views import STAGE_COUNTERS, PreviewSection, open_review_groups, open_reviews
from sonara.services.settings import MigrationSettings
from sonara.worker import dispatch

logger = logging.getLogger("sonara.migrate.engine")

TASK = "migrate.job"
QUEUE = "migrate"
RUN_BUDGET_S = 900.0  # a worker hands a long job on to a new task after this long (MX50)
STALE_AFTER = timedelta(minutes=5)  # a running job without a heartbeat for this long lost its worker
MAX_ATTEMPTS = 5
PREVIEW_TTL = timedelta(hours=24)
READY_CANCEL_AFTER = timedelta(days=7)  # a preview nobody approved for this long is cancelled (frees job_key)
RETRY_WAIT = timedelta(minutes=1)  # source busy, too many jobs running
SOURCE_RETRY = timedelta(minutes=5)
MAX_SOURCE_WAITS = 12
LOCK_NAMESPACE = 38
BATCH_MAX = 1000
IDENTITY_BATCH_MAX = 3000
FAILURES_KEPT = 500
PREVIEW_VERSION = 1
PIPELINE = ("fetch", "match", "apply")
STAGE_DONE = ("completed", "completed_with_errors", "failed", "skipped", "cancelled")
# the modules that register category handlers and approval checks when they're imported
HANDLER_MODULES = ("accounts", "adoption", "media", "estimates", "identity", "metadata", "references", "playlists",
                   "smart", "personal", "history", "aggregates", "monitoring", "quality", "automation", "bundles",
                   "users")  # fmt: skip
# job kinds run by another builder's function (db, job) -> "done" | "stopped" (MP)
KIND_RUNNERS = {"rollback": ("sonara.services.migrate.rollback", "run_job"),
                "export_bundle": ("sonara.services.migrate.bundles", "run_export_job")}  # fmt: skip
_ACTIVE_KEY = text("job_key IS NOT NULL AND state IN (" + ", ".join(f"'{s}'" for s in JOB_ACTIVE) + ")")


# --- the handler protocol ---------------------------------------------------------------------------------------


class WaitFor(Exception):
    """Raised by a stage step or writer: park the job ``waiting`` for ``reason`` (``JOB_WAITING_FOR``) and run it
    again at ``retry_at`` (None: only :func:`wake`). Its work so far is kept (the last checkpoint)."""

    def __init__(self, reason: str, *, retry_at: datetime | None = None, detail: str | None = None) -> None:
        if reason not in JOB_WAITING_FOR:
            raise ValueError(f"unknown waiting reason {reason!r}")
        super().__init__(detail or reason)
        self.reason, self.retry_at, self.detail = reason, retry_at, detail


@dataclass(slots=True)
class ItemFailure:
    """One record that couldn't be imported (``key`` its source id, ``reason`` plain text without paths or
    secrets)."""

    key: str
    reason: str
    record_type: str | None = None


@dataclass(slots=True)
class BatchResult:
    """What ``apply`` did with a batch (counts per ``views.STAGE_COUNTERS``) and the records that failed."""

    imported: int = 0
    matched: int = 0
    merged: int = 0
    skipped: int = 0
    rejected: int = 0
    review: int = 0
    failed: int = 0
    duplicates_prevented: int = 0
    bytes: int = 0
    failures: list[ItemFailure] = field(default_factory=list)

    def fail(self, key: str, reason: str, record_type: str | None = None) -> None:
        self.failed += 1
        self.failures.append(
            ItemFailure(key=key[:512], reason=safe_message(reason, 300), record_type=record_type)
        )

    def merge(self, other: BatchResult) -> None:
        for name in STAGE_COUNTERS:
            if name != "discovered":
                setattr(self, name, getattr(self, name) + getattr(other, name))
        self.failures.extend(other.failures)

    def counts(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in STAGE_COUNTERS if name != "discovered"}


@dataclass(slots=True)
class StepResult:
    """What one call of a ``media``/``verify`` step did: ``done`` when the stage is finished, else the ``cursor`` to
    continue from (the engine commits it and calls again)."""

    done: bool = True
    cursor: dict[str, Any] | None = None
    counters: dict[str, int] = field(default_factory=dict)
    failures: list[ItemFailure] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class UserScope:
    """Whose data a pass handles: the source account (``''`` for library-level data) and the Sonara account it lands
    in (decisions §17)."""

    source_user_id: str
    user_id: uuid.UUID | None


@dataclass(slots=True)
class PreviewContext:
    """What a category's ``estimate`` gets. It must not write (the engine rolls back whatever it does)."""

    db: Session
    job: MigrationJob
    plan: MigrationPlan
    source: MigrationSource
    adapter: Adapter
    adapter_ctx: AdapterContext
    category: str
    options: dict[str, Any]
    users: list[UserScope]
    capability: Support
    settings: MigrationSettings


@dataclass(slots=True)
class StageContext:
    """What a category's ``fetch``/``match``/``apply``/``media``/``verify``/``finish`` get for one user scope."""

    db: Session
    job: MigrationJob
    stage: MigrationJobStage
    source: MigrationSource
    plan: MigrationPlan | None
    adapter: Adapter
    adapter_ctx: AdapterContext
    category: str
    options: dict[str, Any]
    scope: UserScope
    settings: MigrationSettings
    sync: bool = False
    checkpoint: dict[str, Any] | None = None  # the stored incremental checkpoint (sync)
    cursor: dict[str, Any] | None = None  # media/verify: where the step continues
    full_reconciliation: bool = False  # a sync whose adapter couldn't tell what changed
    run_started_at: datetime | None = None
    memo: dict[str, Any] = field(default_factory=dict)  # what a category remembers between batches of a run

    @property
    def user_id(self) -> uuid.UUID | None:
        return self.scope.user_id

    def journal(self, op: str, table: str, target_id: Any, **fields: Any) -> MigrationJournalEntry:
        """Journal a write of this stage (``journal.record`` with the job, category and stage filled in)."""
        return journal.record(self.db, self.job, op, table, target_id, category=self.category,
                              stage=self.stage.stage, **fields)  # fmt: skip

    def keep_going(self) -> bool:
        """Heartbeat for a long step: False when the job should stop now (paused, cancelled, out of run time)."""
        return keep_going(self.db, self.job)


EstimateFn = Callable[[PreviewContext], CategoryEstimate]
FetchFn = Callable[[StageContext, dict[str, Any] | None], Iterator[Page]]
MatchFn = Callable[[StageContext, list[Any]], list[Any]]
ApplyFn = Callable[[StageContext, list[Any]], BatchResult]
StepFn = Callable[[StageContext], StepResult]
FinishFn = Callable[[StageContext], None]


@dataclass(slots=True)
class RollbackOutcome:
    """What a category's ``rollback`` did (or, with ``dry_run``, would do) with its journal entries: entry ids per
    outcome (``journal.mark_reverted`` states) and plain notes for the rollback preview."""

    reverted: list[uuid.UUID] = field(default_factory=list)
    kept_modified: list[uuid.UUID] = field(default_factory=list)
    kept_referenced: list[uuid.UUID] = field(default_factory=list)
    review: list[uuid.UUID] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


RollbackFn = Callable[[Session, MigrationJob, list[MigrationJournalEntry], bool], RollbackOutcome]


@dataclass(frozen=True, slots=True)
class CategoryHandler:
    category: str
    estimate: EstimateFn
    apply: ApplyFn
    fetch: FetchFn | None = None
    match: MatchFn | None = None
    media: StepFn | None = None
    verify: StepFn | None = None
    finish: FinishFn | None = None
    rollback: RollbackFn | None = None
    batch_size: int | None = None

    def stage_names(self) -> tuple[str, ...]:
        names = list(PIPELINE)
        if self.media is not None:
            names.append("media")
        if self.verify is not None:
            names.append("verify")
        return tuple(names)


_HANDLERS: dict[str, CategoryHandler] = {}
_loaded = False
ApprovalCheck = Callable[[Session, MigrationJob, User], list[str]]
_APPROVAL_CHECKS: list[ApprovalCheck] = []


def register_category(category: str, *, estimate: EstimateFn, apply: ApplyFn, fetch: FetchFn | None = None,
                      match: MatchFn | None = None, media: StepFn | None = None, verify: StepFn | None = None,
                      finish: FinishFn | None = None, rollback: RollbackFn | None = None,
                      batch_size: int | None = None) -> CategoryHandler:  # fmt: skip
    """Register what runs a data category (one handler per category; the builder who owns it calls this at import of
    their module, listed in :data:`HANDLER_MODULES`)."""
    if category not in CATEGORIES:
        raise ValueError(f"unknown migration category {category!r}")
    if batch_size is not None and not 1 <= batch_size <= IDENTITY_BATCH_MAX:
        raise ValueError(f"batch_size is between 1 and {IDENTITY_BATCH_MAX}")
    handler = CategoryHandler(category=category, estimate=estimate, apply=apply, fetch=fetch, match=match,
                              media=media, verify=verify, finish=finish, rollback=rollback,
                              batch_size=batch_size)  # fmt: skip
    _HANDLERS[category] = handler
    return handler


def unregister_category(category: str) -> None:
    _HANDLERS.pop(category, None)


def _load_handlers() -> None:
    global _loaded
    if _loaded:
        return
    for name in HANDLER_MODULES:
        importlib.import_module(f"sonara.services.migrate.{name}")
    _loaded = True


def handler_for(category: str) -> CategoryHandler | None:
    """The registered handler of a category (None: this server can't import it)."""
    _load_handlers()
    return _HANDLERS.get(category)


def handlers() -> dict[str, CategoryHandler]:
    _load_handlers()
    return dict(_HANDLERS)


def approval_check(fn: ApprovalCheck) -> ApprovalCheck:
    """Register a re-validation run at approval: returns plain problems (empty: fine). MA registers storage space and
    quotas, MS source reachability; a check that raises ``NotSupported`` (its part unavailable here) is skipped. Register at import of a
    module listed in :data:`HANDLER_MODULES` (they're imported before approval runs the checks)."""
    _APPROVAL_CHECKS.append(fn)
    return fn


# --- jobs -------------------------------------------------------------------------------------------------------


def job_key(source_id: uuid.UUID, kind: str) -> str:
    """The key that keeps one active job per source and kind."""
    return f"migration:{source_id}:{kind}"


def can_see(user: User, job: MigrationJob) -> bool:
    """The owner sees a job; ``migration.manage`` sees every job."""
    return job.owner_id == user.id or user.has_permission("migration.manage")


def get_job(db: Session, user: User, job_id: uuid.UUID) -> MigrationJob:
    job = db.get(MigrationJob, job_id)
    if job is None or not can_see(user, job):
        raise NotFound("Migration not found.")
    return job


def list_jobs(db: Session, user: User, *, state: str | None = None, kind: str | None = None,
              active_only: bool = False, source_id: uuid.UUID | None = None, plan_id: uuid.UUID | None = None,
              everyone: bool = False, before: tuple[datetime, uuid.UUID] | None = None,
              limit: int = 50) -> list[MigrationJob]:  # fmt: skip
    """Jobs the person may see, newest first (keyset pagination on ``(created_at, id)``)."""
    query = select(MigrationJob)
    if not (everyone and user.has_permission("migration.manage")):
        query = query.where(MigrationJob.owner_id == user.id)
    if state is not None:
        query = query.where(MigrationJob.state == state)
    if kind is not None:
        query = query.where(MigrationJob.kind == kind)
    if active_only:
        query = query.where(MigrationJob.state.in_(JOB_ACTIVE))
    if source_id is not None:
        query = query.where(MigrationJob.source_id == source_id)
    if plan_id is not None:
        query = query.where(MigrationJob.plan_id == plan_id)
    if before is not None:
        created, job_id = before
        query = query.where((MigrationJob.created_at < created)
                            | ((MigrationJob.created_at == created) & (MigrationJob.id < job_id)))  # fmt: skip
    return list(db.scalars(query.order_by(MigrationJob.created_at.desc(), MigrationJob.id.desc())
                           .limit(max(1, min(limit, 200)))))  # fmt: skip


def stages(db: Session, job_id: uuid.UUID) -> list[MigrationJobStage]:
    return list(db.scalars(select(MigrationJobStage).where(MigrationJobStage.job_id == job_id)
                           .order_by(MigrationJobStage.position, MigrationJobStage.stage)))  # fmt: skip


def _enqueue(db: Session, job: MigrationJob) -> None:
    dispatch.enqueue_after_commit(db, TASK, queue=QUEUE, job_id=str(job.id))


def _insert_job(db: Session, values: dict[str, Any]) -> MigrationJob:
    stmt = insert(MigrationJob).values(**values)
    if values.get("job_key") is not None:
        stmt = stmt.on_conflict_do_nothing(index_elements=[MigrationJob.job_key], index_where=_ACTIVE_KEY)
    inserted = db.execute(stmt.returning(MigrationJob.id)).scalar()
    if inserted is None:
        existing = db.scalar(select(MigrationJob).where(MigrationJob.job_key == values["job_key"],
                                                        MigrationJob.state.in_(JOB_ACTIVE)))  # fmt: skip
        raise Conflict("A migration of this source is already in progress.",
                       details={"reason": "job_active", "job_id": str(existing.id) if existing else None,
                                "state": existing.state if existing else None})  # fmt: skip
    job = db.get(MigrationJob, inserted)
    assert job is not None
    return job


def create_job(db: Session, plan: MigrationPlan, by: User, *, kind: str = "import",
               params: dict[str, Any] | None = None, preview: bool = True) -> MigrationJob:  # fmt: skip
    """A job from a plan (``import`` or ``sync``), queued for its preview. 409 ``job_active`` when the source already
    has an active job of that kind (``details.job_id``)."""
    if kind not in ("import", "sync"):
        raise ValueError(
            "create_job makes import and sync jobs; rollback and export jobs use create_kind_job"
        )
    if not plans.can_see(by, plan) or (plan.owner_id != by.id and not by.has_permission("migration.manage")):
        raise NotFound("Migration plan not found.")
    if plan.state == "archived":
        raise Conflict("This plan is archived.", details={"state": plan.state})
    source = db.get(MigrationSource, plan.source_id) if plan.source_id else None
    if source is None:
        raise Conflict("This plan's source was removed.", details={"reason": "no_source"})
    if source.state == "disconnected":
        raise Conflict(
            "This source is disconnected. Connect it again first.", details={"reason": "disconnected"}
        )
    sources.require_use(by, source)
    if source.scope == "personal" and plan.owner_id != source.owner_id:
        raise Forbidden("A personal source imports only into the account of the person who connected it.")
    if not plans.enabled_categories(plan):
        raise ValidationFailed({"categories": ["choose at least one kind of data to import"]})
    values = {"id": uuid.uuid4(), "plan_id": plan.id, "source_id": source.id, "owner_id": plan.owner_id,
              "kind": kind, "state": "queued", "step": "validate", "job_key": job_key(source.id, kind),
              "params": {"adapter": source.adapter, "origin": flow_origin(), **(params or {})},
              "automation_policy": dict(plan.automation_policy or {})}  # fmt: skip
    job = _insert_job(db, values)
    if preview:
        _enqueue(db, job)
    events.emit(db, "migration.created", job, {"plan_id": plan.id}, source=source)
    events.job_changed(db, job)
    return job


def create_kind_job(db: Session, *, kind: str, owner: User, source_id: uuid.UUID | None = None,
                    plan_id: uuid.UUID | None = None, params: dict[str, Any] | None = None,
                    rollback_of: MigrationJob | None = None, key: str | None = None) -> MigrationJob:  # fmt: skip
    """A ``rollback`` or ``export_bundle`` job (MP), approved by the person creating it and queued at once. ``key``
    (default: per source and kind, or per rolled-back job) keeps one active job."""
    if kind not in KIND_RUNNERS:
        raise ValueError(f"create_kind_job makes {', '.join(KIND_RUNNERS)} jobs")
    if key is None:
        key = f"migration:rollback:{rollback_of.id}" if rollback_of is not None else (
            job_key(source_id, kind) if source_id else f"migration:{owner.id}:{kind}")  # fmt: skip
    now = utcnow()
    values = {"id": uuid.uuid4(), "plan_id": plan_id, "source_id": source_id, "owner_id": owner.id, "kind": kind,
              "state": "queued", "step": "apply", "job_key": key,
              "params": {"origin": flow_origin(), **(params or {})}, "approved_by_id": owner.id,
              "approved_at": now, "automation_policy": {"mode": "suppress"},
              "rollback_of_id": rollback_of.id if rollback_of is not None else None}  # fmt: skip
    job = _insert_job(db, values)
    job.context = mctx.document(job)
    db.flush()
    _enqueue(db, job)
    if kind == "rollback":
        events.emit(
            db, "migration.rollback_started", job, {"rollback_of_id": rollback_of.id if rollback_of else None}
        )
    events.job_changed(db, job)
    return job


def can_control(user: User, job: MigrationJob) -> None:
    """Owners control their jobs; ``migration.manage`` controls every job."""
    if not can_see(user, job):
        raise NotFound("Migration not found.")


def _require_runner(db: Session, user: User, job: MigrationJob) -> None:
    """Making a job read its source (preview, approve, start, resume, retry): :func:`can_control`, and for a personal
    source only its owner (``sources.can_use``; administrators may pause, cancel and roll it back, never run it)."""
    can_control(user, job)
    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    if source is not None and job.kind in ("import", "sync"):
        sources.require_use(user, source)


def request_preview(db: Session, job: MigrationJob, by: User) -> MigrationJob:
    """Make the preview again (it expired, or the plan changed): back to ``queued`` for a new dry run."""
    _require_runner(db, by, job)
    if job.state != "ready" and not (
        job.state == "queued" and job.step in ("validate", "discover", "preview")
    ):
        raise Conflict(
            "Only a migration waiting for approval can be previewed again.", details={"state": job.state}
        )
    job.state, job.step, job.waiting_for, job.worker_id, job.heartbeat_at = (
        "queued",
        "validate",
        None,
        None,
        None,
    )
    db.flush()
    _enqueue(db, job)
    events.job_changed(db, job)
    return job


# --- preview ----------------------------------------------------------------------------------------------------


def _set_step(db: Session, job: MigrationJob, step: str) -> None:
    job.step = step
    db.flush()
    events.job_changed(db, job)


def _scopes_for_plan(db: Session, plan: MigrationPlan, source: MigrationSource,
                     owner_id: uuid.UUID | None) -> list[UserScope]:  # fmt: skip
    if source.scope == "personal":  # its owner's own data, never anyone else's account (decisions §2)
        return [UserScope("", source.owner_id)]
    rows = [m for m in plans.user_mappings(db, plan) if m.action != "exclude"]
    if not rows:
        return [UserScope("", owner_id)]
    return [UserScope(m.source_user_id, m.user_id) for m in rows]


def _job_scopes(job: MigrationJob, category: str) -> list[UserScope]:
    """Whose data a category handles: personal categories per mapped user (from the approval), library categories
    once at library level."""
    if category in INFO and not INFO[category].personal:
        return [UserScope("", job.owner_id)]
    stored = (job.params or {}).get("users") or []
    scopes = []
    for item in stored:
        try:
            scopes.append(UserScope(str(item.get("source_user_id") or ""),
                                    uuid.UUID(str(item["user_id"])) if item.get("user_id") else None))  # fmt: skip
        except (ValueError, KeyError, AttributeError):
            continue
    return scopes or [UserScope("", job.owner_id)]


def _estimate(db: Session, job: MigrationJob, plan: MigrationPlan, source: MigrationSource, adapter: Adapter,
              actx: AdapterContext, category: str, users: list[UserScope], support: Support,
              cfg: MigrationSettings) -> CategoryEstimate:  # fmt: skip
    label = INFO[category].label if category in INFO else category
    if not support.runnable():
        return CategoryEstimate(
            category=category, unavailable=support.reason or "This source doesn't offer it."
        )
    handler = handler_for(category)
    if handler is None:
        return CategoryEstimate(category=category, unavailable=f"Importing {label.lower()} isn't available on this "
                                                               "server.")  # fmt: skip
    pctx = PreviewContext(db=db, job=job, plan=plan, source=source, adapter=adapter, adapter_ctx=actx,
                          category=category, options=plans.options(plan, category), users=users, capability=support,
                          settings=cfg)  # fmt: skip
    savepoint = db.begin_nested()
    try:
        estimate = handler.estimate(pctx)
    except NotSupported as exc:
        return CategoryEstimate(category=category, unavailable=exc.message)
    finally:
        savepoint.rollback()  # a preview never writes (MX44)
    estimate.category = category
    if support.level == "partial" and support.reason and support.reason not in estimate.warnings:
        estimate.warnings.insert(0, support.reason)
    return estimate


def _counts_of(estimate: dict[str, Any]) -> dict[str, int | None]:
    keys = ("records", "matched", "unmatched", "duplicates", "conflicts", "unsupported", "review", "bytes")
    return {k: estimate.get(k) for k in keys}


def _preview(db: Session, job: MigrationJob) -> None:
    plan = db.get(MigrationPlan, job.plan_id) if job.plan_id else None
    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    if plan is None or source is None:
        raise Conflict("The plan or its source was removed.", details={"reason": "no_plan"})
    _set_step(db, job, "validate")
    adapter = sources.adapter_of(db, source)
    if not adapter.built:
        raise NotSupported(
            f"The {adapter.name} source isn't available on this server.",
            details={"feature": f"adapter:{adapter.id}"},
        )
    owner = db.get(User, job.owner_id) if job.owner_id else None
    actx = sources.context(db, source, user_id=job.owner_id)
    _set_step(db, job, "discover")
    report = sources.capabilities(db, owner, source)
    _set_step(db, job, "preview")
    cfg = settings(db)
    users = _scopes_for_plan(db, plan, source, job.owner_id)
    categories: dict[str, Any] = {}
    unsupported: list[dict[str, Any]] = []
    destructive: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    sections: list[PreviewSection] = []
    for category in plans.enabled_categories(plan):
        support = report.get(category)
        estimate = _estimate(db, job, plan, source, adapter, actx, category, users, support, cfg)
        data = estimate.to_json()
        data["level"] = support.level
        categories[category] = data
        label = INFO[category].label if category in INFO else category
        if estimate.unavailable:
            unsupported.append({"category": category, "label": label, "level": support.level,
                                "reason": estimate.unavailable})  # fmt: skip
        destructive.extend({**item, "category": category} for item in estimate.destructive)
        warnings.extend({"category": category, "text": w} for w in estimate.warnings)
        sections.append(PreviewSection(key=category, title=label, counts=_counts_of(data),
                                       lines=list(estimate.warnings)))  # fmt: skip
    totals: dict[str, int] = {}
    for data in categories.values():
        for key, value in _counts_of(data).items():
            if isinstance(value, int):
                totals[key] = totals.get(key, 0) + value
    config_fp = plans.fingerprint(plans.config_document(db, plan, source))
    now = utcnow()
    expires = now + PREVIEW_TTL
    document = {
        "version": PREVIEW_VERSION, "generated_at": now.isoformat(), "expires_at": expires.isoformat(),
        "source": {"id": str(source.id), "adapter": source.adapter, "name": source.name,
                   "installation_id": source.installation_id, "version": source.detected_version},
        "capabilities": report.to_json(), "categories": categories, "unsupported": unsupported,
        "destructive": destructive, "warnings": warnings, "totals": totals,
        "users": [{"source_user_id": u.source_user_id, "user_id": str(u.user_id) if u.user_id else None}
                  for u in users],
        "sections": [asdict(s) for s in sections], "config_fingerprint": config_fp,
    }  # fmt: skip
    job.preview = document
    job.preview_fingerprint = _preview_fingerprint(config_fp, source, report, categories)
    job.preview_at, job.preview_expires_at = now, expires
    job.state, job.waiting_for, job.worker_id = "ready", None, None
    db.flush()
    events.emit(db, "migration.preview_completed", job,
                {"records": totals.get("records", 0), "matched": totals.get("matched", 0),
                 "unmatched": totals.get("unmatched", 0), "conflicts": totals.get("conflicts", 0),
                 "unsupported": len(unsupported), "destructive": len(destructive), "expires_at": expires},
                source=source)  # fmt: skip
    if job.kind == "sync":
        from sonara.services.migrate import sync

        # a scheduled or workflow sync's standing approval, wherever its preview ran (a person decides what it can't
        # approve)
        if sync.standing(job) and sync.auto_approve(db, job) == "started":
            return
    events.notify(db, job, "preview_ready", name=plan.name)
    events.job_changed(db, job)


def _levels(report: CapabilityReport | dict[str, Any] | None) -> dict[str, str]:
    if report is None:
        return {}
    if isinstance(report, CapabilityReport):
        return {k: v.level for k, v in report.categories.items()}
    return {k: str((v or {}).get("level")) for k, v in (report.get("categories") or {}).items()}


def _preview_fingerprint(config_fp: str, source: MigrationSource, report: CapabilityReport,
                         categories: dict[str, Any]) -> str:  # fmt: skip
    """sha256 of the plan configuration, the source installation, the capability report (version and levels) and the
    counts (decisions §6)."""
    document = {"config": config_fp, "installation": source.installation_id,
                "capabilities": {"version": report.report_version, "levels": _levels(report)},
                "counts": {k: _counts_of(v) for k, v in categories.items()}}  # fmt: skip
    return hashlib.sha256(json.dumps(document, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def check_fresh(db: Session, job: MigrationJob, plan: MigrationPlan, source: MigrationSource) -> None:
    """Refuse (``PreviewStale``) an expired preview, or one made before the plan, the source or its capabilities
    changed (the Collections ``preview_stale`` pattern)."""
    if not job.preview or job.preview_expires_at is None:
        raise PreviewStale("Preview the migration first.", details={"reason": "preview_expired"})
    if job.preview_expires_at < utcnow():
        raise PreviewStale(
            "The preview expired. Preview the migration again.", details={"reason": "preview_expired"}
        )
    current = plans.fingerprint(plans.config_document(db, plan, source))
    if current != job.preview.get("config_fingerprint"):
        raise PreviewStale("The plan or its source changed since the preview. Preview it again.",
                           details={"reason": "preview_stale"})  # fmt: skip
    then = _levels(job.preview.get("capabilities"))
    now = _levels(source.capabilities)
    wanted = plans.enabled_categories(plan)
    if any(then.get(c) != now.get(c) for c in wanted if c in then or c in now):
        raise PreviewStale("What the source supports changed since the preview. Preview it again.",
                           details={"reason": "fingerprint_mismatch"})  # fmt: skip


# --- approval ---------------------------------------------------------------------------------------------------


def can_approve(user: User, job: MigrationJob, source: MigrationSource) -> bool:
    """Personal sources: their owner (``migration.use``), administrators included; everything else:
    ``migration.manage``. No workflow approves (there is no Flow action for it, MX57); a sync a workflow requests for
    its owner's own plan is approved as that owner under the scheduled-sync rules (``sync.auto_approve``)."""
    if source.scope == "personal":
        return job.owner_id == user.id == source.owner_id and user.has_permission("migration.use")
    return user.has_permission("migration.manage")


def _policy(db: Session, by: User, plan: MigrationPlan, override: dict[str, Any] | None) -> dict[str, Any]:
    raw = override if override is not None else dict(plan.automation_policy or {})
    policy = plans.validate_automation(db, by, raw)
    if policy["mode"] == "allow_all":
        # explicit at approval time only: a plan saying allow_all doesn't count until the approver says it again
        policy["approved"] = override is not None
    return policy


def _materialize_users(db: Session, plan: MigrationPlan, source: MigrationSource, by: User,
                       job: MigrationJob) -> list[UserScope]:  # fmt: skip
    if source.scope == "personal":
        return [UserScope("", source.owner_id)]
    mappings = plans.user_mappings(db, plan)
    if not mappings:
        return [UserScope("", job.owner_id)]
    if any(m.action in ("create", "historical") and m.user_id is None for m in mappings):
        from sonara.services.migrate import accounts

        accounts.materialize(db, plan, by, job=job)  # inactive accounts with claim invitations
        db.flush()
        mappings = plans.user_mappings(db, plan)
    return [UserScope(m.source_user_id, m.user_id) for m in mappings if m.action != "exclude" and m.user_id]


def approve(db: Session, job: MigrationJob, by: User, *, confirm_destructive: bool = False,
            automation_policy: dict[str, Any] | None = None, start: bool = True,
            preview_fingerprint: str | None = None) -> MigrationJob:  # fmt: skip
    """Approve a ready preview and queue the run (``start=False``: approved but ``paused`` until resumed).
    ``automation_policy`` overrides the plan's (``allow_all`` counts only when given here). ``preview_fingerprint`` is
    the preview the person saw (the API requires it): a different one means the preview was made again since (409
    ``preview_stale``, ``fingerprint_mismatch``). Refuses a stale preview (409 ``preview_stale``), destructive steps
    without ``migration.manage`` and ``confirm_destructive``, and anything a registered check finds (409
    ``approval_refused`` with ``details.problems``)."""
    can_control(by, job)
    if job.state != "ready":
        raise Conflict("Only a migration waiting for approval can be approved.", details={"state": job.state})
    plan = db.get(MigrationPlan, job.plan_id) if job.plan_id else None
    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    if plan is None or source is None:
        raise Conflict("The plan or its source was removed.", details={"reason": "no_plan"})
    if not can_approve(by, job, source):
        raise Forbidden("Only an administrator can approve this migration.")
    if preview_fingerprint is not None and preview_fingerprint != job.preview_fingerprint:
        raise PreviewStale("The preview changed since you looked at it. Review it again before approving.",
                           details={"reason": "fingerprint_mismatch"})  # fmt: skip
    check_fresh(db, job, plan, source)
    destructive = list((job.preview or {}).get("destructive") or [])
    if destructive:
        if not by.has_permission("migration.manage"):
            if (
                source.scope == "personal"
            ):  # its owner is the only approver (plans refuse such choices: legacy plans)
                raise Forbidden("This migration replaces or removes something, which needs an administrator, and only "
                                "you can approve migrations from your own accounts: change the plan so nothing is "
                                "replaced and preview it again.")  # fmt: skip
            raise Forbidden("This migration replaces or removes something: an administrator must approve it.")
        if not confirm_destructive:
            raise ValidationFailed({"confirm_destructive": ["confirm the operations that replace or remove "
                                                            "something"]})  # fmt: skip
    problems: list[str] = []
    if source.state == "disconnected":
        problems.append("The source is disconnected.")
    _load_handlers()  # approval checks register at import of the builders' modules
    for check in list(_APPROVAL_CHECKS):
        try:
            problems.extend(check(db, job, by))
        except NotSupported:
            continue
    if problems:
        raise Conflict(
            "The migration can't start yet.", details={"reason": "approval_refused", "problems": problems}
        )
    policy = _policy(db, by, plan, automation_policy)
    scopes = _materialize_users(db, plan, source, by, job)
    now = utcnow()
    job.params = {**(job.params or {}),
                  "users": [{"source_user_id": s.source_user_id, "user_id": str(s.user_id) if s.user_id else None}
                            for s in scopes]}  # fmt: skip
    job.automation_policy = policy
    job.approved_by_id, job.approved_at = by.id, now
    job.context = mctx.document(job)
    job.step = "apply"
    job.state = "queued" if start else "paused"
    job.worker_id, job.heartbeat_at = None, None
    uploads.extend_for_job(db, list(source.upload_ids or []), now + timedelta(days=365))
    audit.record(db, "migration.job_approved", actor=by, target_type="migration_job", target_id=job.id,
                 details={"automation_policy": policy["mode"], "destructive": len(destructive)})  # fmt: skip
    db.flush()
    if start:
        _enqueue(db, job)
    events.emit(db, "migration.approved", job, {"approved_by_id": by.id, "automation_policy": policy["mode"]},
                source=source)  # fmt: skip
    events.job_changed(db, job)
    return job


def start(db: Session, job: MigrationJob, by: User) -> MigrationJob:
    """Start an approved job that waits paused (Flow's "start an approved migration"). Never approves."""
    _require_runner(db, by, job)
    if job.approved_at is None:
        raise Conflict("This migration hasn't been approved by a person.", details={"reason": "not_approved"})
    return resume(db, job, by)


# --- control ----------------------------------------------------------------------------------------------------


def pause(db: Session, job: MigrationJob, by: User) -> MigrationJob:
    """Pause a queued, waiting or running job (a running one stops after its current batch)."""
    can_control(by, job)
    if job.state in ("queued", "waiting"):
        job.state, job.waiting_for, job.next_attempt_at = "paused", None, None
        events.emit(db, "migration.paused", job, {"reason": "person"})
    elif job.state == "running":
        job.state = "pausing"
    elif job.state not in ("pausing", "paused"):
        raise Conflict(
            "Only queued, waiting or running migrations can be paused.", details={"state": job.state}
        )
    db.flush()
    events.job_changed(db, job)
    return job


def resume(db: Session, job: MigrationJob, by: User | None = None) -> MigrationJob:
    """Queue a paused job again; it continues from its last checkpoint."""
    if by is not None:
        _require_runner(db, by, job)
    if job.state != "paused":
        raise Conflict("Only paused migrations can be resumed.", details={"state": job.state})
    job.state, job.worker_id, job.heartbeat_at = "queued", None, None
    _unpark(job)
    db.flush()
    _enqueue(db, job)
    events.emit(db, "migration.resumed", job)
    events.job_changed(db, job)
    return job


def cancel(db: Session, job: MigrationJob, by: User) -> MigrationJob:
    """Stop a job for good (a running one stops after its batch: ``cancelling``). What it imported stays; roll it back
    to remove it."""
    can_control(by, job)
    if job.state not in JOB_ACTIVE:
        raise Conflict("This migration has already finished.", details={"state": job.state})
    if job.state in ("running", "pausing"):
        job.state = "cancelling"
    elif job.state != "cancelling":
        job.state, job.finished_at = "cancelled", utcnow()
    db.flush()
    events.job_changed(db, job)
    return job


def retry(db: Session, job: MigrationJob, by: User) -> MigrationJob:
    """Run the categories that failed or had item failures again (writers are idempotent: what was imported is
    recognized through mappings). Only for finished import and sync jobs with failures."""
    _require_runner(db, by, job)
    if job.kind not in ("import", "sync") or job.state not in ("completed_with_errors", "failed"):
        raise Conflict(
            "Only migrations that finished with errors can be retried.", details={"state": job.state}
        )
    if job.approved_at is None:
        raise Conflict("This migration was never approved.", details={"reason": "not_approved"})
    rows = stages(db, job.id)
    again = {s.category for s in rows if s.state in ("failed", "completed_with_errors")
             or int((s.counters or {}).get("failed", 0)) > 0}  # fmt: skip
    if not again:
        raise Conflict("Nothing failed in this migration.", details={"reason": "nothing_to_retry"})
    for row in rows:
        if row.category in again:
            row.state, row.cursor, row.failures, row.error = "pending", None, [], None
            row.counters, row.started_at, row.finished_at = {}, None, None
    job.state, job.error, job.finished_at, job.worker_id, job.heartbeat_at = "queued", None, None, None, None
    job.step, job.attempts = "apply", 0
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise Conflict(
            "Another migration of this source is in progress.", details={"reason": "job_active"}
        ) from None
    _enqueue(db, job)
    events.job_changed(db, job)
    return job


def wake(db: Session, job: MigrationJob) -> bool:
    """Queue a waiting job again now (its storage job finished, the window opened…). False when it wasn't waiting."""
    if job.state != "waiting":
        return False
    job.state, job.waiting_for, job.next_attempt_at, job.worker_id = "queued", None, None, None
    _unpark(job)
    db.flush()
    _enqueue(db, job)
    events.emit(db, "migration.resumed", job)
    events.job_changed(db, job)
    return True


# --- running ----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Run:
    job_id: uuid.UUID
    started: float
    stop: str | None = None  # why keep_going said stop: paused, cancelled, handoff


_RUN: ContextVar[_Run | None] = ContextVar("migration_run", default=None)


@contextlib.contextmanager
def source_lock(source_id: uuid.UUID | None) -> Iterator[bool]:
    """Hold the source's advisory lock (namespace :data:`LOCK_NAMESPACE`) on a connection of its own for the block;
    yields False when another job holds it."""
    if source_id is None:
        yield True
        return
    from sonara.db.session import get_engine

    connection = get_engine().connect()
    params = {"ns": LOCK_NAMESPACE, "key": str(source_id)}
    got = False
    try:
        got = bool(connection.execute(text("SELECT pg_try_advisory_lock(CAST(:ns AS integer), hashtext(:key))"),
                                      params).scalar())  # fmt: skip
        connection.commit()
        yield got
    finally:
        try:
            if got:
                connection.execute(
                    text("SELECT pg_advisory_unlock(CAST(:ns AS integer), hashtext(:key))"), params
                )
                connection.commit()
        finally:
            connection.close()


def _heartbeat(db: Session, job: MigrationJob) -> None:
    db.execute(update(MigrationJob).where(MigrationJob.id == job.id,
                                          MigrationJob.state.in_(("running", "pausing", "cancelling")))
               .values(heartbeat_at=utcnow()))  # fmt: skip


def _decide(db: Session, job: MigrationJob) -> str:
    """After a commit: go on, or stop (paused, cancelled, hand-off)."""
    _heartbeat(db, job)
    db.commit()
    db.refresh(job, ["state"])
    run = _RUN.get()
    if job.state == "pausing" or job.state == "paused":
        decision = "paused"
    elif job.state in ("cancelling", "cancelled") or job.state != "running":
        decision = "cancelled"
    elif run is not None and time.monotonic() - run.started > RUN_BUDGET_S:
        decision = "handoff"
    else:
        decision = "go"
    if run is not None and decision != "go":
        run.stop = decision
    return decision


def keep_going(db: Session, job: MigrationJob) -> bool:
    """For long steps and kind runners: commit, heartbeat and say whether to go on (False: paused, cancelled or out of
    run time; return right away, the engine settles the job and continues from the last checkpoint)."""
    return _decide(db, job) == "go"


def _count(row: MigrationJobStage, counts: dict[str, int]) -> None:
    current = dict(row.counters or {})
    for key, value in counts.items():
        if value:
            current[key] = int(current.get(key, 0)) + int(value)
    row.counters = current


def _keep_failures(row: MigrationJobStage, failures: Sequence[ItemFailure]) -> None:
    if not failures:
        return
    kept = list(row.failures or [])
    room = FAILURES_KEPT - len(kept)
    if room > 0:
        kept.extend({"key": f.key, "reason": f.reason, "type": f.record_type} for f in failures[:room])
        row.failures = kept


def _record_key(record: Any, number: int) -> str:
    try:
        return record_key(record)
    except (ValueError, AttributeError, TypeError):
        return f"#{number}"


def _apply_one(sctx: StageContext, handler: CategoryHandler, records: list[Any]) -> BatchResult:
    matched = handler.match(sctx, records) if handler.match is not None else records
    return handler.apply(sctx, matched)


def _batch(sctx: StageContext, handler: CategoryHandler, chunk: list[Any], offset: int) -> BatchResult:
    """Validate, match and apply one batch in a savepoint; when the batch fails, record by record (item failures)."""
    db = sctx.db
    result = BatchResult()
    valid: list[Any] = []
    for index, record in enumerate(chunk):
        number = offset + index + 1
        if isinstance(record, BaseException):
            result.fail(f"#{number}", str(record) or type(record).__name__)
            continue
        problems = sctx.adapter.validate(sctx.adapter_ctx, record)
        if problems:
            result.fail(_record_key(record, number), "; ".join(problems), type(record).__name__)
            continue
        valid.append(record)
    if not valid:
        return result
    savepoint = db.begin_nested()
    try:
        applied = _apply_one(sctx, handler, valid)
        savepoint.commit()
        result.merge(applied)
        return result
    except (WaitFor, NotSupported, SourceUnreachable):
        savepoint.rollback()
        raise
    except Exception as exc:
        savepoint.rollback()
        if len(valid) == 1:
            result.fail(
                _record_key(valid[0], offset + 1), f"{type(exc).__name__}: {exc}", type(valid[0]).__name__
            )
            return result
    for index, record in enumerate(valid):
        one = db.begin_nested()
        try:
            applied = _apply_one(sctx, handler, [record])
            one.commit()
            result.merge(applied)
        except (WaitFor, NotSupported, SourceUnreachable):
            one.rollback()
            raise
        except Exception as exc:
            one.rollback()
            result.fail(_record_key(record, offset + index + 1), f"{type(exc).__name__}: {exc}",
                        type(record).__name__)  # fmt: skip
    return result


def _pages(sctx: StageContext, handler: CategoryHandler, cursor: dict[str, Any] | None) -> Iterator[Page]:
    if handler.fetch is not None:
        yield from handler.fetch(sctx, cursor)
        return
    adapter, actx = sctx.adapter, sctx.adapter_ctx
    if sctx.sync and sctx.checkpoint is not None:
        try:
            changes = adapter.changes_since(actx, sctx.category, sctx.checkpoint,
                                            source_user_id=sctx.scope.source_user_id)  # fmt: skip
            first = next(changes, None)
        except NotSupported:
            sctx.full_reconciliation = True  # no change detection: a full, idempotent reconciliation
        else:
            if first is not None:
                yield first
                yield from changes
            return
    yield from adapter.iter_records(actx, sctx.category, cursor, source_user_id=sctx.scope.source_user_id)


def load_checkpoint(
    db: Session, source_id: uuid.UUID, source_user_id: str, category: str
) -> MigrationCheckpoint | None:
    return db.scalar(select(MigrationCheckpoint).where(MigrationCheckpoint.source_id == source_id,
                                                       MigrationCheckpoint.source_user_id == source_user_id,
                                                       MigrationCheckpoint.category == category))  # fmt: skip


def save_checkpoint(db: Session, source_id: uuid.UUID, source_user_id: str, category: str, cursor: dict[str, Any], *,
                    job_id: uuid.UUID | None = None, high_water_at: datetime | None = None,
                    change_token: str | None = None) -> None:  # fmt: skip
    """Keep the incremental position of a source user's category (``migration_checkpoints``) for the next sync."""
    stmt = insert(MigrationCheckpoint).values(id=uuid.uuid4(), source_id=source_id, source_user_id=source_user_id,
                                              category=category, cursor=cursor, high_water_at=high_water_at,
                                              change_token=change_token, job_id=job_id, updated_at=utcnow())  # fmt: skip
    db.execute(stmt.on_conflict_do_update(
        index_elements=["source_id", "source_user_id", "category"],
        set_={"cursor": stmt.excluded.cursor, "high_water_at": stmt.excluded.high_water_at,
              "change_token": stmt.excluded.change_token, "job_id": stmt.excluded.job_id,
              "updated_at": stmt.excluded.updated_at}))  # fmt: skip


def _stage_finished(db: Session, job: MigrationJob, row: MigrationJobStage, *, emit: bool) -> None:
    counters = row.counters or {}
    row.state = (
        "completed_with_errors"
        if int(counters.get("failed", 0)) or int(counters.get("review", 0))
        else "completed"
    )
    row.finished_at = utcnow()
    events.stage_changed(db, job, row)
    if emit:
        events.emit(db, "migration.stage_completed", job,
                    {"category": row.category, "stage": row.stage, "state": row.state,
                     "imported": int(counters.get("imported", 0)), "matched": int(counters.get("matched", 0)),
                     "skipped": int(counters.get("skipped", 0)), "failed": int(counters.get("failed", 0)),
                     "review": int(counters.get("review", 0))})  # fmt: skip


def _stage_failed(db: Session, job: MigrationJob, rows: Sequence[MigrationJobStage], message: str) -> None:
    for row in rows:
        if row.state not in STAGE_DONE:
            row.state, row.error, row.finished_at = "failed", safe_message(message), utcnow()
            events.stage_changed(db, job, row)
    if rows:
        last = rows[-1]
        events.emit(db, "migration.stage_completed", job,
                    {"category": last.category, "stage": last.stage, "state": "failed"})  # fmt: skip


def _skip(db: Session, job: MigrationJob, rows: Sequence[MigrationJobStage], reason: str) -> None:
    for row in rows:
        if row.state not in STAGE_DONE:
            row.state, row.error, row.finished_at = "skipped", safe_message(reason), utcnow()
            events.stage_changed(db, job, row)


def _flush_context(job: MigrationJob) -> None:
    ctx = mctx.active()
    if ctx is not None and ctx.job_id == job.id:
        mctx.flush(job, ctx)


def _pipeline(db: Session, job: MigrationJob, plan: MigrationPlan | None, source: MigrationSource, adapter: Adapter,
              actx: AdapterContext, handler: CategoryHandler, rows: dict[str, MigrationJobStage],
              cfg: MigrationSettings) -> str:  # fmt: skip
    category = handler.category
    fetch_row, match_row, apply_row = rows["fetch"], rows["match"], rows["apply"]
    now = utcnow()
    for row in (fetch_row, match_row, apply_row):
        if row.state == "pending":
            row.state, row.started_at = "running", now
            events.stage_changed(db, job, row)
    db.commit()
    options = plans.options(plan, category)
    scopes = _job_scopes(job, category)
    sync = job.kind == "sync"
    size = max(1, min(handler.batch_size or cfg.batch_size, IDENTITY_BATCH_MAX))
    cursor = dict(fetch_row.cursor or {})
    index = int(cursor.get("user_index", 0))
    try:
        while index < len(scopes):
            scope = scopes[index]
            stored = load_checkpoint(db, source.id, scope.source_user_id, category) if sync else None
            sctx = StageContext(db=db, job=job, stage=apply_row, source=source, plan=plan, adapter=adapter,
                                adapter_ctx=actx, category=category, options=options, scope=scope, settings=cfg,
                                sync=sync, checkpoint=stored.cursor if stored is not None else None,
                                run_started_at=job.started_at)  # fmt: skip
            page_cursor = None if sync else cursor.get("next")
            skip = 0 if sync else int(cursor.get("skip") or 0)
            high_water = cursor.get("checkpoint")
            with journal.stage(category, "apply"):
                for page in _pages(sctx, handler, page_cursor):
                    records = list(page.records)[skip:]
                    done = skip
                    skip = 0
                    for start_at in range(0, len(records), size):
                        chunk = records[start_at : start_at + size]
                        result = _batch(sctx, handler, chunk, done)
                        done += len(chunk)
                        _count(fetch_row, {"discovered": len(chunk)})
                        _count(match_row, {"matched": result.matched, "review": result.review,
                                           "rejected": result.rejected})  # fmt: skip
                        _count(apply_row, {"imported": result.imported, "merged": result.merged,
                                           "skipped": result.skipped, "failed": result.failed,
                                           "duplicates_prevented": result.duplicates_prevented,
                                           "bytes": result.bytes})  # fmt: skip
                        _keep_failures(apply_row, result.failures)
                        fetch_row.cursor = {"user_index": index, "next": page_cursor, "skip": done,
                                            "checkpoint": high_water}  # fmt: skip
                        events.emit(db, "migration.records_imported", job,
                                    {"category": category, "stage": "apply", "count": len(chunk),
                                     "imported": result.imported, "matched": result.matched,
                                     "skipped": result.skipped, "failed": result.failed}, source=source)  # fmt: skip
                        _flush_context(job)
                        db.flush()
                        _totals(job)
                        _sample(job)
                        decision = _decide(db, job)
                        events.progress(db, job, apply_row)
                        if decision != "go":
                            return decision
                    if page.checkpoint is not None:
                        high_water = page.checkpoint
                    page_cursor = page.cursor
                    fetch_row.cursor = {"user_index": index, "next": page_cursor, "skip": 0,
                                        "checkpoint": high_water}  # fmt: skip
                    db.commit()
                    if page_cursor is None:
                        break
                if isinstance(high_water, dict):
                    save_checkpoint(db, source.id, scope.source_user_id, category, high_water, job_id=job.id)
                if handler.finish is not None:
                    handler.finish(sctx)
            index += 1
            cursor = {"user_index": index}
            fetch_row.cursor = cursor
            db.commit()
    except NotSupported as exc:
        db.rollback()
        _stage_failed(db, job, (fetch_row, match_row, apply_row), exc.message)
        db.commit()
        return "done"
    for row in (fetch_row, match_row):
        if row.state not in STAGE_DONE:
            _stage_finished(db, job, row, emit=False)
    _stage_finished(db, job, apply_row, emit=True)
    db.commit()
    return "done"


def _step(db: Session, job: MigrationJob, plan: MigrationPlan | None, source: MigrationSource, adapter: Adapter,
          actx: AdapterContext, category: str, row: MigrationJobStage, fn: StepFn,
          cfg: MigrationSettings) -> str:  # fmt: skip
    if row.state == "pending":
        row.state, row.started_at = "running", utcnow()
        events.stage_changed(db, job, row)
        db.commit()
    try:
        while True:
            sctx = StageContext(db=db, job=job, stage=row, source=source, plan=plan, adapter=adapter,
                                adapter_ctx=actx, category=category, options=plans.options(plan, category),
                                scope=UserScope("", job.owner_id), settings=cfg, cursor=row.cursor,
                                run_started_at=job.started_at)  # fmt: skip
            with journal.stage(category, row.stage):
                result = fn(sctx)
            _count(row, result.counters)
            _keep_failures(row, result.failures)
            if result.failures:
                _count(row, {"failed": len(result.failures)} if "failed" not in result.counters else {})
            row.cursor = result.cursor
            _flush_context(job)
            db.flush()
            _totals(job)
            if result.done:
                break
            decision = _decide(db, job)
            events.progress(db, job, row)
            if decision != "go":
                return decision
    except NotSupported as exc:
        db.rollback()
        _stage_failed(db, job, (row,), exc.message)
        db.commit()
        return "done"
    _stage_finished(db, job, row, emit=True)
    db.commit()
    return "done"


def _ensure_stages(db: Session, job: MigrationJob, categories: list[str]) -> list[MigrationJobStage]:
    existing = {(s.category, s.stage): s for s in stages(db, job.id)}
    for category in categories:
        handler = handler_for(category)
        names = handler.stage_names() if handler is not None else PIPELINE
        for name in names:
            if (category, name) not in existing:
                row = MigrationJobStage(job_id=job.id, category=category, stage=name,
                                        position=position(category) * 10 + STAGES.index(name), state="pending",
                                        counters={}, failures=[])  # fmt: skip
                db.add(row)
                existing[(category, name)] = row
    db.flush()
    return sorted(existing.values(), key=lambda s: (s.position, s.stage))


def _totals(job: MigrationJob) -> None:
    """Job counters = the sum of its stages' (kept beside suppressed/deferred tallies)."""
    from sqlalchemy.orm import object_session

    db = object_session(job)
    if db is None:
        return
    rows = db.execute(select(MigrationJobStage.counters).where(MigrationJobStage.job_id == job.id)).scalars()
    totals = dict.fromkeys(STAGE_COUNTERS, 0)
    for counters in rows:
        for key in STAGE_COUNTERS:
            value = (counters or {}).get(key)
            if isinstance(value, int | float):
                totals[key] += int(value)
    job.counters = {**(job.counters or {}), **totals}


def _sample(job: MigrationJob) -> None:
    """A speed measurement after each batch, so the time left builds up whether or not anyone has the job open."""
    from sonara.services.migrate import overview

    counters = job.counters or {}
    processed, moved = counters.get("discovered"), counters.get("bytes")
    overview.record_sample(job.id, int(processed) if isinstance(processed, int | float) else 0,
                           int(moved) if isinstance(moved, int | float) else 0)  # fmt: skip


def _run_categories(db: Session, job: MigrationJob) -> str:
    plan = db.get(MigrationPlan, job.plan_id) if job.plan_id else None
    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    if plan is None or source is None:
        raise Conflict("The plan or its source was removed.", details={"reason": "no_plan"})
    adapter = sources.adapter_of(db, source)
    if not job.intent.get("started"):
        job.intent = {**(job.intent or {}), "started": True}
        events.emit(db, "migration.started", job, source=source)
    wanted = plans.enabled_categories(plan)
    rows = _ensure_stages(db, job, wanted)
    db.commit()
    actx = sources.context(db, source, user_id=job.owner_id)
    report = CapabilityReport.from_json(source.capabilities)
    cfg = settings(db)
    for category in wanted:
        mine = {r.stage: r for r in rows if r.category == category}
        if all(r.state in STAGE_DONE for r in mine.values()):
            continue
        handler = handler_for(category)
        label = INFO[category].label if category in INFO else category
        if handler is None:
            _skip(db, job, list(mine.values()), f"Importing {label.lower()} isn't available on this server.")
            db.commit()
            continue
        support = report.get(category) if report is not None else Support("unknown", "Not checked.")
        if not support.runnable():
            _skip(db, job, list(mine.values()), support.reason or "This source doesn't offer it.")
            db.commit()
            continue
        if any(mine[n].state not in STAGE_DONE for n in PIPELINE if n in mine):
            outcome = _pipeline(db, job, plan, source, adapter, actx, handler, mine, cfg)
            if outcome != "done":
                return outcome
        for name in ("media", "verify"):
            fn = getattr(handler, name)
            if name in mine and fn is not None and mine[name].state not in STAGE_DONE:
                outcome = _step(db, job, plan, source, adapter, actx, category, mine[name], fn, cfg)
                if outcome != "done":
                    return outcome
    return "done"


def _run_kind(db: Session, job: MigrationJob) -> str:
    if job.kind in ("import", "sync"):
        return _run_categories(db, job)
    module_name, attr = KIND_RUNNERS[job.kind]
    runner = getattr(importlib.import_module(module_name), attr)
    outcome = runner(db, job)
    if outcome == "stopped":
        run = _RUN.get()
        return run.stop if run is not None and run.stop else "paused"
    return "done"


def _too_many_running(db: Session, job: MigrationJob) -> bool:
    limit = settings(db).max_concurrent_jobs
    running = db.scalar(select(func.count()).select_from(MigrationJob).where(
        MigrationJob.state.in_(("running", "pausing", "cancelling")), MigrationJob.id != job.id,
        MigrationJob.step.notin_(("validate", "discover", "preview"))))  # fmt: skip
    return int(running or 0) >= limit


def _park(db: Session, job: MigrationJob, reason: str, retry_at: datetime | None, detail: str | None) -> None:
    """Park a job ``waiting``. The hook event (and, for a limit, the notification) goes out only when the wait is new:
    a step polling the same wait again (a storage copy whose progress moved on, a scan, a full location) parks
    silently, whatever its detail says now (``intent.parked``, cleared by :func:`wake` and :func:`resume`)."""
    text_ = safe_message(detail, 300) if detail else None
    intent = dict(job.intent or {})
    same = (intent.get("parked") or {}).get("reason") == reason
    job.state, job.waiting_for, job.next_attempt_at, job.worker_id = "waiting", reason, retry_at, None
    intent["parked"] = {"reason": reason, "detail": text_}
    if text_:
        intent["waiting_detail"] = text_
    job.intent = intent
    db.flush()
    if not same:
        if reason in ("quota", "budget"):
            events.emit(db, "migration.quota_reached", job, {"quota": reason})
            events.notify(db, job, "quota_reached")
        else:
            events.emit(db, "migration.paused", job, {"reason": reason})
    events.job_changed(db, job)


def _unpark(job: MigrationJob) -> None:
    if (job.intent or {}).get("parked"):
        job.intent = {k: v for k, v in (job.intent or {}).items() if k != "parked"}


def run(job_id: uuid.UUID, *, worker_id: str | None = None) -> str:
    """Celery entry point: claim the job, run its preview or its work, settle the outcome. Returns the state."""
    from sonara.db.session import session_scope

    _load_handlers()
    with session_scope() as db:
        claimed = db.execute(
            update(MigrationJob).where(MigrationJob.id == job_id, MigrationJob.state == "queued")
            .values(state="running", worker_id=worker_id, heartbeat_at=utcnow(),
                    started_at=func.coalesce(MigrationJob.started_at, utcnow()), attempts=MigrationJob.attempts + 1)
            .returning(MigrationJob.id)
        ).scalar()  # fmt: skip
        if claimed is None:
            return "skipped"
        job = db.get(MigrationJob, job_id)
        assert job is not None
        events.job_changed(db, job)
    with session_scope() as db:
        job = db.get(MigrationJob, job_id)
        assert job is not None
        return _execute(db, job)


def _execute(db: Session, job: MigrationJob) -> str:
    job_id = job.id
    token = _RUN.set(_Run(job_id=job_id, started=time.monotonic()))
    try:
        with inside_origin((job.params or {}).get("origin")):
            if job.step in (None, "validate", "discover", "preview"):
                with mctx.inside(job):
                    _preview(db, job)
                return job.state
            if _too_many_running(db, job):
                _park(db, job, "resources", utcnow() + RETRY_WAIT, "Other migrations are running.")
                return "waiting"
            with source_lock(job.source_id) as locked:
                if not locked:
                    _park(
                        db,
                        job,
                        "source",
                        utcnow() + RETRY_WAIT,
                        "Another migration of this source is running.",
                    )
                    return "waiting"
                _protect_import(db, job)
                with mctx.inside(job):
                    outcome = _run_kind(db, job)
                    _flush_context(job)
            return _settle(db, job, outcome)
    except WaitFor as wait:
        db.rollback()
        _park(db, job, wait.reason, wait.retry_at, wait.detail)
        return "waiting"
    except SourceUnreachable as exc:
        db.rollback()
        waits = int((job.intent or {}).get("source_waits", 0)) + 1
        if waits > MAX_SOURCE_WAITS or job.step in ("validate", "discover", "preview"):
            _fail(job_id, safe_message(exc.message))
            return "failed"
        job.intent = {**(job.intent or {}), "source_waits": waits}
        _park(db, job, "source", utcnow() + SOURCE_RETRY, exc.message)
        return "waiting"
    except SonaraError as exc:
        db.rollback()
        _fail(job_id, safe_message(exc.message))
        return "failed"
    except Exception as exc:
        db.rollback()
        logger.exception("migration job failed", extra={"job_id": str(job_id)})
        _fail(job_id, safe_message(f"{type(exc).__name__}: {exc}"))
        raise
    finally:
        _RUN.reset(token)


def _protect_import(db: Session, job: MigrationJob) -> None:
    """Sonara Vault: an import's first run starts from a recent database point (``migration.import``, best effort by
    default; required: the import doesn't start without one)."""
    if job.kind != "import" or (job.intent or {}).get("vault_operation_id"):
        return
    from sonara.services.vault import protection

    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    operation = protection.guard(db, "migration.import", actor_id=job.approved_by_id or job.owner_id,
                                 origin="migration", entities=[("migration_job", str(job.id))],
                                 summary=f"Importing from “{source.name}”" if source is not None
                                 else "Importing from another music app")  # fmt: skip
    job.intent = {**(job.intent or {}), "vault_operation_id": str(operation.id)}
    db.flush()


def _finish_protection(db: Session, job: MigrationJob, status: str, error: str | None = None) -> None:
    operation_id = (job.intent or {}).get("vault_operation_id")
    if operation_id:
        from sonara.services.vault import protection

        protection.finish(db, uuid.UUID(str(operation_id)), status=status, error=error)


def _settle(db: Session, job: MigrationJob, outcome: str) -> str:
    if outcome == "paused":
        job.state, job.worker_id = "paused", None
        db.flush()
        events.emit(db, "migration.paused", job, {"reason": "person"})
        events.job_changed(db, job)
        return "paused"
    if outcome == "cancelled":
        job.state, job.finished_at, job.worker_id = "cancelled", utcnow(), None
        _totals(job)
        _finish_protection(db, job, "failed", "The import was cancelled.")
        db.flush()
        events.job_changed(db, job)
        return "cancelled"
    if outcome == "handoff":
        job.state, job.worker_id, job.heartbeat_at = "queued", None, utcnow()
        db.flush()
        _enqueue(db, job)
        return "queued"
    return _finalize(db, job)


def _basic_report(
    db: Session, job: MigrationJob, rows: list[MigrationJobStage], reviews: int
) -> dict[str, Any]:
    """The report the engine writes itself (MP's ``reports.build`` replaces it with the full §54.42 document)."""
    return {"generated_at": utcnow().isoformat(), "state": job.state, "kind": job.kind,
            "counters": dict(job.counters or {}), "open_reviews": reviews,
            "stages": [{"category": r.category, "stage": r.stage, "state": r.state, "counters": r.counters,
                        "failures": len(r.failures or []), "error": r.error} for r in rows],
            "journal": journal.summary(db, job.id)}  # fmt: skip


def _finalize(db: Session, job: MigrationJob) -> str:
    rows = stages(db, job.id)
    _totals(job)
    totals = job.counters or {}
    reviews = open_reviews(db, job.id)
    ran = [r for r in rows if r.state != "skipped"]
    failed_rows = [r for r in rows if r.state == "failed"]
    partial = (failed_rows or any(r.state in ("completed_with_errors", "skipped") for r in rows)
               or int(totals.get("failed", 0)) or reviews)  # fmt: skip
    if job.kind in ("import", "sync") and ((ran and len(failed_rows) == len(ran)) or not ran):
        state = "failed"
        job.error = (
            failed_rows[0].error if failed_rows else "Nothing in this migration could run on this server."
        )
    elif job.kind in ("import", "sync") and partial:
        state = "completed_with_errors"
    elif job.kind == "rollback":
        state = "rolled_back"
    else:
        state = "completed"
    job.state, job.step, job.finished_at, job.worker_id = state, "finalize", utcnow(), None
    _finish_protection(
        db, job, "failed" if state == "failed" else "completed", job.error if state == "failed" else None
    )
    job.report = _basic_report(db, job, rows, reviews)
    try:
        from sonara.services.migrate import reports

        with db.begin_nested():
            job.report = reports.build(db, job)
    except NotSupported:
        pass
    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    if source is not None:
        credentials.remove_after_completion(db, source.id)
        hours = settings(db).upload_retention_hours
        uploads.release(db, list(source.upload_ids or []), utcnow() + timedelta(hours=hours))
    db.flush()
    # Sonara Time Machine (Phase 41): one history_import_completed per person whose history changed, the rollup
    # rebuild queued (outside the import's context: a summary, never per item; TX7)
    from sonara.services.timemachine import imports as timemachine_imports

    timemachine_imports.import_completed(db, job)
    payload = {"imported": int(totals.get("imported", 0)), "matched": int(totals.get("matched", 0)),
               "skipped": int(totals.get("skipped", 0))}  # fmt: skip
    if job.kind == "sync" and state != "failed":
        removed = int(
            (job.counters or {}).get("removed_at_source", 0)
        )  # reports.build counts them at finalize
        # updated: what already existed in Sonara and took the source's changes (the stages' "merged" counter)
        events.emit(db, "migration.sync_completed", job,
                    {"imported": payload["imported"], "updated": int(totals.get("merged", 0)),
                     "removed_at_source": removed}, source=source)  # fmt: skip
    if job.kind == "rollback":
        pass  # MP's runner sends migration.rollback_completed with its counts
    elif job.kind == "export_bundle":
        # an export imports nothing: no migration.completed, and its own wording linking to the Exports page
        events.notify_export(db, job, state)
    elif state == "completed":
        events.emit(
            db,
            "migration.completed",
            job,
            {**payload, "duplicates_prevented": int(totals.get("duplicates_prevented", 0))},
            source=source,
        )
        events.notify(db, job, "completed")
    elif state == "completed_with_errors":
        events.emit(
            db,
            "migration.partially_completed",
            job,
            {**payload, "failed": int(totals.get("failed", 0)), "review": reviews},
            source=source,
        )
        events.notify(db, job, "partially_completed")
    elif state == "failed":
        events.emit(db, "migration.failed", job, {"step": "apply", "error": safe_message(job.error or "")},
                    source=source)  # fmt: skip
        events.notify(db, job, "failed")
    if reviews and state != "failed":
        categories, kinds = open_review_groups(db, job.id)
        events.emit(db, "migration.match_required", job,
                    {"review_items": reviews, "categories": categories, "kinds": kinds}, source=source)  # fmt: skip
    events.job_changed(db, job)
    events.progress(db, job, final=True)
    return state


def _fail(job_id: uuid.UUID, error: str) -> None:
    from sonara.db.session import session_scope

    with session_scope() as db:
        db.execute(update(MigrationJob).where(MigrationJob.id == job_id,
                                              MigrationJob.state.in_(("running", "pausing", "cancelling")))
                   .values(state="failed", error=error, finished_at=utcnow(), worker_id=None))  # fmt: skip
        job = db.get(MigrationJob, job_id)
        if job is not None and job.state == "failed":
            _finish_protection(db, job, "failed", error)
            if job.kind == "export_bundle":
                events.notify_export(db, job, "failed")
            else:
                events.emit(db, "migration.failed", job, {"step": job.step, "error": error})
                events.notify(db, job, "failed")
            events.job_changed(db, job)


def reconcile(db: Session) -> int:
    """Scheduler tick: requeue running jobs whose worker stopped sending heartbeats (failing them after
    :data:`MAX_ATTEMPTS`), settle pausing/cancelling ones whose worker died, send lost queued jobs again, queue waiting
    jobs whose time came and cancel previews nobody approved for :data:`READY_CANCEL_AFTER`. Cheap when idle."""
    now = utcnow()
    count = 0
    stale = list(db.scalars(select(MigrationJob).where(
        MigrationJob.state.in_(("running", "pausing", "cancelling")), MigrationJob.heartbeat_at < now - STALE_AFTER,
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in stale:
        count += 1
        if job.state == "pausing":
            job.state, job.worker_id = "paused", None
        elif job.state == "cancelling":
            job.state, job.worker_id, job.finished_at = "cancelled", None, now
        elif job.attempts >= MAX_ATTEMPTS:
            job.state, job.worker_id, job.finished_at = "failed", None, now
            job.error = "The worker stopped too many times."
            if job.kind == "export_bundle":
                events.notify_export(db, job, "failed")
            else:
                events.emit(db, "migration.failed", job, {"step": job.step, "error": job.error})
                events.notify(db, job, "failed")
        else:
            job.state, job.worker_id, job.heartbeat_at = "queued", None, now
            _enqueue(db, job)
    lost = list(db.scalars(select(MigrationJob).where(
        MigrationJob.state == "queued", MigrationJob.updated_at < now - STALE_AFTER,
        (MigrationJob.heartbeat_at.is_(None)) | (MigrationJob.heartbeat_at < now - STALE_AFTER),
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in lost:
        count += 1
        job.heartbeat_at = now
        _enqueue(db, job)
    due = list(db.scalars(select(MigrationJob).where(
        MigrationJob.state == "waiting", MigrationJob.next_attempt_at.isnot(None), MigrationJob.next_attempt_at <= now,
    ).with_for_update(skip_locked=True)))  # fmt: skip
    for job in due:
        count += 1
        job.state, job.waiting_for, job.next_attempt_at, job.heartbeat_at = "queued", None, None, now
        _enqueue(db, job)
    expired = db.execute(update(MigrationJob).where(
        MigrationJob.state == "ready", MigrationJob.preview_expires_at < now - READY_CANCEL_AFTER,
    ).values(state="cancelled", error="The preview expired before anyone approved it.", finished_at=now)
        .returning(MigrationJob.id)).all()  # fmt: skip
    return count + len(expired)


__all__ = ["BATCH_MAX", "HANDLER_MODULES", "IDENTITY_BATCH_MAX", "KIND_RUNNERS", "LOCK_NAMESPACE", "PREVIEW_TTL",
           "QUEUE", "RUN_BUDGET_S", "TASK", "ApplyFn", "BatchResult", "CategoryHandler", "EstimateFn", "FetchFn",
           "FinishFn", "ItemFailure", "MatchFn", "PreviewContext", "RollbackFn", "RollbackOutcome", "StageContext",
           "StepFn", "StepResult", "UserScope", "WaitFor", "approval_check", "approve", "can_approve", "can_control",
           "can_see", "cancel", "check_fresh", "create_job", "create_kind_job", "get_job", "handler_for", "handlers",
           "job_key", "keep_going", "list_jobs", "load_checkpoint", "pause", "reconcile", "register_category",
           "request_preview", "resume", "retry", "run", "save_checkpoint", "source_lock", "stages", "start",
           "unregister_category", "wake"]  # fmt: skip
