"""Workflows: access, drafts, publishing, sharing, runs, executions and approvals (used by ``api/v1/flow.py``).

**Who may do what** (enforced here; the router only adds ``flow.use`` / ``no_demo``):

* Personal and shared workflows: the owner (with ``flow.use``) does everything; people they're shared with get
  ``view``, ``run`` or ``edit`` (they need ``flow.use`` too). ``flow.manage`` sees, edits, suspends and cancels
  anyone's workflows and runs.
* System workflows: only ``flow.manage``.
* Sharing, deleting and changing who sees a workflow: the owner or ``flow.manage``.
* A manual or test run started by someone other than the owner also needs every permission the graph's nodes
  need. Runs always act as the owner (system workflows: the system).

Deleting a workflow cancels its active runs and deletes it with its versions, history and approvals.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound, SonaraError, Unauthenticated
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.core.security import constant_time_equals, hash_token, new_token
from sonara.core.timeutil import utcnow
from sonara.models import (
    FlowApproval,
    FlowExecution,
    FlowStep,
    FlowTrigger,
    FlowWorkflow,
    FlowWorkflowShare,
    FlowWorkflowVersion,
    Role,
    User,
)
from sonara.services import audit
from sonara.services.flow import engine, expr, intake, nodes, schedule
from sonara.services.flow import graph as graphs
from sonara.services.flow.entities import Entities, as_uuid
from sonara.services.flow.nodes import StepError
from sonara.services.settings import FlowSettings

MAX_WORKFLOWS_PER_OWNER = 500
MAX_WEBHOOK_BODY = 64 * 1024
WEBHOOK_RATE = Limit("", 60, 60)  # per webhook: 60 requests a minute
SIGNATURE_TOLERANCE_S = 300
_ACCESS_RANK = {"view": 1, "run": 2, "edit": 3, "manage": 4, "owner": 5}


class FlowDisabled(SonaraError):
    status_code, code = 409, "flow_disabled"


class FlowSuspended(SonaraError):
    status_code, code = 409, "flow_suspended"


class WorkflowSuspended(SonaraError):
    status_code, code = 409, "workflow_suspended"


class GraphInvalid(SonaraError):
    status_code, code = 422, "validation_error"


class PayloadTooLarge(SonaraError):
    status_code, code = 413, "payload_too_large"


def require_running(settings: FlowSettings) -> None:
    if settings.suspended:
        raise FlowSuspended("Flow is stopped (emergency stop). An administrator can turn it back on.",
                            details={"reason": "flow_suspended"})  # fmt: skip
    if not settings.enabled:
        raise FlowDisabled("Flow is turned off on this server.", details={"reason": "flow_disabled"})


# --- access -----------------------------------------------------------------------------------------------------


def access(db: Session, user: User, workflow: FlowWorkflow) -> str | None:
    """owner, manage, edit, run, view or None."""
    if workflow.scope == "system":
        return "manage" if user.has_permission("flow.manage") else None
    if workflow.owner_id == user.id:
        return "owner" if user.has_permission("flow.use") else "view"
    if user.has_permission("flow.manage"):
        return "manage"
    if not user.has_permission("flow.use"):
        return None
    rows = db.scalars(select(FlowWorkflowShare.access).where(
        FlowWorkflowShare.workflow_id == workflow.id,
        or_(FlowWorkflowShare.user_id == user.id, FlowWorkflowShare.role_code.in_(user.role_codes))))  # fmt: skip
    return max(rows, key=lambda a: _ACCESS_RANK.get(a, 0), default=None)


def can_edit(level: str | None) -> bool:
    return level in ("owner", "manage", "edit")


def can_run(level: str | None) -> bool:
    return level in ("owner", "manage", "edit", "run")


def can_administer(level: str | None) -> bool:
    return level in ("owner", "manage")


def get_workflow(
    db: Session, user: User, workflow_id: uuid.UUID, need: str = "view"
) -> tuple[FlowWorkflow, str]:
    workflow = db.get(FlowWorkflow, workflow_id)
    level = access(db, user, workflow) if workflow is not None else None
    if workflow is None or level is None:
        raise NotFound("Workflow not found.")
    allowed = {"view": True, "run": can_run(level), "edit": can_edit(level), "admin": can_administer(level)}[
        need
    ]
    if not allowed:
        raise Forbidden("You can't do that with this workflow.", details={"access": level})
    return workflow, level


def _visible(user: User) -> Any:
    shared = select(FlowWorkflowShare.workflow_id).where(
        or_(FlowWorkflowShare.user_id == user.id, FlowWorkflowShare.role_code.in_(user.role_codes)))  # fmt: skip
    if user.has_permission("flow.manage"):
        return FlowWorkflow.id.isnot(None)
    clauses = [FlowWorkflow.owner_id == user.id]
    if user.has_permission("flow.use"):
        clauses.append(FlowWorkflow.id.in_(shared))
    return or_(*clauses)


def list_workflows(
    db: Session, user: User, *, scope: str = "all", q: str | None = None
) -> list[FlowWorkflow]:
    query = select(FlowWorkflow).where(_visible(user))
    if scope == "personal":
        query = query.where(FlowWorkflow.scope == "personal")
        if not user.has_permission("flow.manage"):
            query = query.where(FlowWorkflow.owner_id == user.id)
    elif scope in ("shared", "system"):
        query = query.where(FlowWorkflow.scope == scope)
    if q:
        query = query.where(FlowWorkflow.name.ilike(f"%{q.replace('%', '').replace('_', ' ')[:100]}%"))
    return list(db.scalars(query.order_by(FlowWorkflow.name, FlowWorkflow.id).limit(1000)))


# --- creating and editing ---------------------------------------------------------------------------------------


def _check_options(user: User, options: dict[str, Any], settings: FlowSettings) -> dict[str, Any]:
    """Options may lower anything; raising a per-workflow default above the server's needs ``flow.manage``, and
    hard limits (actions, minutes) can only be lowered (they're clamped at run time)."""
    if not user.has_permission("flow.manage"):
        raised = []
        if (options.get("max_runs_per_hour") or 0) > settings.max_runs_per_hour:
            raised.append("max_runs_per_hour")
        if (options.get("daily_acquisitions") or 0) > settings.daily_acquisitions:
            raised.append("daily_acquisitions")
        if raised:
            raise Forbidden("Only Flow administrators can raise these above the server's defaults.",
                            details={"fields": raised})  # fmt: skip
    return {k: v for k, v in options.items() if v is not None}


def _graph_size(graph: Any) -> None:
    try:
        size = len(json.dumps(graph, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise BadRequest("The graph holds values that aren't JSON.") from exc
    if size > graphs.MAX_GRAPH:
        raise PayloadTooLarge(f"A workflow graph can be at most {graphs.MAX_GRAPH // 1024} KB.")


def create(db: Session, user: User, *, name: str, description: str | None, scope: str,
           graph: dict[str, Any] | None, options: dict[str, Any], origin: str = "user") -> FlowWorkflow:  # fmt: skip
    if scope == "system" and not user.has_permission("flow.manage"):
        raise Forbidden(
            "Only Flow administrators can create system workflows.", details={"missing": ["flow.manage"]}
        )
    if scope != "system":
        count = (
            db.scalar(select(func.count()).select_from(FlowWorkflow).where(FlowWorkflow.owner_id == user.id))
            or 0
        )
        if count >= MAX_WORKFLOWS_PER_OWNER:
            raise Conflict(f"You can have at most {MAX_WORKFLOWS_PER_OWNER} workflows.")
    settings = engine.flow_settings(db)
    if graph is not None:
        _graph_size(graph)
    workflow = FlowWorkflow(owner_id=None if scope == "system" else user.id, created_by_id=user.id, scope=scope,
                            name=name.strip()[:200] or "Untitled workflow", description=(description or None),
                            draft=graphs.seal_secrets(graph or graphs.empty_graph(), []), draft_revision=1,
                            draft_updated_at=utcnow(), draft_updated_by_id=user.id,
                            options=_check_options(user, options, settings), origin=origin, enabled=False)  # fmt: skip
    db.add(workflow)
    db.flush()
    return workflow


def _revision(
    db: Session, workflow: FlowWorkflow, user: User, summary: str, *, significant: bool = False
) -> None:
    """Keep the workflow's details before a change (Phase 40: Sonara Vault revisions; graphs are versions)."""
    from sonara.services.vault import revisions_flow

    revisions_flow.capture_workflow(db, workflow, user, summary, significant=significant)


def update(db: Session, user: User, workflow: FlowWorkflow, fields: dict[str, Any]) -> FlowWorkflow:
    settings = engine.flow_settings(db)
    _revision(db, workflow, user, "Before its settings changed")
    if "name" in fields and fields["name"] is not None:
        workflow.name = str(fields["name"]).strip()[:200] or workflow.name
    if "description" in fields:
        workflow.description = (fields["description"] or None) and str(fields["description"])[:5000]
    if fields.get("options") is not None:
        workflow.options = _check_options(user, fields["options"], settings)
    if fields.get("enabled") is not None and bool(fields["enabled"]) != workflow.enabled:
        if fields["enabled"]:
            if workflow.suspended:
                raise WorkflowSuspended("Resume the workflow before turning it on.")
            version = engine.current_version(db, workflow)
            if version is None:
                raise Conflict("Publish the workflow before turning it on.")
            problems = graphs.validate(version.graph, scope=workflow.scope, publish=True, db=db)
            if problems["errors"]:
                raise GraphInvalid("The published version has problems; fix them and publish again.",
                                   details=problems)  # fmt: skip
        workflow.enabled = bool(fields["enabled"])
        intake.invalidate()
    db.flush()
    return workflow


def save_draft(db: Session, user: User, workflow: FlowWorkflow, graph: dict[str, Any],
               revision: int) -> tuple[int, dict[str, Any]]:  # fmt: skip
    """Autosave: never refuses an invalid graph, only a stale ``revision`` (409 with the current draft)."""
    locked = db.get(FlowWorkflow, workflow.id, with_for_update=True, populate_existing=True)
    assert locked is not None
    if revision != locked.draft_revision:
        raise Conflict("Someone saved this workflow since you opened it.",
                       details={"revision": locked.draft_revision, "draft": graphs.mask_secrets(locked.draft)})  # fmt: skip
    _graph_size(graph)
    version = engine.current_version(db, locked)
    locked.draft = graphs.seal_secrets(graph, [locked.draft, version.graph if version else None])
    locked.draft_revision += 1
    locked.draft_updated_at = utcnow()
    locked.draft_updated_by_id = user.id
    db.flush()
    return locked.draft_revision, graphs.validate(locked.draft, scope=locked.scope, db=db)


def publish(
    db: Session, user: User, workflow: FlowWorkflow
) -> tuple[FlowWorkflowVersion, list[dict[str, Any]]]:
    """Validate the draft, store it as the next version and rebuild the trigger index. Returns the version and
    the new webhook addresses (each token is shown only here)."""
    locked = db.get(FlowWorkflow, workflow.id, with_for_update=True, populate_existing=True)
    assert locked is not None
    problems = graphs.validate(locked.draft, scope=locked.scope, publish=True, db=db)
    if problems["errors"]:
        raise GraphInvalid("The workflow has problems to fix before it can be published.", details=problems)
    _revision(db, locked, user, "Before it was published", significant=True)
    number = (db.scalar(select(func.max(FlowWorkflowVersion.number))
                        .where(FlowWorkflowVersion.workflow_id == locked.id)) or 0) + 1  # fmt: skip
    graph = json.loads(json.dumps(locked.draft))
    version = FlowWorkflowVersion(workflow_id=locked.id, number=number, graph=graph, checksum=graphs.checksum(graph),
                                  created_by_id=user.id)  # fmt: skip
    db.add(version)
    locked.current_version = number
    db.flush()
    tokens = rebuild_triggers(db, locked, graph)
    intake.invalidate()
    return version, tokens


def _webhook_url(token: str) -> str:
    base = (get_settings().public_url or "").rstrip("/")
    return f"{base}/api/v1/flow/hooks/{token}"


def _trigger_kind(type_name: str) -> str:
    if type_name == "trigger.schedule":
        return "schedule"
    if type_name == "trigger.manual":
        return "manual"
    if type_name == "trigger.webhook":
        return "webhook"
    if type_name.startswith("trigger.module."):
        return "module"
    return "event"


def rebuild_triggers(db: Session, workflow: FlowWorkflow, graph: dict[str, Any],
                     now: datetime | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """Index the version's trigger nodes (webhook tokens and unchanged schedules are kept)."""
    now = now or utcnow()
    existing = {
        t.node_id: t for t in db.scalars(select(FlowTrigger).where(FlowTrigger.workflow_id == workflow.id))
    }
    tokens: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in graphs.Graph.of(graph).triggers():
        if node.get("disabled"):
            continue
        node_id, type_name = str(node["id"]), str(node.get("type"))
        config = dict(node.get("config") or {})
        kind = _trigger_kind(type_name)
        row = existing.get(node_id)
        if row is None or row.kind != kind:
            if row is not None:
                db.delete(row)
                db.flush()
            row = FlowTrigger(workflow_id=workflow.id, node_id=node_id, kind=kind)
            db.add(row)
        seen.add(node_id)
        if kind in ("event", "module"):
            row.event_type = type_name.removeprefix("trigger.")
            row.config = {"filter": config.get("filter")} if config.get("filter") else {}
        elif kind == "schedule":
            previous = {k: v for k, v in (row.config or {}).items() if k != "anchor"}
            if previous != config or (row.next_run_at is None and row.last_run_at is None):
                anchor = now
                row.config = {**config, "anchor": anchor.isoformat()}
                row.next_run_at = schedule.next_run(config, now, anchor=anchor)
        elif kind == "manual":
            row.entity_type = str(config.get("entity") or "none")
            row.config = {}
        elif kind == "webhook":
            row.webhook_secret_encrypted = (
                config.get("secret") if graphs.is_encrypted(config.get("secret")) else None
            )
            row.config = {}
            if row.webhook_token_hash is None:
                token = new_token(32)
                row.webhook_token_hash = hash_token(token)
                row.webhook_token_created_at = now
                tokens.append({"node_id": node_id, "token": token, "url": _webhook_url(token)})
    for node_id, row in existing.items():
        if node_id not in seen:
            db.delete(row)
    db.flush()
    return tokens


def regenerate_webhook(db: Session, workflow: FlowWorkflow, node_id: str) -> dict[str, Any]:
    row = db.scalar(select(FlowTrigger).where(FlowTrigger.workflow_id == workflow.id, FlowTrigger.node_id == node_id,
                                              FlowTrigger.kind == "webhook"))  # fmt: skip
    if row is None:
        raise NotFound("That webhook trigger isn't in the published version.")
    token = new_token(32)
    row.webhook_token_hash = hash_token(token)
    row.webhook_token_created_at = utcnow()
    db.flush()
    return {"node_id": node_id, "token": token, "url": _webhook_url(token)}


def duplicate(db: Session, user: User, workflow: FlowWorkflow) -> FlowWorkflow:
    same_owner = workflow.owner_id == user.id or workflow.scope == "system"
    draft = workflow.draft if same_owner else graphs.mask_secrets(workflow.draft, strip=True)
    # Shares aren't copied, so a copy of a shared workflow is a personal one.
    scope = "system" if workflow.scope == "system" else "personal"
    copy = create(db, user, name=f"{workflow.name[:190]} (copy)", description=workflow.description, scope=scope,
                  graph=None, options=dict(workflow.options or {}) if user.has_permission("flow.manage") else
                  {k: v for k, v in (workflow.options or {}).items() if k not in ("max_runs_per_hour",
                                                                                   "daily_acquisitions")})  # fmt: skip
    copy.draft = json.loads(json.dumps(draft))
    db.flush()
    return copy


def delete(db: Session, user: User, workflow: FlowWorkflow, ip: str | None = None) -> None:
    from sonara.services.vault import recycle

    recycle.bin_delete(
        db, "flow_workflow", workflow, actor_id=user.id
    )  # Phase 40: restorable (disabled) from the bin
    active = list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == workflow.id,
                                                         FlowExecution.state.notin_(engine.TERMINAL))))  # fmt: skip
    for execution in active:
        engine.cancel(db, execution, "workflow_deleted")
    audit.record(db, "flow.workflow.delete", actor=user, target_type="flow_workflow", target_id=workflow.id,
                 ip_address=ip, details={"name": workflow.name, "scope": workflow.scope})  # fmt: skip
    db.delete(workflow)
    db.flush()
    intake.invalidate()


def set_shares(db: Session, user: User, workflow: FlowWorkflow, shares: list[dict[str, Any]]) -> None:
    if workflow.scope == "system":
        raise Conflict("System workflows can't be shared; people with flow.manage manage them.")
    _revision(db, workflow, user, "Before its sharing changed")
    rows: list[FlowWorkflowShare] = []
    seen: set[str] = set()
    for share in shares[:100]:
        access_level = share.get("access")
        user_id, role = share.get("user_id"), share.get("role")
        if (user_id is None) == (role is None):
            raise BadRequest("Each share names a user or a role.")
        if user_id is not None:
            target = db.get(User, user_id)
            if target is None or target.kind != "person":
                raise NotFound("A user to share with doesn't exist.")
            if target.id == workflow.owner_id:
                continue
            key = f"u:{target.id}"
            row = FlowWorkflowShare(workflow_id=workflow.id, user_id=target.id, access=access_level)
        else:
            if db.scalar(select(Role.id).where(Role.code == role)) is None:
                raise NotFound(f"There's no role {role}.")
            key = f"r:{role}"
            row = FlowWorkflowShare(workflow_id=workflow.id, role_code=role, access=access_level)
        if key not in seen:
            seen.add(key)
            rows.append(row)
    for old in db.scalars(select(FlowWorkflowShare).where(FlowWorkflowShare.workflow_id == workflow.id)):
        db.delete(old)
    db.flush()
    db.add_all(rows)
    if rows and workflow.scope == "personal":
        workflow.scope = "shared"
    elif not rows and workflow.scope == "shared":
        workflow.scope = "personal"
    db.flush()


def suspend_workflow(db: Session, user: User, workflow: FlowWorkflow) -> None:
    if not workflow.suspended:
        engine.suspend(db, workflow, f"Suspended by {user.display_name}.", by=user)
    db.flush()


def resume_workflow(db: Session, user: User, workflow: FlowWorkflow) -> None:
    del user
    workflow.suspended = False
    workflow.suspended_reason = None
    workflow.suspended_at = None
    workflow.consecutive_failures = 0
    workflow.limit_hit_streak = 0
    workflow.limit_hit_hour = None
    db.flush()
    intake.invalidate()
    engine.dispatch_pending(db)


# --- runs -------------------------------------------------------------------------------------------------------

MANUAL_ENTITIES = ("track", "album", "artist", "playlist")


def _check_entity(db: Session, user: User, entity_type: str, entity_id: uuid.UUID) -> str:
    """The item's display name, if ``user`` may see it."""
    from sonara.models import Album, Artist, Playlist
    from sonara.services import playlists

    if entity_type == "track":
        track = Entities(db, user).get("track", entity_id)
        if track is not None:
            return str(track["title"])
    elif entity_type == "album":
        album = db.get(Album, entity_id)
        if album is not None:
            return album.title
    elif entity_type == "artist":
        artist = db.get(Artist, entity_id)
        if artist is not None:
            return artist.name
    elif entity_type == "playlist":
        playlist = db.get(Playlist, entity_id)
        if playlist is not None and playlists.can_view(db, playlist, user):
            return playlist.name
    raise NotFound(f"That {entity_type} doesn't exist or you can't see it.")


def _needs_permissions(user: User, workflow: FlowWorkflow, graph: dict[str, Any]) -> None:
    if workflow.owner_id == user.id:
        return
    missing = engine.missing_permissions(user, graph)
    if missing:
        raise Forbidden(
            "Running this workflow needs permissions you don't have.", details={"missing": missing}
        )


def run(db: Session, user: User, workflow: FlowWorkflow, *, entity_type: str | None, entity_id: uuid.UUID | None,
        inputs: dict[str, Any], via_api: bool = False) -> FlowExecution:  # fmt: skip
    """A manual (or API) run on the current version."""
    settings = engine.flow_settings(db)
    require_running(settings)
    if workflow.suspended:
        raise WorkflowSuspended(
            "This workflow is suspended; resume it first.", details={"reason": "suspended"}
        )
    version = engine.current_version(db, workflow)
    if version is None:
        raise Conflict("Publish the workflow before running it.")
    _needs_permissions(user, workflow, version.graph)
    manual = [n for n in graphs.Graph.of(version.graph).triggers()
              if n.get("type") == "trigger.manual" and not n.get("disabled")]  # fmt: skip
    if entity_type:
        manual = [n for n in manual if (n.get("config") or {}).get("entity") == entity_type]
    if not manual:
        what = f" on a {entity_type}" if entity_type else ""
        raise Conflict(f"This workflow has no manual trigger that runs{what}.")
    data: dict[str, Any] = {"input": inputs, "started_by": {"id": str(user.id), "name": user.display_name}}
    label = f"{'API request' if via_api else 'Run'} by {user.display_name}"
    if entity_type and entity_id is not None:
        name = _check_entity(db, user, entity_type, entity_id)
        data.update({"entity_type": entity_type, "entity_id": str(entity_id), f"{entity_type}_id": str(entity_id),
                     "entity_name": name})  # fmt: skip
        label = f"{label} on “{name}”"
    execution = engine.create_execution(db, workflow, trigger_node_id=str(manual[0]["id"]),
                                        trigger_kind="api" if via_api else "manual", trigger_label=label,
                                        trigger_data=data, settings=settings, started_by_id=user.id)  # fmt: skip
    assert execution is not None
    if execution.state == "pending":
        engine.dispatch_pending(db)
    return execution


def test_run(db: Session, user: User, workflow: FlowWorkflow, *, graph: dict[str, Any] | None,
             sample: dict[str, Any] | None, approvals: str | None) -> FlowExecution:  # fmt: skip
    """A dry run of a graph (default: the draft): simulated actions, no waits, approvals as asked."""
    settings = engine.flow_settings(db)
    require_running(settings)
    if graph is not None:
        _graph_size(graph)
        version = engine.current_version(db, workflow)
        raw = graphs.seal_secrets(graph, [workflow.draft, version.graph if version else None])
    else:
        raw = workflow.draft
    problems = graphs.validate(raw, scope=workflow.scope, publish=True, db=db)
    if problems["errors"]:
        raise GraphInvalid("The workflow has problems to fix before it can be tested.", details=problems)
    _needs_permissions(user, workflow, raw)
    sample = sample or {}
    triggers = [n for n in graphs.Graph.of(raw).triggers() if not n.get("disabled")]
    wanted = sample.get("trigger_node_id")
    trigger = next((t for t in triggers if t["id"] == wanted), None) if wanted else None
    if trigger is None and sample.get("entity_type"):
        trigger = next((t for t in triggers if t.get("type") == "trigger.manual"), None)
    trigger = trigger or (triggers[0] if triggers else None)
    if trigger is None:
        raise Conflict("Add a trigger to test the workflow.")
    data: dict[str, Any] = {}
    payload = sample.get("payload")
    if isinstance(payload, dict):
        if len(json.dumps(payload)) > MAX_WEBHOOK_BODY:
            raise PayloadTooLarge("A sample payload can be at most 64 KB.")
        data.update(payload)
    entity_type, entity_id = sample.get("entity_type"), as_uuid(sample.get("entity_id"))
    if entity_type and entity_id is not None:
        name = (
            _check_entity(db, user, str(entity_type), entity_id) if entity_type in MANUAL_ENTITIES else None
        )
        data.update(
            {"entity_type": entity_type, "entity_id": str(entity_id), f"{entity_type}_id": str(entity_id)}
        )
        if name:
            data["entity_name"] = name
    data.setdefault("started_by", {"id": str(user.id), "name": user.display_name})
    data.setdefault("event", {"id": "test", "type": str(trigger.get("type", "")).removeprefix("trigger."),
                              "at": utcnow().isoformat()})  # fmt: skip
    execution = engine.create_execution(db, workflow, trigger_node_id=str(trigger["id"]), trigger_kind="test",
                                        trigger_label=f"Test by {user.display_name}", trigger_data=data,
                                        settings=settings, started_by_id=user.id, test=True, dry_run=True,
                                        graph=json.loads(json.dumps(raw)), approvals=approvals or "approved")  # fmt: skip
    assert execution is not None
    engine.start(db, execution)
    return execution


def retry(db: Session, user: User, execution: FlowExecution) -> FlowExecution:
    """A new execution with the same trigger, on the current version."""
    if execution.test:
        raise Conflict("Test runs can't be retried; test again instead.")
    workflow, _ = get_workflow(db, user, execution.workflow_id, "run")
    settings = engine.flow_settings(db)
    require_running(settings)
    if workflow.suspended:
        raise WorkflowSuspended(
            "This workflow is suspended; resume it first.", details={"reason": "suspended"}
        )
    version = engine.current_version(db, workflow)
    if version is None:
        raise Conflict("The workflow has no published version.")
    _needs_permissions(user, workflow, version.graph)
    trigger_id = execution.trigger_node_id
    if trigger_id not in graphs.Graph.of(version.graph).nodes:
        entry = engine.entry_trigger(version.graph)
        if entry is None:
            raise Conflict("The current version has no trigger.")
        trigger_id = str(entry["id"])
    new = engine.create_execution(db, workflow, trigger_node_id=str(trigger_id), trigger_kind="retry",
                                  trigger_label=f"Retry by {user.display_name}", trigger_data=execution.trigger_data,
                                  settings=settings, started_by_id=user.id)  # fmt: skip
    assert new is not None
    if new.state == "pending":
        engine.dispatch_pending(db)
    return new


def manual_workflows(db: Session, user: User, entity_type: str) -> list[FlowWorkflow]:
    """Workflows ``user`` can run on an item of this type (for context menus)."""
    rows = db.scalars(select(FlowWorkflow).join(FlowTrigger, FlowTrigger.workflow_id == FlowWorkflow.id)
                      .where(FlowTrigger.kind == "manual", FlowTrigger.entity_type == entity_type,
                             FlowWorkflow.suspended.is_(False), FlowWorkflow.current_version.isnot(None),
                             _visible(user))
                      .distinct().order_by(FlowWorkflow.name))  # fmt: skip
    out = []
    for workflow in rows:
        if not can_run(access(db, user, workflow)):
            continue
        if workflow.owner_id != user.id:
            version = engine.current_version(db, workflow)
            if version is None or engine.missing_permissions(user, version.graph):
                continue
        out.append(workflow)
    return out


def find_people(
    db: Session, q: str = "", ids: list[uuid.UUID] | None = None, limit: int = 20
) -> list[dict[str, Any]]:
    """People to choose in step settings (an approval's deciders, whom a system workflow's step acts for): active
    accounts of real people, the caller included (demo guests never), matched by user name or display name, or the
    ones named by ``ids`` (to show the names of people chosen earlier)."""
    stmt = select(User).where(User.is_active.is_(True), User.kind == "person")
    if ids is not None:
        if not ids:
            return []
        stmt = stmt.where(User.id.in_(ids[:50]))
    needle = q.strip().lower()
    if needle:
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(or_(func.lower(User.username).like(f"%{escaped}%", escape="\\"),
                              func.lower(User.display_name).like(f"%{escaped}%", escape="\\")))  # fmt: skip
    rows = db.scalars(stmt.order_by(func.lower(User.display_name), User.username).limit(50 if ids else limit))
    return [
        {"id": str(u.id), "username": u.username, "display_name": u.display_name or u.username} for u in rows
    ]


# --- webhooks ---------------------------------------------------------------------------------------------------


def receive_webhook(db: Session, token: str, body: bytes, headers: dict[str, str]) -> dict[str, Any]:
    """``POST /flow/hooks/{token}``: authenticate, rate-limit and start a run (``{execution_id}`` or
    ``{skipped: reason}``)."""
    if not token or len(token) > 200:
        raise NotFound("Unknown webhook.")
    trigger = db.scalar(select(FlowTrigger).where(FlowTrigger.webhook_token_hash == hash_token(token),
                                                  FlowTrigger.kind == "webhook"))  # fmt: skip
    if trigger is None:
        raise NotFound("Unknown webhook.")
    RateLimiter(get_redis()).consume(
        Limit(f"flow-hook:{trigger.id}", WEBHOOK_RATE.max_attempts, WEBHOOK_RATE.window_s)
    )
    if len(body) > MAX_WEBHOOK_BODY:
        raise PayloadTooLarge("A webhook body can be at most 64 KB.")
    if trigger.webhook_secret_encrypted:
        secret = graphs.decrypt(trigger.webhook_secret_encrypted)
        timestamp = headers.get("x-sonara-timestamp", "")
        signature = headers.get("x-sonara-signature", "")
        if not secret or not timestamp.isdigit() or abs(time.time() - int(timestamp)) > SIGNATURE_TOLERANCE_S:
            raise Unauthenticated("Missing or expired signature timestamp.")
        expected = "sha256=" + hmac.new(str(secret).encode("utf-8"), f"{timestamp}.".encode() + body,
                                        hashlib.sha256).hexdigest()  # fmt: skip
        if not constant_time_equals(signature, expected):
            raise Unauthenticated("Invalid signature.")
    try:
        parsed: Any = expr.to_json(json.loads(body.decode("utf-8"))) if body.strip() else {}
    except (UnicodeDecodeError, ValueError, RecursionError, expr.ExprError) as exc:
        raise BadRequest("The body must be JSON (nested at most 64 levels).") from exc
    workflow = db.get(FlowWorkflow, trigger.workflow_id)
    settings = engine.flow_settings(db)
    if settings.suspended:
        return {"skipped": "flow_suspended"}
    if not settings.enabled:
        return {"skipped": "flow_disabled"}
    if workflow is None or not workflow.enabled or workflow.current_version is None:
        return {"skipped": "disabled"}
    if workflow.suspended:
        return {"skipped": "suspended"}
    delivery = (headers.get("x-sonara-delivery") or headers.get("idempotency-key") or "").strip()[:64]
    event_id = delivery or uuid.uuid4().hex
    now = utcnow()
    data = {"body": parsed, "received_at": now.isoformat(),
            "headers": {"content_type": headers.get("content-type", "")[:200],
                        "user_agent": headers.get("user-agent", "")[:300], "delivery": delivery or None}}  # fmt: skip
    try:
        execution = engine.create_execution(db, workflow, trigger_node_id=trigger.node_id, trigger_kind="webhook",
                                            trigger_label="Webhook", trigger_data=data, settings=settings, now=now,
                                            event_id=event_id,
                                            dedup_key=f"{workflow.id}:{trigger.node_id}:hook:{event_id}")  # fmt: skip
    except StepError:
        return {"skipped": "not_published"}
    if execution is None:
        return {"skipped": "duplicate"}
    if execution.state == "skipped":
        return {"skipped": execution.reason}
    engine.dispatch_pending(db, now)
    return {"execution_id": str(execution.id)}


# --- executions -------------------------------------------------------------------------------------------------


def executions_page(db: Session, user: User, *, workflow_id: uuid.UUID | None, state: str | None, limit: int,
                    cursor: str | None) -> tuple[list[FlowExecution], str | None]:  # fmt: skip
    query = (
        select(FlowExecution)
        .join(FlowWorkflow, FlowWorkflow.id == FlowExecution.workflow_id)
        .where(_visible(user))
    )
    if workflow_id is not None:
        get_workflow(db, user, workflow_id)
        query = query.where(FlowExecution.workflow_id == workflow_id)
    if state:
        query = query.where(FlowExecution.state == state)
    if cursor:
        created, last_id = decode_cursor(cursor, 2)
        try:
            moment, ident = datetime.fromisoformat(str(created)), uuid.UUID(str(last_id))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
        query = query.where(or_(FlowExecution.created_at < moment,
                                (FlowExecution.created_at == moment) & (FlowExecution.id < ident)))  # fmt: skip
    rows = list(
        db.scalars(query.order_by(FlowExecution.created_at.desc(), FlowExecution.id.desc()).limit(limit + 1))
    )
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor([rows[-1].created_at.isoformat(), str(rows[-1].id)])
    return rows, next_cursor


def get_execution(db: Session, user: User, execution_id: uuid.UUID, need: str = "view") -> FlowExecution:
    execution = db.get(FlowExecution, execution_id)
    if execution is None:
        raise NotFound("Run not found.")
    try:
        get_workflow(db, user, execution.workflow_id, need)
    except NotFound:
        raise NotFound("Run not found.") from None
    return execution


def last_results(db: Session, workflow: FlowWorkflow) -> dict[str, dict[str, Any]]:
    recent = select(FlowExecution.id).where(FlowExecution.workflow_id == workflow.id, FlowExecution.state != "skipped") \
        .order_by(FlowExecution.created_at.desc()).limit(25)  # fmt: skip
    rows = db.scalars(select(FlowStep).where(FlowStep.execution_id.in_(recent))
                      .order_by(FlowStep.node_id, func.coalesce(FlowStep.finished_at, FlowStep.created_at).desc())
                      .ext(distinct_on(FlowStep.node_id)))  # fmt: skip
    out = {}
    for step in rows:
        out[step.node_id] = {"state": step.state, "at": (step.finished_at or step.created_at).isoformat(),
                             "summary": step_summary(step)}  # fmt: skip
    return out


def step_summary(step: FlowStep) -> str | None:
    if step.error:
        return str(step.error.get("message") or step.error.get("code"))[:200]
    if step.state == "skipped":
        return "Skipped"
    if step.state == "cancelled":
        return "Cancelled"
    if step.state == "waiting":
        return "Waiting"
    output = step.output if isinstance(step.output, dict) else {}
    if step.simulated and output.get("would"):
        return f"Would: {output['would']}"[:200]
    if step.port and step.port not in ("out",):
        return f"→ {step.port}"
    return None


# --- approvals --------------------------------------------------------------------------------------------------


def approvals(db: Session, user: User, state: str) -> list[FlowApproval]:
    query = select(FlowApproval)
    if state == "pending":
        query = query.where(FlowApproval.state == "pending")
    rows = list(
        db.scalars(query.order_by(FlowApproval.requested_at.desc()).limit(200 if state == "pending" else 100))
    )
    visible: list[FlowApproval] = []
    for approval in rows:
        if (
            engine.can_decide(user, approval)
            or approval.decided_by_id == user.id
            or user.id in (approval.user_ids or [])
        ):
            visible.append(approval)
            continue
        workflow = db.get(FlowWorkflow, approval.workflow_id)
        if workflow is not None and can_administer(access(db, user, workflow)):
            visible.append(approval)
    return visible


def decide(db: Session, user: User, approval_id: uuid.UUID, decision: str, note: str | None) -> FlowApproval:
    approval = db.get(FlowApproval, approval_id)
    if approval is None:
        raise NotFound("Approval not found.")
    if not engine.can_decide(user, approval):
        if approval.state != "pending":
            raise Conflict("This approval was already decided, expired or cancelled.")
        raise Forbidden("You can't decide this approval.")
    return engine.decide(db, approval, user, decision, note)


# --- warnings ---------------------------------------------------------------------------------------------------


def _emits(graph: dict[str, Any]) -> tuple[set[str], set[uuid.UUID]]:
    events: set[str] = set()
    calls: set[uuid.UUID] = set()
    for node in graphs.normalize(graph)["nodes"]:
        if node.get("disabled"):
            continue
        node_type = nodes.get(str(node.get("type")))
        if node_type is None:
            continue
        events.update(node_type.emits)
        if node.get("type") in ("logic.subflow", "action.flow.run_workflow"):
            target = as_uuid((node.get("config") or {}).get("workflow_id"))
            if target is not None:
                calls.add(target)
    return events, calls


def _listens(graph: dict[str, Any]) -> set[str]:
    out = set()
    for node in graphs.Graph.of(graph).triggers():
        kind = _trigger_kind(str(node.get("type")))
        if kind in ("event", "module") and not node.get("disabled"):
            out.add(str(node.get("type")).removeprefix("trigger."))
    return out


def warnings(
    db: Session, user: User, workflow: FlowWorkflow, *, cache: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Possible loops between this workflow and enabled ones (static, from triggers and ``emits``), and runs
    recently skipped by loop prevention."""
    settings = engine.flow_settings(db)
    network = cache.get("network") if cache is not None else None
    if network is None:
        network = {}
        candidates = list(db.scalars(select(FlowWorkflow).where(FlowWorkflow.enabled.is_(True),
                                                                FlowWorkflow.current_version.isnot(None))))  # fmt: skip
        for candidate in candidates:
            version = engine.current_version(db, candidate)
            if version is not None:
                network[candidate.id] = (candidate, version.graph)
        if cache is not None:
            cache["network"] = network
    network = dict(network)
    own_version = engine.current_version(db, workflow)
    network[workflow.id] = (workflow, own_version.graph if own_version else workflow.draft)
    info = {wid: (wf, *_emits(graph), _listens(graph)) for wid, (wf, graph) in network.items()}

    def links(source: uuid.UUID) -> list[tuple[uuid.UUID, str]]:
        _, events, calls, _ = info[source]
        out = []
        for target, (_, _, _, listens) in info.items():
            shared = sorted(events & listens)
            if shared:
                out.append((target, f"can cause {shared[0]}"))
            elif target in calls:
                out.append((target, "runs"))
        return out

    cycles: list[list[tuple[uuid.UUID, str]]] = []
    stack: list[tuple[uuid.UUID, list[tuple[uuid.UUID, str]]]] = [(workflow.id, [])]
    while stack and len(cycles) < 5:
        current, path = stack.pop()
        if len(path) > 6:
            continue
        for target, how in links(current):
            if target == workflow.id:
                cycles.append([*path, (current, how)])
            elif target not in {p[0] for p in path} and target != current:
                stack.append((target, [*path, (current, how)]))

    def name(wid: uuid.UUID) -> str:
        wf = info[wid][0]
        return f"“{wf.name}”" if wid == workflow.id or access(db, user, wf) else "another person's workflow"

    out: list[dict[str, Any]] = []
    for cycle in cycles:
        parts = []
        for i, (wid, how) in enumerate(cycle):
            nxt = cycle[i + 1][0] if i + 1 < len(cycle) else workflow.id
            verb = "which starts" if how.startswith("can cause") else ""
            again = " again" if nxt == workflow.id else ""
            parts.append(
                f"{name(wid)} {how}, {verb} {name(nxt)}{again}"
                if verb
                else f"{name(wid)} runs {name(nxt)}{again}"
            )
        chained = all(
            engine.limits(info[wid][0], settings).chain_events for wid, how in cycle if how.startswith("can")
        )
        members = [{"id": str(wid), "name": info[wid][0].name if access(db, user, info[wid][0]) or wid == workflow.id
                    else None} for wid, _ in cycle]  # fmt: skip
        if chained:
            message = "; ".join(parts) + ". These could start each other in a loop; Sonara stops a loop when a " \
                "workflow would start again in its own chain, or after the maximum depth."  # fmt: skip
            out.append({"kind": "cycle", "message": message, "workflows": members})
        else:
            message = "; ".join(parts) + ". They can't loop now, because events caused by workflows don't start " \
                "every one of them (“Start from events caused by workflows” is off)."  # fmt: skip
            out.append({"kind": "cycle_inactive", "message": message, "workflows": members})
    since = utcnow() - timedelta(days=1)
    skipped = db.execute(select(FlowExecution.reason, func.sum(FlowExecution.skip_count)).where(
        FlowExecution.workflow_id == workflow.id, FlowExecution.state == "skipped",
        FlowExecution.reason.in_(("loop_prevented", "depth_exceeded")), FlowExecution.created_at >= since)
        .group_by(FlowExecution.reason)).all()  # fmt: skip
    for reason, count in skipped:
        text = "would have started again in its own chain (loop prevented)" if reason == "loop_prevented" else \
            f"was more than {settings.max_depth} workflow steps deep"  # fmt: skip
        out.append({"kind": reason, "message": f"In the last day, {count} event(s) didn't start this workflow because "
                    f"it {text}.", "workflows": [{"id": str(workflow.id), "name": workflow.name}]})  # fmt: skip
    return out
