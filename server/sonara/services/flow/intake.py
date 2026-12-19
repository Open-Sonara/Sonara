"""The event intake: how ``hooks.emit`` hands events to Flow, and how they're matched to workflows.

``record()`` is called by :func:`sonara.services.hooks.emit` in the caller's transaction. When no enabled
workflow listens to the event type it returns after one set lookup (the set of listened types is cached for
15 seconds and dropped when a workflow is enabled, disabled, published, suspended or deleted, or the Flow
settings change). Otherwise it writes a ``flow_events`` row, copying the running step's origin (recursion
tracking), and queues ``flow.match`` for after the commit. It never raises.

Phase 38 (Sonara Migration): while a migration's work runs (``context.current_migration``), ``record()`` applies its
automation policy first (:func:`_migration_gate`): imported data never starts workflows unless the policy allows it
(``allow_selected``: only the workflows listed, kept in ``payload.migration.workflow_ids`` and checked by
``match_event()``; ``allow_all``), never for imported listening history, and never through unprocessed intake rows
(``defer`` keeps events in ``migration_deferred_events`` instead). Held-back events are counted per type.

``match_event()`` runs on the ``flow`` queue: for each enabled workflow with a trigger on that event type it
applies, in order: ownership (personal and shared workflows get ``user`` events about their owner and ``system``
events their owner's permissions allow, like event webhooks; what somebody played in a private session, and Insights'
events about their listening, only reach workflows of their own that nobody else takes part in), the recursion rules (``chain_events``, depth,
ancestry), the trigger's filter, then dedup, rate limits and cooldowns (in ``engine.create_execution``).
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import FlowEvent, FlowTrigger, FlowWorkflow, User
from sonara.services import private_sessions
from sonara.services.flow.context import MigrationContext, current_migration, current_origin
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

_CACHE_S = 15.0
_cache: tuple[float, frozenset[str]] | None = None
_lock = threading.Lock()


def invalidate() -> None:
    """Drop the cached set of listened event types (this process; others refresh within 15 s)."""
    global _cache
    with _lock:
        _cache = None


def settings_changed(db: Session) -> None:
    del db
    invalidate()


def listened_types(db: Session) -> frozenset[str]:
    """Event types some enabled, unsuspended, published workflow triggers on (empty while Flow is off)."""
    global _cache
    with _lock:
        if _cache is not None and time.monotonic() - _cache[0] < _CACHE_S:
            return _cache[1]
    from sonara.services.settings import FlowSettings, get_group

    settings = get_group(db, "flow", FlowSettings)
    types: frozenset[str] = frozenset()
    if settings.enabled and not settings.suspended:
        types = frozenset(t for t in db.scalars(
            select(FlowTrigger.event_type).join(FlowWorkflow, FlowWorkflow.id == FlowTrigger.workflow_id)
            .where(FlowTrigger.kind.in_(("event", "module")), FlowTrigger.event_type.isnot(None),
                   FlowWorkflow.enabled.is_(True), FlowWorkflow.suspended.is_(False),
                   FlowWorkflow.current_version.isnot(None)).distinct()) if t)  # fmt: skip
    with _lock:
        _cache = (time.monotonic(), types)
    return types


def record(
    db: Session, event_type: str, payload: dict[str, Any], user_id: uuid.UUID | None
) -> FlowEvent | None:
    """Write the event to the intake when a workflow listens (in the caller's transaction). Never raises."""
    try:
        origin = current_origin.get()
        if origin is not None and origin.test:
            return None  # test runs' events never trigger workflows
        if event_type not in listened_types(db):
            return None
        migration = current_migration.get()
        if migration is not None and not event_type.startswith("migration."):
            gated = _migration_gate(db, migration, event_type, payload, user_id)
            if gated is None:
                return None
            payload = gated
        from sonara.services.flow import expr

        row = FlowEvent(event_id=uuid.uuid4().hex, event_type=event_type, payload=expr.to_json(payload),
                        user_id=user_id)  # fmt: skip
        if origin is not None:
            row.origin_execution_id = origin.execution_id
            row.origin_workflow_id = origin.workflow_id
            row.correlation_id = origin.correlation_id
            row.depth = origin.depth
            row.ancestry = list(origin.ancestry)
        with db.begin_nested():
            db.add(row)
            db.flush()
        dispatch.enqueue_after_commit(db, "flow.match", queue="flow", event_id=str(row.id))
        return row
    except Exception:
        logger.warning("could not hand an event to Flow", extra={"event": event_type}, exc_info=True)
        return None


def _migration_gate(
    db: Session,
    migration: MigrationContext,
    event_type: str,
    payload: dict[str, Any],
    user_id: uuid.UUID | None,
) -> dict[str, Any] | None:
    """The payload to record under the running migration's automation policy, or None when held back (counted)."""
    if migration.historical:
        migration.count(event_type)
        return None
    if migration.policy == "allow_all":
        return payload
    if migration.policy == "allow_selected" and migration.workflow_ids:
        marker = dict(payload.get("migration") or migration.marker())
        marker["workflow_ids"] = [str(w) for w in migration.workflow_ids]
        return {**payload, "migration": marker}
    if migration.policy == "defer":
        from sonara.services.migrate import automation
        from sonara.services.migrate.base import NotSupported

        try:
            if automation.defer(db, migration, event_type, payload, user_id):
                migration.deferred[event_type] = migration.deferred.get(event_type, 0) + 1
                return None
        except NotSupported:
            pass  # deferring isn't built here yet: held back like "suppress"
    migration.count(event_type)
    return None


def _selected(event: FlowEvent) -> set[str] | None:
    """The workflows a migration's ``allow_selected`` policy lets this event reach (None: no such limit)."""
    marker = (event.payload or {}).get("migration")
    if isinstance(marker, dict) and isinstance(marker.get("workflow_ids"), list):
        return {str(w) for w in marker["workflow_ids"]}
    return None


def receives(
    workflow: FlowWorkflow, owner: User | None, event_type: str, event_user_id: uuid.UUID | None
) -> bool:
    """Whether a workflow may see this event (mirrors the event-webhook rules in ``services/hooks.py``)."""
    if workflow.scope == "system":
        return True
    if owner is None or not owner.is_active or not owner.has_permission("flow.use"):
        return False
    from sonara.services.hooks import person_may_receive
    from sonara.services.modules.manifest import HOOK_EVENTS

    scope, _ = HOOK_EVENTS.get(event_type, ("system", "library:read"))
    if event_type.startswith("module."):  # a module's trigger: about one person when it names one
        scope = "user" if event_user_id is not None else "system"
    if scope == "user":
        return event_user_id is not None and event_user_id == owner.id
    return person_may_receive(owner, event_type)


def trigger_data(event: FlowEvent) -> dict[str, Any]:
    data = dict(event.payload or {})
    marker = data.get("migration")
    if (
        isinstance(marker, dict) and "workflow_ids" in marker
    ):  # the policy's routing, not the workflow's business
        data["migration"] = {k: v for k, v in marker.items() if k != "workflow_ids"}
    if event.user_id is not None:
        data.setdefault("user_id", str(event.user_id))
    data["event"] = {"id": event.event_id, "type": event.event_type, "at": event.created_at.isoformat()
                     if event.created_at else utcnow().isoformat()}  # fmt: skip
    return data


def _was_private(db: Session, event: FlowEvent) -> bool:
    """Whether an event is about a play of somebody's private session: those are theirs alone, so neither the server's
    workflows nor one that others take part in hear of it."""
    if event.user_id is None or not event.event_type.startswith("playback."):
        return False
    at = event.created_at or utcnow()
    with contextlib.suppress(KeyError, TypeError, ValueError):
        at = datetime.fromisoformat(event.payload["started_at"])
    return private_sessions.covers(db, event.user_id, at if at.tzinfo else at.replace(tzinfo=UTC))


def match_event(event_row_id: uuid.UUID) -> int:
    """Match one intake event to workflows (the ``flow.match`` task). Returns the executions started."""
    from sonara.db.session import session_scope
    from sonara.services.flow import conditions, engine
    from sonara.services.flow.nodes import StepError, get
    from sonara.services.flow.nodes.triggers import is_private

    created = 0
    with session_scope() as db:
        event = db.scalar(select(FlowEvent).where(FlowEvent.id == event_row_id, FlowEvent.processed_at.is_(None))
                          .with_for_update(skip_locked=True))  # fmt: skip
        if event is None:
            return 0
        now = utcnow()
        event.processed_at = now
        settings = engine.flow_settings(db)
        if not settings.enabled or settings.suspended:
            return 0
        rows = db.execute(
            select(FlowTrigger, FlowWorkflow).join(FlowWorkflow, FlowWorkflow.id == FlowTrigger.workflow_id)
            .where(FlowTrigger.event_type == event.event_type, FlowTrigger.kind.in_(("event", "module")),
                   FlowWorkflow.enabled.is_(True), FlowWorkflow.suspended.is_(False),
                   FlowWorkflow.current_version.isnot(None))
            .order_by(FlowWorkflow.created_at)
        ).all()  # fmt: skip
        label_type = get(f"trigger.{event.event_type}")
        label = label_type.label if label_type else event.event_type
        data = trigger_data(event)
        private = is_private(event.event_type) or _was_private(db, event)
        selected = _selected(event)
        for trigger, workflow in rows:
            if selected is not None and str(workflow.id) not in selected:
                continue  # a migration's allow_selected policy: only the workflows it lists
            owner = db.get(User, workflow.owner_id) if workflow.owner_id else None
            if not receives(workflow, owner, event.event_type, event.user_id):
                continue
            if private and (workflow.scope != "personal" or engine.others_decide(db, workflow)):
                continue
            lineage = engine.Lineage()
            if event.origin_execution_id is not None and event.origin_workflow_id is not None:
                lim = engine.limits(workflow, settings)
                if not lim.chain_events:
                    continue  # events caused by workflows don't start this one (the default)
                ancestry = (*(event.ancestry or ()), event.origin_workflow_id)
                lineage = engine.Lineage(event.correlation_id, event.depth + 1, tuple(ancestry))
                reason = None
                if event.depth + 1 > settings.max_depth:
                    reason = "depth_exceeded"
                elif workflow.id in ancestry:
                    reason = "loop_prevented"
                if reason is not None:
                    engine.record_skip(db, workflow, reason, trigger_kind="event", trigger_label=label,
                                       trigger_node_id=trigger.node_id, now=now, lineage=lineage)  # fmt: skip
                    continue
            condition = (trigger.config or {}).get("filter")
            if condition:
                try:
                    if not conditions.evaluate(
                        condition, engine.trigger_context(db, workflow, owner, data, now)
                    ):
                        continue
                except Exception as exc:
                    logger.info(
                        "a trigger filter failed", extra={"workflow_id": str(workflow.id)}, exc_info=True
                    )
                    engine.record_skip(db, workflow, f"filter_error: {str(exc)[:200]}", trigger_kind="event",
                                       trigger_label=label, trigger_node_id=trigger.node_id, now=now,
                                       lineage=lineage)  # fmt: skip
                    continue
            try:
                execution = engine.create_execution(
                    db, workflow, trigger_node_id=trigger.node_id, trigger_kind="event", trigger_label=label,
                    trigger_data=data, settings=settings, now=now, event_id=event.event_id, lineage=lineage,
                    dedup_key=f"{workflow.id}:{trigger.node_id}:{event.event_id}",
                )  # fmt: skip
            except StepError:
                continue
            if execution is not None and execution.state == "pending":
                created += 1
        if created:
            engine.dispatch_pending(db, now)
    return created


def requeue_unmatched(*, older_than_s: int = 120, limit: int = 200) -> int:
    """Re-send ``flow.match`` for intake events whose task was lost (the broker was down)."""
    from datetime import timedelta

    from sonara.db.session import session_scope

    with session_scope() as db:
        ids = list(db.scalars(select(FlowEvent.id).where(FlowEvent.processed_at.is_(None),
                                                         FlowEvent.created_at < utcnow() - timedelta(seconds=older_than_s))
                              .order_by(FlowEvent.created_at).limit(limit)))  # fmt: skip
    for event_id in ids:
        dispatch.send_now("flow.match", {"event_id": str(event_id)}, "flow")
    return len(ids)
