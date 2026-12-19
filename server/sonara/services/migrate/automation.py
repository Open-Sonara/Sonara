"""Automation after a migration (builder MC; decisions §9, spec §54.47): the ``defer`` policy's storage, the follow-up
automation preview and its approval, the direct gates' shared questions, and the ``automation`` category (workflows
from Sonara bundles).

* :func:`defer` is called by Flow intake (``flow/intake._migration_gate``) for Flow-bound events under the ``defer``
  policy. It keeps the event in ``migration_deferred_events`` (at most :data:`MAX_DEFERRED` per job; past that the
  event is only counted) and returns True. Never an unprocessed ``flow_events`` row: those are re-sent after 120 s
  (MX3).
* :func:`followup_preview` says which workflows would receive how many of the job's deferred events (and what those
  workflows do: acquire, replicate, monitor, notify), what was suppressed, and which imported monitoring still waits
  paused. :func:`followup_approve` replays the chosen events into Flow intake (``intake.record``) with the migration
  marker (``payload.migration`` with ``replayed: true`` and the chosen ``workflow_ids``, so only those workflows run),
  at most :data:`REPLAY_PER_CALL` per call, and sets ``followup_reviewed_at``. ``migration.manage`` approves any
  workflow; a person without it approves only workflows they own (decisions §9).
* The direct gates (decisions §9) that don't pass through ``hooks.emit``: :func:`unreviewed_jobs` (approved import and
  sync jobs into a person's account whose follow-up nobody reviewed), :func:`followup_pending` (such a job imported
  data automation reacts to: the discovery rules skip the person meanwhile), and the SQL clauses
  :func:`imported_favorite` / :func:`imported_follow` (favorites and follows those jobs created: automatic
  enrollment and the music video "liked" pass leave them out). :func:`has_imported_listening` tells enrollment to
  count native listening only.

The journal keys the gates recognize: ``favorites`` rows as ``<user_id>:<entity_type>:<entity_id>`` (the table's
primary key, ``journal.target_key``), ``followed_artists`` rows by id.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Integer, String, cast, delete, exists, func, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    FlowTrigger,
    FlowWorkflow,
    FlowWorkflowVersion,
    MigrationDeferredEvent,
    MigrationJob,
    MigrationJobStage,
    MigrationJournalEntry,
    User,
)
from sonara.services.flow.context import MigrationContext

MAX_DEFERRED = 50_000
REPLAY_PER_CALL = 5_000
PENDING_KINDS = ("import", "sync")
# a follow-up can be reviewed once the job stopped writing (a rolled-back job has nothing left to follow up)
REVIEWABLE_STATES = ("completed", "completed_with_errors", "failed", "cancelled")
# categories whose imported rows automation reacts to (enrollment, discovery, auto-acquire, monitoring)
FEEDING_CATEGORIES = ("favorites", "follows", "ratings", "history", "play_counts", "playlists", "smart_playlists",
                      "wishlist", "collections", "monitoring")  # fmt: skip
MAX_SELECTED = 200
_CACHE_S = 60.0
_counts: dict[uuid.UUID, tuple[float, int]] = {}
_lock = threading.Lock()


# --- deferring (called by Flow intake) ----------------------------------------------------------------------------


def _stored(db: Session, job_id: uuid.UUID) -> int:
    """How many events the job keeps (cached per process for a minute: intake asks once per event)."""
    now = time.monotonic()
    with _lock:
        cached = _counts.get(job_id)
        if cached is not None and now - cached[0] < _CACHE_S:
            return cached[1]
    count = int(db.scalar(select(func.count()).select_from(MigrationDeferredEvent)
                          .where(MigrationDeferredEvent.job_id == job_id)) or 0)  # fmt: skip
    with _lock:
        if len(_counts) > 1000:
            _counts.clear()
        _counts[job_id] = (now, count)
    return count


def _bump(job_id: uuid.UUID, stored: int) -> None:
    with _lock:
        _counts[job_id] = (_counts.get(job_id, (time.monotonic(), 0))[0], stored + 1)


def defer(db: Session, ctx: MigrationContext, event_type: str, payload: dict[str, Any],
          user_id: uuid.UUID | None) -> bool:  # fmt: skip
    """Keep a Flow-bound event for the follow-up preview; True when kept (or counted past the cap)."""
    from sonara.services.flow import expr

    stored = _stored(db, ctx.job_id)
    if stored >= MAX_DEFERRED:
        return True  # counted only (intake adds it to the job's deferred tally)
    row = MigrationDeferredEvent(job_id=ctx.job_id, event_type=event_type[:64], user_id=user_id,
                                 payload=expr.to_json(dict(payload)))  # fmt: skip
    with db.begin_nested():
        db.add(row)
        db.flush()
    _bump(ctx.job_id, stored)
    return True


# --- whose follow-up is pending (the direct gates) ----------------------------------------------------------------


def _in_job(user_id: uuid.UUID) -> Any:
    """A WHERE clause: the job writes into this person's account (owner, or a mapped user of its approval)."""
    return or_(MigrationJob.owner_id == user_id,
               MigrationJob.params["users"].contains([{"user_id": str(user_id)}]))  # fmt: skip


