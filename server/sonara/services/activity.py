"""What Sonara is doing in the background, for the activity button in the top bar.

Each section is shown only to the people who can already see it elsewhere: downloads to people who can request them
(the downloads page lists everyone's), library scans to people who can start one, Inbox sorting to library managers,
backups to administrators. Imports, subscription syncs and compilation imports are the person's own; automations are
the runs of their own workflows (and of system workflows for people who manage automations), with the approvals they
can decide. Storage jobs (migrations, replication, failed integrity checks) are for people who manage storage.
Counts only, read in a few small queries, because the button polls while something is running.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    CompilationImport,
    DownloadJob,
    FlowApproval,
    FlowExecution,
    FlowWorkflow,
    ImportBatch,
    InboxRun,
    LibraryScan,
    SourceSubscription,
    SourceSyncRun,
    StorageLocation,
    StorageMigrationJob,
    StorageReplicationJob,
    User,
    VaultJob,
    VaultRecoveryPoint,
)

# "Finished" and "failed" count what ended in the last day.
RECENT = timedelta(hours=24)
SECTIONS = (
    "downloads",
    "scans",
    "imports",
    "subscriptions",
    "inbox",
    "compilations",
    "automations",
    "backups",
    "storage",
)


def _section(key: str, **values: Any) -> dict[str, Any]:
    section: dict[str, Any] = {
        "key": key, "running": 0, "queued": 0, "waiting": 0, "attention": 0, "failed_recent": 0,
        "finished_recent": 0, "current": None, "current_detail": None, "progress": None, "items_done": None,
        "paused": False, "last_finished_at": None,
    }  # fmt: skip
    section.update(values)
    return section


def _by_state(db: Session, column: Any, *where: Any) -> dict[str, int]:
    stmt = select(column, func.count()).group_by(column)
    if where:
        stmt = stmt.where(*where)
    return {str(state): int(n) for state, n in db.execute(stmt).all()}


def _progress(done: int, total: int) -> float | None:
    return min(1.0, done / total) if total > 0 else None


def downloads(db: Session, user: User, since: datetime) -> dict[str, Any]:
    from sonara.services import acquisition

    states = _by_state(
        db, DownloadJob.state, DownloadJob.state.notin_(("completed", "failed", "cancelled", "skipped"))
    )
    recent = _by_state(db, DownloadJob.state, DownloadJob.finished_at > since,
                       DownloadJob.state.in_(("completed", "failed")))  # fmt: skip
    current = db.scalars(
        select(DownloadJob)
        .where(DownloadJob.state.in_(acquisition.RUNNING_STATES))
        .order_by(DownloadJob.started_at.asc().nulls_last(), DownloadJob.created_at)
        .limit(1)
    ).first()
    awaiting = states.get("awaiting_approval", 0)
    return _section(
        "downloads",
        running=sum(states.get(s, 0) for s in acquisition.RUNNING_STATES),
        queued=states.get("queued", 0),
        waiting=awaiting + states.get("paused", 0),
        attention=awaiting if user.has_permission("acquisition.approve") else 0,
        failed_recent=recent.get("failed", 0),
        finished_recent=recent.get("completed", 0),
        current=(current.title or current.source_id) if current else None,
        current_detail=current.artist if current else None,
        progress=current.progress if current else None,
        paused=acquisition.settings(db).paused,
    )


def scans(db: Session, since: datetime) -> dict[str, Any]:
    active = list(
        db.scalars(
            select(LibraryScan)
            .where(LibraryScan.state.in_(("queued", "running")))
            .order_by(LibraryScan.created_at)
        )
    )
    current = next((s for s in active if s.state == "running"), None)
    recent = _by_state(db, LibraryScan.state, LibraryScan.finished_at > since)
    last = db.scalar(select(func.max(LibraryScan.finished_at)))
    return _section(
        "scans",
        running=sum(1 for s in active if s.state == "running"),
        queued=sum(1 for s in active if s.state == "queued"),
        failed_recent=recent.get("failed", 0),
        finished_recent=recent.get("completed", 0),
        # no library: every library is being scanned
        current=current.library_root.name if current and current.library_root else None,
        current_detail=current.sub_path if current else None,
        items_done=current.files_seen if current else None,
        last_finished_at=last,
    )


def imports(db: Session, user: User, since: datetime) -> dict[str, Any]:
    active = list(
        db.scalars(
            select(ImportBatch)
            .where(ImportBatch.owner_id == user.id, ImportBatch.state.in_(("queued", "matching")))
            .order_by(ImportBatch.created_at)
        )
    )
    current = next((b for b in active if b.state == "matching"), None)
    recent = _by_state(
        db, ImportBatch.state, ImportBatch.owner_id == user.id, ImportBatch.finished_at > since
    )
    return _section(
        "imports",
        running=sum(1 for b in active if b.state == "matching"),
        queued=sum(1 for b in active if b.state == "queued"),
        failed_recent=recent.get("failed", 0),
        finished_recent=recent.get("ready", 0) + recent.get("applied", 0),
        current=current.name if current else None,
        progress=_progress(
            current.matched + current.review + current.unmatched + current.skipped, current.total
        )
        if current
        else None,
    )


def subscriptions(db: Session, user: User, since: datetime) -> dict[str, Any]:
    own = SourceSyncRun.subscription_id.in_(
        select(SourceSubscription.id).where(SourceSubscription.owner_id == user.id)
    )
    states = _by_state(db, SourceSyncRun.state, own, SourceSyncRun.state.in_(("queued", "running")))
    recent = _by_state(db, SourceSyncRun.state, own, SourceSyncRun.finished_at > since)
    current = db.scalar(
        select(SourceSubscription.name)
        .join(SourceSyncRun, SourceSyncRun.subscription_id == SourceSubscription.id)
        .where(own, SourceSyncRun.state == "running")
        .order_by(SourceSyncRun.started_at)
        .limit(1)
    )
    return _section(
        "subscriptions",
        running=states.get("running", 0),
        queued=states.get("queued", 0),
        failed_recent=recent.get("failed", 0),
        finished_recent=recent.get("completed", 0),
        current=current,
    )


def inbox(db: Session, since: datetime) -> dict[str, Any]:
    states = _by_state(db, InboxRun.status, InboxRun.status.in_(("queued", "running")))
    recent = _by_state(db, InboxRun.status, InboxRun.finished_at > since)
    return _section(
        "inbox",
        running=states.get("running", 0),
        queued=states.get("queued", 0),
        failed_recent=recent.get("failed", 0),
        finished_recent=recent.get("completed", 0),
        last_finished_at=db.scalar(select(func.max(InboxRun.finished_at))),
    )


def compilations(db: Session, user: User, since: datetime) -> dict[str, Any]:
    mine = CompilationImport.user_id == user.id
    current = db.scalars(
        select(CompilationImport)
        .where(mine, CompilationImport.status == "processing")
        .order_by(CompilationImport.started_at.asc().nulls_last())
        .limit(1)
    ).first()
    running = (
        db.scalar(
            select(func.count())
            .select_from(CompilationImport)
            .where(mine, CompilationImport.status == "processing")
        )
        or 0
    )
    recent = _by_state(db, CompilationImport.status, mine, CompilationImport.finished_at > since)
    return _section(
        "compilations",
        running=int(running),
        failed_recent=recent.get("failed", 0),
        finished_recent=recent.get("completed", 0),
        current=current.name if current else None,
    )


def automations(db: Session, user: User, since: datetime) -> dict[str, Any]:
    from sonara.services.flow import engine

    owners = [FlowWorkflow.owner_id == user.id]
    if user.has_permission("flow.manage"):
        owners.append(FlowWorkflow.owner_id.is_(None))  # system workflows
    workflows = select(FlowWorkflow.id).where(or_(*owners))
    mine = FlowExecution.workflow_id.in_(workflows)
    states = _by_state(db, FlowExecution.state, mine,
                       FlowExecution.state.in_(("pending", "running", "waiting", "awaiting_approval")))  # fmt: skip
    recent = _by_state(db, FlowExecution.state, mine, FlowExecution.finished_at > since)
    current = db.scalar(
        select(FlowWorkflow.name)
        .join(FlowExecution, FlowExecution.workflow_id == FlowWorkflow.id)
        .where(mine, FlowExecution.state == "running")
        .order_by(FlowExecution.started_at.asc().nulls_last())
        .limit(1)
    )
    pending = db.scalars(select(FlowApproval).where(FlowApproval.state == "pending").limit(500))
    return _section(
        "automations",
        running=states.get("running", 0),
        queued=states.get("pending", 0),
        waiting=states.get("waiting", 0) + states.get("awaiting_approval", 0),
        attention=sum(1 for approval in pending if engine.can_decide(user, approval)),
        failed_recent=recent.get("failed", 0) + recent.get("timed_out", 0),
        finished_recent=recent.get("completed", 0) + recent.get("partial", 0),
        current=current,
    )


def backups(db: Session, since: datetime) -> dict[str, Any]:
    """Sonara Vault's backup jobs (Phase 40) and the recovery points they finished."""
    states = _by_state(db, VaultJob.status, VaultJob.kind == "backup",
                       VaultJob.status.in_(("queued", "running", "waiting", "paused")))  # fmt: skip
    recent = _by_state(db, VaultRecoveryPoint.status, VaultRecoveryPoint.completed_at > since,
                       VaultRecoveryPoint.kind != "legacy")  # fmt: skip
    failed = db.scalar(select(func.count()).select_from(VaultJob).where(
        VaultJob.kind == "backup", VaultJob.status == "failed", VaultJob.finished_at > since)) or 0  # fmt: skip
    last = db.scalar(select(func.max(VaultRecoveryPoint.completed_at)).where(
        VaultRecoveryPoint.status.in_(("complete", "partial"))))  # fmt: skip
    return _section(
        "backups",
        running=states.get("running", 0),
        queued=states.get("queued", 0),
        waiting=states.get("waiting", 0),
        paused=states.get("paused", 0) > 0,
        failed_recent=int(failed),
        finished_recent=recent.get("complete", 0) + recent.get("partial", 0),
        last_finished_at=last,
    )


