"""Revisions of Flow workflows (Phase 40, spec 55.25): the owner's history of a workflow (for system workflows, Flow
administrators'), next to the graphs Flow keeps as numbered versions (``flow_workflow_versions``, VG27).

* A revision holds what a version doesn't: name, description, scope, owner, enabled and suspended state, options
  (rate limits, daily acquisitions, ...), origin, the published version number, shares and the trigger index
  (schedules, events, manual and webhook triggers without their tokens or secrets). It is captured before options,
  enabled state or shares change and before each publish.
* Restoring a revision puts back the name, description, options and shares through Flow's service (which checks them
  again). It never turns a workflow on: a workflow that was off in the revision is turned off, one that was on stays
  as it is now. The graph is not part of it (see versions below).
* Versions: :func:`compare_versions` shows nodes, connections and variables added, removed or changed between two
  versions (or a version and the draft; secret values only as "changed"). :func:`restore_version` copies a version's
  graph into the draft **with its encrypted secrets** (the stored ``enc:v1:`` values, never the masked ``"__set__"``
  the editor sees, VG26), turns off "permanently …" confirmations as an import does (``portable.force_off``) and
  returns the review an import gets. The graph stays a draft until someone publishes it (review-required), and when
  it holds destructive, outside-service or acquisition nodes the workflow is turned off as well.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import ColumnElement, select, true
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    FlowTrigger,
    FlowWorkflow,
    FlowWorkflowShare,
    FlowWorkflowVersion,
    Role,
    User,
    VaultRevision,
)
from sonara.services.vault import revisions


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


# --- capture and state ------------------------------------------------------------------------------------------


def capture_workflow(db: Session, workflow: FlowWorkflow, actor: User | None, summary: str, *,
                     significant: bool = False, source: str = "user") -> None:  # fmt: skip
    revisions.capture(db, entity_type="flow_workflow", entity_id=str(workflow.id), owner_id=workflow.owner_id,
                      actor_id=actor.id if actor else None, source=source, significant=significant,
                      summary=summary)  # fmt: skip


def workflow_state(db: Session, workflow: FlowWorkflow) -> dict[str, Any]:
    shares = db.execute(select(FlowWorkflowShare.user_id, FlowWorkflowShare.role_code, FlowWorkflowShare.access)
                        .where(FlowWorkflowShare.workflow_id == workflow.id))  # fmt: skip
    triggers = db.scalars(select(FlowTrigger).where(FlowTrigger.workflow_id == workflow.id)
                          .order_by(FlowTrigger.node_id))  # fmt: skip
    return {
        "name": workflow.name, "description": workflow.description, "scope": workflow.scope,
        "owner_id": workflow.owner_id, "enabled": workflow.enabled, "suspended": workflow.suspended,
        "options": dict(workflow.options or {}), "origin": workflow.origin, "current_version": workflow.current_version,
        "shares": sorted(({"user_id": str(s.user_id) if s.user_id else None, "role_code": s.role_code,
                           "access": s.access} for s in shares),
                         key=lambda s: (s["user_id"] or "", s["role_code"] or "")),
        # the trigger index (webhook tokens and secrets stay out: only that there is a webhook trigger)
        "triggers": [{"node_id": t.node_id, "kind": t.kind, "event_type": t.event_type, "entity_type": t.entity_type,
                      "config": {k: v for k, v in (t.config or {}).items() if k != "anchor"}} for t in triggers],
    }  # fmt: skip


def _load(db: Session, entity_id: str) -> FlowWorkflow | None:
    workflow_id = _uuid(entity_id)
    return db.get(FlowWorkflow, workflow_id) if workflow_id is not None else None


def _scope(user: User) -> ColumnElement[bool]:
    if user.has_permission("flow.manage"):
        return true()
    return VaultRevision.owner_id == user.id


def _details(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "scope": state.get("scope"),
        "enabled": state.get("enabled"),
        "version": state.get("current_version"),
    }


# --- restore a revision -----------------------------------------------------------------------------------------


def _usable_shares(
    db: Session, shares: list[dict[str, Any]], owner_id: uuid.UUID | None
) -> tuple[list[dict[str, Any]], int]:
    usable, dropped = [], 0
    for share in shares:
        user_id, role = _uuid(share.get("user_id")), share.get("role_code")
        if user_id is not None:
            person = db.get(User, user_id)
            if person is None or person.kind != "person" or person.id == owner_id:
                dropped += 1
                continue
            usable.append({"user_id": user_id, "role": None, "access": share.get("access")})
        elif role and db.scalar(select(Role.id).where(Role.code == role)) is not None:
            usable.append({"user_id": None, "role": role, "access": share.get("access")})
        else:
            dropped += 1
    return usable, dropped


def _restore(db: Session, user: User, workflow: FlowWorkflow | None, revision: VaultRevision,
             request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    from pydantic import ValidationError as PydanticValidationError

    from sonara.schemas.flow import FlowOptionsIn
    from sonara.services import settings_changes
    from sonara.services.flow import service

    del request
    assert workflow is not None
    workflow, _level = service.get_workflow(db, user, workflow.id, "admin")
    state = revision.state or {}
    notes: list[str] = []
    try:
        options = FlowOptionsIn.model_validate(state.get("options") or {}).model_dump(
            exclude_none=True, mode="json"
        )
    except PydanticValidationError as exc:
        raise settings_changes.validation_failed(exc) from exc
    fields: dict[str, Any] = {"name": state.get("name") or workflow.name, "description": state.get("description"),
                              "options": options}  # fmt: skip
    if workflow.enabled and not state.get("enabled"):
        fields["enabled"] = False
    elif state.get("enabled") and not workflow.enabled:
        notes.append("It stays off: turn it on when you're ready.")
    service.update(db, user, workflow, fields)
    if workflow.scope != "system":
        shares, dropped = _usable_shares(db, list(state.get("shares") or []), workflow.owner_id)
        if [(s["user_id"], s["role_code"], s["access"]) for s in workflow_state(db, workflow)["shares"]] != [
                (str(s["user_id"]) if s["user_id"] else None, s["role"], s["access"]) for s in shares]:  # fmt: skip
            service.set_shares(db, user, workflow, shares)
        if dropped:
            notes.append(f"{dropped} share(s) couldn't come back: the person or role no longer exists.")
    version = state.get("current_version")
    if version is not None and version != workflow.current_version:
        notes.append(f"This revision ran version {version}. Restore that version from the workflow's versions to "
                     "bring its steps back.")  # fmt: skip
    return {"entity_id": str(workflow.id), "notes": notes}


revisions.register(revisions.Kind(
    entity_type="flow_workflow", label="Workflow", load=_load, state=workflow_state,
    owner_of=lambda workflow: workflow.owner_id, scope=_scope, restorer=_restore, details=_details))  # fmt: skip


# --- versions ---------------------------------------------------------------------------------------------------


def _version(db: Session, workflow: FlowWorkflow, number: int) -> FlowWorkflowVersion:
    version = db.scalar(select(FlowWorkflowVersion).where(FlowWorkflowVersion.workflow_id == workflow.id,
                                                          FlowWorkflowVersion.number == number))  # fmt: skip
    if version is None:
        raise NotFound(f"Version {number} not found.")
    return version


def _label(node: dict[str, Any]) -> str:
    return str(node.get("label") or node.get("type") or node.get("id"))


def _edge_key(edge: dict[str, Any]) -> tuple[str, str, str, str]:
    return (str(edge.get("source")), str(edge.get("source_port") or ""), str(edge.get("target")),
            str(edge.get("target_port") or ""))  # fmt: skip


def graph_diff(db: Session, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Nodes, connections and variables added, removed or changed. Secret fields show only that they changed."""
    from sonara.services.flow import graph as graphs
    from sonara.services.flow import nodes

    a, b = graphs.normalize(before), graphs.normalize(after)
    nodes_a = {str(n.get("id")): n for n in a["nodes"]}
    nodes_b = {str(n.get("id")): n for n in b["nodes"]}

    def summary(node: dict[str, Any]) -> dict[str, Any]:
        return {"node_id": node.get("id"), "type": node.get("type"), "label": _label(node)}

    changed = []
    for node_id in [n for n in nodes_b if n in nodes_a]:
        old, new = nodes_a[node_id], nodes_b[node_id]
        secret = set(graphs.secret_fields(nodes.get(str(new.get("type")), db)))
        config_a = old.get("config") if isinstance(old.get("config"), dict) else {}
        config_b = new.get("config") if isinstance(new.get("config"), dict) else {}
        config = []
        for key in sorted(set(config_a) | set(config_b)):
            if config_a.get(key) == config_b.get(key):
                continue
            config.append({"key": key, "secret": True} if key in secret
                          else {"key": key, "before": config_a.get(key), "after": config_b.get(key)})  # fmt: skip
        fields = [{"field": f, "before": old.get(f), "after": new.get(f)}
                  for f in ("type", "label", "disabled", "group") if old.get(f) != new.get(f)]  # fmt: skip
        moved = old.get("position") != new.get("position")
        if config or fields or moved:
            changed.append({**summary(new), "config": config, "fields": fields, "moved": moved})
    edges_a = {_edge_key(e) for e in a["edges"]}
    edges_b = {_edge_key(e) for e in b["edges"]}

    def edge_out(key: tuple[str, str, str, str]) -> dict[str, Any]:
        return {
            "source": key[0],
            "source_port": key[1] or None,
            "target": key[2],
            "target_port": key[3] or None,
        }

    variables_a = {str(v.get("name")): v for v in a["variables"] if isinstance(v, dict)}
    variables_b = {str(v.get("name")): v for v in b["variables"] if isinstance(v, dict)}
    return {
        "nodes": {"added": [summary(nodes_b[n]) for n in nodes_b if n not in nodes_a],
                  "removed": [summary(nodes_a[n]) for n in nodes_a if n not in nodes_b], "changed": changed},
        "edges": {"added": [edge_out(k) for k in sorted(edges_b - edges_a)],
                  "removed": [edge_out(k) for k in sorted(edges_a - edges_b)]},
        "variables": {"added": sorted(set(variables_b) - set(variables_a)),
                      "removed": sorted(set(variables_a) - set(variables_b)),
                      "changed": sorted(n for n in variables_a if n in variables_b
                                        and variables_a[n] != variables_b[n])},
    }  # fmt: skip