def unreviewed_jobs(db: Session, user_id: uuid.UUID) -> list[uuid.UUID]:
    """Approved import and sync jobs into this person's account whose follow-up nobody reviewed yet (running ones
    too: what they import is held back from the daily passes from the start)."""
    return list(db.scalars(select(MigrationJob.id).where(
        MigrationJob.kind.in_(PENDING_KINDS), MigrationJob.approved_at.isnot(None),
        MigrationJob.followup_reviewed_at.is_(None), MigrationJob.state.notin_(("rolled_back", "rolling_back")),
        _in_job(user_id))))  # fmt: skip


def followup_pending(db: Session, user_id: uuid.UUID) -> bool:
    """Whether a finished migration into this person's account still waits for its follow-up review."""
    jobs = unreviewed_jobs(db, user_id)
    if not jobs:
        return False
    imported = func.coalesce(cast(MigrationJobStage.counters["imported"].astext, Integer), 0) + func.coalesce(
        cast(MigrationJobStage.counters["merged"].astext, Integer), 0)  # fmt: skip
    return bool(db.scalar(select(exists().where(
        MigrationJobStage.job_id.in_(jobs), MigrationJobStage.category.in_(FEEDING_CATEGORIES), imported > 0))))  # fmt: skip


def imported_favorite(db: Session, user_id: uuid.UUID, favorite: Any) -> Any:
    """A WHERE clause over ``favorites`` (``favorite`` the mapped class or an alias): created by one of the person's
    unreviewed jobs. None when they have none (no extra condition)."""
    jobs = unreviewed_jobs(db, user_id)
    if not jobs:
        return None
    key = func.concat(
        cast(favorite.user_id, String), ":", favorite.entity_type, ":", cast(favorite.entity_id, String)
    )
    return exists().where(MigrationJournalEntry.job_id.in_(jobs), MigrationJournalEntry.target_table == "favorites",
                          MigrationJournalEntry.op == "created", MigrationJournalEntry.target_id == key)  # fmt: skip


def imported_follow(db: Session, user_id: uuid.UUID, follow: Any) -> Any:
    """A WHERE clause over ``followed_artists``: created by one of the person's unreviewed jobs (None: none)."""
    jobs = unreviewed_jobs(db, user_id)
    if not jobs:
        return None
    return exists().where(MigrationJournalEntry.job_id.in_(jobs),
                          MigrationJournalEntry.target_table == "followed_artists",
                          MigrationJournalEntry.op == "created",
                          MigrationJournalEntry.target_id == cast(follow.id, String))  # fmt: skip


def has_imported_listening(db: Session, user_id: uuid.UUID) -> bool:
    """Whether the person has imported listening (history rows with an origin, or imported play counts): their
    statistics then mix in imported plays, and automatic enrollment counts native listening only."""
    from sonara.models import ImportedPlayStatistic, ListeningEvent, TimeMachineDay

    return bool(db.scalar(select(or_(
        exists().where(ListeningEvent.user_id == user_id, ListeningEvent.origin.isnot(None)),
        exists().where(TimeMachineDay.user_id == user_id, TimeMachineDay.sealed, TimeMachineDay.source_key != "native"),
        exists().where(ImportedPlayStatistic.user_id == user_id)))))  # fmt: skip


# --- the follow-up preview ----------------------------------------------------------------------------------------


def _manage(user: User) -> bool:
    return user.has_permission("migration.manage")


def _groups(db: Session, job: MigrationJob) -> list[tuple[str, uuid.UUID | None, int]]:
    """Pending (not replayed) deferred events per (event type, person)."""
    rows = db.execute(select(MigrationDeferredEvent.event_type, MigrationDeferredEvent.user_id, func.count())
                      .where(MigrationDeferredEvent.job_id == job.id, MigrationDeferredEvent.replayed_at.is_(None))
                      .group_by(MigrationDeferredEvent.event_type, MigrationDeferredEvent.user_id)).all()  # fmt: skip
    return [(str(t), u, int(n)) for t, u, n in rows]