def _storage_current(db: Session, job: StorageMigrationJob | StorageReplicationJob) -> str:
    """What a running storage job does, in words: "Moving 1,204 files to Archive"."""
    destination = (
        db.get(StorageLocation, job.destination_location_id) if job.destination_location_id else None
    )
    where = destination.name if destination is not None else "a deleted location"
    files = f"{job.items_total:,} file" + ("" if job.items_total == 1 else "s")
    if isinstance(job, StorageMigrationJob):
        if job.state == "rolling_back":
            return f"Putting back {files} moved to {where}"
        return f"Moving {files} to {where}"
    return f"Copying {files} to {where}"


def storage(db: Session, since: datetime) -> dict[str, Any]:
    from sonara.services.storage.jobs import integrity

    running = queued = failed = finished = 0
    current: StorageMigrationJob | StorageReplicationJob | None = None
    models: tuple[Any, ...] = (StorageMigrationJob, StorageReplicationJob)
    for model in models:
        active: list[Any] = list(db.scalars(select(model).where(model.state.in_(
            ("estimating", "scheduled", "running", "pausing", "rolling_back"))).order_by(model.created_at)))  # fmt: skip
        working = [j for j in active if j.state in ("running", "pausing", "rolling_back") and j.worker_id]
        running += len(working)
        queued += len(active) - len(working)
        if working and (current is None or (working[0].started_at or working[0].created_at) <
                        (current.started_at or current.created_at)):  # fmt: skip
            current = working[0]
        recent = _by_state(db, model.state, model.finished_at > since)
        failed += recent.get("failed", 0) + recent.get("completed_with_errors", 0)
        finished += recent.get("completed", 0) + recent.get("rolled_back", 0)
    return _section(
        "storage",
        running=running,
        queued=queued,
        attention=integrity.failures_since(db, since),
        failed_recent=failed,
        finished_recent=finished,
        current=_storage_current(db, current) if current is not None else None,
        progress=_progress(current.bytes_done, current.bytes_total) if current is not None else None,
        items_done=current.items_done if current is not None else None,
    )


def summary(db: Session, user: User) -> dict[str, Any]:
    since = utcnow() - RECENT
    sections: list[dict[str, Any]] = []
    if user.has_permission("acquisition.request"):
        sections.append(downloads(db, user, since))
    if user.has_permission("library.scan"):
        sections.append(scans(db, since))
    if user.has_permission("imports.create"):
        sections += [imports(db, user, since), subscriptions(db, user, since), compilations(db, user, since)]
    if user.has_permission("library.manage"):
        sections.append(inbox(db, since))
    # (like the Flow pages, which people without these don't open, approvals included)
    if user.has_permission("flow.use") or user.has_permission("flow.manage"):
        sections.append(automations(db, user, since))
    if user.has_permission("system.manage"):
        sections.append(backups(db, since))
    if user.has_permission("storage.manage"):
        sections.append(storage(db, since))
    sections.sort(key=lambda s: SECTIONS.index(s["key"]))
    return {
        "active": sum(s["running"] + s["queued"] for s in sections),
        "attention": sum(s["attention"] for s in sections),
        "sections": sections,
    }