def compare_versions(
    db: Session, user: User, workflow_id: uuid.UUID, a: int, b: int | None
) -> dict[str, Any]:
    """What changed from version ``a`` to version ``b`` (None: to the draft). Needs view access to the workflow."""
    from sonara.services.flow import service

    workflow, _level = service.get_workflow(db, user, workflow_id)
    before = _version(db, workflow, a).graph
    after = workflow.draft if b is None else _version(db, workflow, b).graph
    return {"workflow_id": workflow.id, "a": a, "b": b, "draft": b is None, **graph_diff(db, before, after)}


def _acquisition_nodes(db: Session, graph: dict[str, Any]) -> list[dict[str, Any]]:
    from sonara.services.flow import graph as graphs
    from sonara.services.flow import nodes

    out = []
    for node in graphs.normalize(graph)["nodes"]:
        node_type = nodes.get(str(node.get("type")), db)
        if node_type is not None and node_type.quota == "acquisition":
            out.append({"node_id": node.get("id"), "label": _label(node),
                        "message": "Can download music (counted against the daily acquisitions)."})  # fmt: skip
    return out


def restore_version(db: Session, user: User, workflow_id: uuid.UUID, number: int, *,
                    discard_draft: bool = False) -> dict[str, Any]:  # fmt: skip
    """Copy version ``number``'s graph into the draft (edit access). Refuses (409 ``draft_unpublished``) when the
    draft holds changes that aren't published unless ``discard_draft``."""
    from sonara.services import audit
    from sonara.services.flow import engine, intake, portable, service
    from sonara.services.flow import graph as graphs

    workflow, _level = service.get_workflow(db, user, workflow_id, "edit")
    locked = db.get(FlowWorkflow, workflow.id, with_for_update=True, populate_existing=True)
    assert locked is not None
    version = _version(db, locked, number)
    current = engine.current_version(db, locked)
    published = current.graph if current is not None else graphs.empty_graph()
    if not discard_draft and graphs.canonical(graphs.normalize(locked.draft)) != graphs.canonical(
            graphs.normalize(published)):  # fmt: skip
        raise Conflict("The draft has changes that aren't published. Publish them, or restore anyway to discard them.",
                       details={"reason": "draft_unpublished"})  # fmt: skip
    # the stored graph, encrypted secrets included (never the masked one the editor shows: VG26)
    graph = graphs.seal_secrets(json.loads(json.dumps(version.graph)), [version.graph])
    turned_off = portable.force_off(graph, db)
    validation = graphs.validate(graph, scope=locked.scope, publish=True, db=db)
    review = portable.review(db, user, graph, listed=[], turned_off=turned_off, validation=validation,
                             scope=locked.scope)  # fmt: skip
    review["acquisition"] = _acquisition_nodes(db, graph)
    risky = bool(review["destructive"] or review["external"] or review["acquisition"])
    capture_workflow(
        db, locked, user, f"Before version {number} was restored", significant=True, source="restore"
    )
    locked.draft = graph
    locked.draft_revision += 1
    locked.draft_updated_at = utcnow()
    locked.draft_updated_by_id = user.id
    turned_off_workflow = False
    if risky and locked.enabled:
        locked.enabled = False
        turned_off_workflow = True
        intake.invalidate()
    db.flush()
    audit.record(db, "flow.workflow.version_restore", actor=user, target_type="flow_workflow", target_id=locked.id,
                 details={"version": number, "turned_off": turned_off_workflow, "risky": risky})  # fmt: skip
    return {"workflow_id": locked.id, "version": number, "draft_revision": locked.draft_revision,
            "review_required": True, "risky": risky, "enabled": locked.enabled, "turned_off": turned_off_workflow,
            "confirmations_turned_off": turned_off, "review": review}  # fmt: skip