def _effects(db: Session, workflow: FlowWorkflow) -> dict[str, bool]:
    """What a workflow's published version can do: acquire, replicate, monitor, notify, or something destructive."""
    from sonara.services.flow import nodes

    graph = db.scalar(select(FlowWorkflowVersion.graph).where(FlowWorkflowVersion.workflow_id == workflow.id,
                                                              FlowWorkflowVersion.number == workflow.current_version))  # fmt: skip
    out = {"acquires": False, "replicates": False, "monitors": False, "notifies": False, "destructive": False}
    for node in (graph or {}).get("nodes") or []:
        type_name = str((node or {}).get("type") or "")
        if not type_name.startswith("action."):
            continue
        node_type = nodes.get(type_name, db)
        if (node_type is not None and node_type.quota == "acquisition") or any(
            w in type_name for w in ("acquire", "download", "wishlist")
        ):
            out["acquires"] = True
        if "replicat" in type_name:
            out["replicates"] = True
        if "monitor" in type_name or type_name.startswith(("action.watch.", "action.collections.enroll")):
            out["monitors"] = True
        if "notif" in type_name or type_name.endswith(".notify"):
            out["notifies"] = True
        if node_type is not None and node_type.destructive:
            out["destructive"] = True
    return out


def _receivers(
    db: Session, groups: list[tuple[str, uuid.UUID | None, int]]
) -> dict[uuid.UUID, dict[str, Any]]:
    """Enabled, published workflows with a trigger on a deferred event type, and the events each would receive."""
    from sonara.services.flow import intake

    types = sorted({t for t, _, _ in groups})
    if not types:
        return {}
    rows = db.execute(select(FlowTrigger.event_type, FlowWorkflow).join(FlowWorkflow, FlowWorkflow.id == FlowTrigger.workflow_id)
                      .where(FlowTrigger.event_type.in_(types), FlowTrigger.kind.in_(("event", "module")),
                             FlowWorkflow.enabled.is_(True), FlowWorkflow.suspended.is_(False),
                             FlowWorkflow.current_version.isnot(None))
                      .order_by(FlowWorkflow.name, FlowWorkflow.id)).all()  # fmt: skip
    found: dict[uuid.UUID, dict[str, Any]] = {}
    owners: dict[uuid.UUID, User | None] = {}
    for event_type, workflow in rows:
        if workflow.owner_id is not None and workflow.owner_id not in owners:
            owners[workflow.owner_id] = db.get(User, workflow.owner_id)
        owner = owners.get(workflow.owner_id) if workflow.owner_id else None
        events = sum(n for t, u, n in groups if t == event_type and intake.receives(workflow, owner, t, u))
        if not events:
            continue
        entry = found.setdefault(workflow.id, {"workflow": workflow, "event_types": {}, "events": 0})
        if event_type not in entry["event_types"]:
            entry["event_types"][event_type] = events
            entry["events"] += events
    return found


def _approvable(by: User, workflow: FlowWorkflow) -> bool:
    return _manage(by) or (workflow.owner_id is not None and workflow.owner_id == by.id)


def _label(event_type: str) -> str:
    from sonara.services.flow.nodes import triggers

    info = triggers.EVENTS.get(event_type)
    return info.label if info is not None else event_type


def _tally(job: MigrationJob, key: str) -> dict[str, int]:
    raw = (job.counters or {}).get(key) or {}
    return (
        {str(k): int(v) for k, v in raw.items() if isinstance(v, int | float)}
        if isinstance(raw, dict)
        else {}
    )


def _check_job(db: Session, job: MigrationJob, by: User) -> None:
    from sonara.services.migrate import engine

    engine.can_control(by, job)
    if job.kind not in PENDING_KINDS:
        raise Conflict("Only imports and syncs have a follow-up.", details={"reason": "no_followup"})


def followup_preview(db: Session, job: MigrationJob, by: User) -> dict[str, Any]:
    """Which workflows would run on how many deferred events, and which acquisitions, replications or monitoring
    would start."""
    from sonara.services.migrate import monitoring

    _check_job(db, job, by)
    groups = _groups(db, job)
    pending = sum(n for _, _, n in groups)
    stored = int(db.scalar(select(func.count()).select_from(MigrationDeferredEvent)
                           .where(MigrationDeferredEvent.job_id == job.id)) or 0)  # fmt: skip
    deferred = _tally(job, "deferred")
    suppressed = _tally(job, "suppressed")
    per_type: dict[str, dict[str, Any]] = {}
    for event_type, user_id, n in groups:
        entry = per_type.setdefault(event_type, {"event_type": event_type, "label": _label(event_type), "pending": 0,
                                                 "people": set()})  # fmt: skip
        entry["pending"] += n
        if user_id is not None:
            entry["people"].add(user_id)
    workflows = []
    for workflow_id, entry in _receivers(db, groups).items():
        workflow = entry["workflow"]
        workflows.append({"id": workflow_id, "name": workflow.name, "scope": workflow.scope,
                          "owner_id": workflow.owner_id, "event_types": sorted(entry["event_types"]),
                          "events": entry["events"], "can_approve": _approvable(by, workflow),
                          **_effects(db, workflow)})  # fmt: skip
    policy = str((job.automation_policy or {}).get("mode") or "suppress")
    return {
        "job_id": job.id, "state": job.state, "policy": policy,
        "finished": job.state in REVIEWABLE_STATES, "reviewed_at": job.followup_reviewed_at,
        "can_review": job.state in REVIEWABLE_STATES,
        "events": {"stored": stored, "pending": pending, "replayed": stored - pending,
                   "not_kept": max(0, sum(deferred.values()) - stored), "deferred": deferred,
                   "suppressed": suppressed},
        "event_types": [{**e, "people": len(e["people"])} for e in sorted(per_type.values(),
                                                                          key=lambda e: -e["pending"])],
        "workflows": workflows,
        "monitoring": monitoring.imported_summary(db, job),
        "replay_limit": REPLAY_PER_CALL,
        "max_deferred": MAX_DEFERRED,
    }  # fmt: skip


# --- approving the follow-up --------------------------------------------------------------------------------------


def _uuids(raw: Any, field: str) -> list[uuid.UUID] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) > MAX_SELECTED:
        raise ValidationFailed({field: [f"a list of at most {MAX_SELECTED} ids"]})
    try:
        return [uuid.UUID(str(v)) for v in raw]
    except ValueError:
        raise ValidationFailed({field: ["ids"]}) from None


def followup_approve(db: Session, job: MigrationJob, by: User, selection: dict[str, Any]) -> dict[str, Any]:
    """Replay the selected deferred events into Flow intake (origin ``migration``) and mark the follow-up reviewed.

    ``selection``: ``workflow_ids`` (the workflows that may receive them; default: every listed workflow the person may
    approve, ``[]`` replays nothing), ``event_types`` (default: all) and ``discard`` (drop the events of the other
    types). At most :data:`REPLAY_PER_CALL` events per call; ``remaining`` says how many are left for the next."""
    from sonara.services import audit
    from sonara.services.flow import intake
    from sonara.services.migrate import events

    _check_job(db, job, by)
    if job.state not in REVIEWABLE_STATES:
        raise Conflict("The follow-up can be reviewed once the migration has finished.",
                       details={"reason": "not_finished", "state": job.state})  # fmt: skip
    selection = dict(selection or {})
    wanted = _uuids(selection.get("workflow_ids"), "selection.workflow_ids")
    types_raw = selection.get("event_types")
    if types_raw is not None and (not isinstance(types_raw, list) or len(types_raw) > MAX_SELECTED
                                  or not all(isinstance(t, str) for t in types_raw)):  # fmt: skip
        raise ValidationFailed({"selection.event_types": ["a list of event types"]})
    groups = _groups(db, job)
    receivers = _receivers(db, groups)
    if wanted is None:
        chosen = [w for w, e in receivers.items() if _approvable(by, e["workflow"])]
    else:
        unknown = [str(w) for w in wanted if w not in receivers]
        if unknown:
            raise ValidationFailed({"selection.workflow_ids": ["these workflows don't receive this migration's "
                                                               "events: " + ", ".join(unknown)]})  # fmt: skip
        refused = [str(w) for w in wanted if not _approvable(by, receivers[w]["workflow"])]
        if refused:
            raise Forbidden("Only an administrator can let other people's or system workflows run on imported data.",
                            details={"workflow_ids": refused})  # fmt: skip
        chosen = wanted
    reachable = {t for w in chosen for t in receivers[w]["event_types"]}
    types = sorted(reachable if types_raw is None else reachable & set(types_raw))
    replayed = 0
    if chosen and types:
        rows = list(db.scalars(select(MigrationDeferredEvent).where(
            MigrationDeferredEvent.job_id == job.id, MigrationDeferredEvent.replayed_at.is_(None),
            MigrationDeferredEvent.event_type.in_(types))
            .order_by(MigrationDeferredEvent.created_at, MigrationDeferredEvent.id).limit(REPLAY_PER_CALL)))  # fmt: skip
        selected = [str(w) for w in chosen]
        now = utcnow()
        for row in rows:
            payload = dict(row.payload or {})
            marker = dict(payload.get("migration") or {})
            marker.update({"job_id": str(job.id), "historical": False, "bulk": True, "replayed": True,
                           "workflow_ids": selected})  # fmt: skip
            payload["migration"] = marker
            intake.record(db, row.event_type, payload, row.user_id)
        ids = [r.id for r in rows]
        for start in range(0, len(ids), 1000):
            db.execute(update(MigrationDeferredEvent).where(MigrationDeferredEvent.id.in_(ids[start:start + 1000]))
                       .values(replayed_at=now))  # fmt: skip
        replayed = len(rows)
    discarded = 0
    if selection.get("discard"):
        stmt = delete(MigrationDeferredEvent).where(MigrationDeferredEvent.job_id == job.id,
                                                    MigrationDeferredEvent.replayed_at.is_(None))  # fmt: skip
        if types:
            stmt = stmt.where(MigrationDeferredEvent.event_type.notin_(types))
        discarded = int(db.execute(stmt).rowcount or 0)  # type: ignore[attr-defined]
        with _lock:
            _counts.pop(job.id, None)
    remaining = int(db.scalar(select(func.count()).select_from(MigrationDeferredEvent).where(
        MigrationDeferredEvent.job_id == job.id, MigrationDeferredEvent.replayed_at.is_(None))) or 0)  # fmt: skip
    first = job.followup_reviewed_at is None
    if first:
        job.followup_reviewed_at = utcnow()
    audit.record(db, "migration.followup_reviewed", actor=by, target_type="migration_job", target_id=job.id,
                 details={"replayed": replayed, "discarded": discarded, "workflows": len(chosen),
                          "first": first})  # fmt: skip
    db.flush()
    events.job_changed(db, job)
    return {"job_id": job.id, "replayed": replayed, "remaining": remaining, "discarded": discarded,
            "workflow_ids": chosen, "event_types": types, "followup_reviewed_at": job.followup_reviewed_at}  # fmt: skip


def mark_reviewed(db: Session, job: MigrationJob, when: datetime | None = None) -> None:
    """Mark a job's follow-up reviewed without replaying anything (nothing was deferred, or the person decided)."""
    if job.followup_reviewed_at is None:
        job.followup_reviewed_at = when or utcnow()
        db.flush()


# --- the automation category (workflows from Sonara bundles) -------------------------------------------------------


def _document(record: Any) -> tuple[str, str, dict[str, Any] | None]:
    """(source id, name, portable workflow file) of an automation record: an object or dict with ``source_id``,
    ``name`` and ``workflow`` (or ``document`` / ``raw``)."""

    def get(key: str) -> Any:
        return record.get(key) if isinstance(record, dict) else getattr(record, key, None)

    document = next((d for d in (get("workflow"), get("document"), get("raw")) if isinstance(d, dict)), None)
    name = str(get("name") or (document or {}).get("name") or "Imported automation")[:200]
    return str(get("source_id") or name), name, document


def write_workflows(ctx: Any, records: list[Any]) -> Any:
    """Workflows from a Sonara bundle, each a disabled, unpublished workflow of the job's owner (Flow's portable
    importer: secrets dropped, permanent options turned off). A workflow of the same name the owner already has is
    left alone (``duplicates_prevented``)."""
    from sonara.services.flow import portable
    from sonara.services.migrate.engine import BatchResult

    result = BatchResult()
    owner = ctx.db.get(User, ctx.job.owner_id) if ctx.job.owner_id else None
    if owner is None:
        for record in records:
            result.fail(_document(record)[0], "The migration's owner no longer exists.")
        return result
    for record in records:
        key, name, document = _document(record)
        if document is None:
            result.fail(key, "The bundle's automation has no workflow file.")
            continue
        clash = ctx.db.scalar(select(FlowWorkflow.id).where(FlowWorkflow.owner_id == owner.id,
                                                            func.lower(FlowWorkflow.name) == name.lower()).limit(1))  # fmt: skip
        if clash is not None:
            result.duplicates_prevented += 1
            continue
        workflow, _review = portable.import_file(ctx.db, owner, document, origin="import", name=name)
        ctx.journal("created", "flow_workflows", workflow.id)
        result.imported += 1
    return result


def _estimate(pctx: Any) -> Any:
    return pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)


def _register() -> None:
    from sonara.services.migrate import engine

    engine.register_category("automation", estimate=_estimate, apply=write_workflows, batch_size=50)


_register()


__all__ = ["MAX_DEFERRED", "REPLAY_PER_CALL", "defer", "followup_approve", "followup_pending", "followup_preview",
           "has_imported_listening", "imported_favorite", "imported_follow", "mark_reviewed", "unreviewed_jobs",
           "write_workflows"]  # fmt: skip
