"""Sonara Flow (Phase 29): workflows, runs, executions, approvals and incoming webhooks (``/api/v1/flow``).

Routers stay thin: ``services.flow.service`` decides who may do what (see its docstring)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from fastapi.responses import JSONResponse

from sonara.api.deps import DB, Auth, ClientIP, CurrentUser, no_demo
from sonara.core.errors import Forbidden, NotFound
from sonara.models import FlowWorkflowVersion, User
from sonara.schemas.flow import (
    DecisionIn,
    DraftIn,
    GraphIn,
    ImportIn,
    RunIn,
    ShareIn,
    TemplateUseIn,
    TestIn,
    WorkflowCreate,
    WorkflowUpdate,
)
from sonara.services import audit
from sonara.services.flow import graph as graphs
from sonara.services.flow import nodes, service, views
from sonara.services.flow.entities import as_uuid

router = APIRouter(prefix="/flow", tags=["flow"])


def _flow_user(user: CurrentUser) -> User:
    if not (user.has_permission("flow.use") or user.has_permission("flow.manage")):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["flow.use"]})
    return user


FlowUser = Annotated[User, Depends(_flow_user)]
Writer = Annotated[User, Depends(no_demo("automations"))]
WorkflowId = Annotated[uuid.UUID, Path()]


def _executions(db: DB, user: User, execution_id: uuid.UUID) -> dict[str, Any]:
    return views.execution_full(db, service.get_execution(db, user, execution_id))


# --- catalogue --------------------------------------------------------------------------------------------------


@router.get("/nodes")
def catalogue(db: DB, user: FlowUser) -> dict[str, Any]:
    """Node types (with availability for you), condition fields, operators per type and expression filters."""
    return nodes.catalogue(db, user)


# --- workflows --------------------------------------------------------------------------------------------------


@router.get("/workflows")
def list_workflows(
    db: DB,
    user: FlowUser,
    scope: Annotated[Literal["personal", "shared", "system", "all"], Query()] = "all",
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> dict[str, Any]:
    rows = service.list_workflows(db, user, scope=scope, q=q)
    ctx = views.SummaryContext(db, user, rows)
    return {"items": [views.workflow_summary(ctx, w) for w in rows]}


@router.post("/workflows", status_code=status.HTTP_201_CREATED)
def create_workflow(body: WorkflowCreate, db: DB, user: FlowUser, _: Writer) -> dict[str, Any]:
    """Create a workflow (disabled). ``graph`` defaults to an empty one."""
    options = body.options.model_dump(exclude_none=True, mode="json") if body.options else {}
    workflow = service.create(db, user, name=body.name, description=body.description, scope=body.scope,
                              graph=body.graph, options=options)  # fmt: skip
    return views.workflow_full(db, user, workflow)


@router.get("/workflows/{workflow_id}")
def get_workflow(workflow_id: WorkflowId, db: DB, user: FlowUser) -> dict[str, Any]:
    workflow, level = service.get_workflow(db, user, workflow_id)
    return views.workflow_full(db, user, workflow, level)


@router.patch("/workflows/{workflow_id}")
def update_workflow(workflow_id: WorkflowId, body: WorkflowUpdate, db: DB, user: FlowUser, _: Writer,
                    ip: ClientIP) -> dict[str, Any]:  # fmt: skip
    """Rename, describe, set options (edit access) or turn on and off (owner or flow.manage). Turning on needs a
    published, valid version."""
    fields = body.model_dump(exclude_unset=True)
    workflow, level = service.get_workflow(db, user, workflow_id, "admin" if "enabled" in fields else "edit")
    if body.options is not None:
        fields["options"] = body.options.model_dump(exclude_none=True, mode="json")
    was_enabled = workflow.enabled
    service.update(db, user, workflow, fields)
    if workflow.enabled != was_enabled:
        audit.record(db, "flow.workflow.enable" if workflow.enabled else "flow.workflow.disable", actor=user,
                     target_type="flow_workflow", target_id=workflow.id, ip_address=ip,
                     details={"name": workflow.name, "scope": workflow.scope})  # fmt: skip
    return views.workflow_full(db, user, workflow, level)


@router.put("/workflows/{workflow_id}/draft")
def save_draft(workflow_id: WorkflowId, body: DraftIn, db: DB, user: FlowUser, _: Writer) -> dict[str, Any]:
    """Autosave the draft. Invalid graphs are saved (with their validation); a stale ``revision`` is a 409 whose
    ``details`` hold the current ``draft`` and ``revision``."""
    workflow, _level = service.get_workflow(db, user, workflow_id, "edit")
    revision, validation = service.save_draft(db, user, workflow, body.graph, body.revision)
    return {"revision": revision, "validation": validation}


@router.post("/workflows/{workflow_id}/validate")
def validate_graph(workflow_id: WorkflowId, body: GraphIn, db: DB, user: FlowUser) -> dict[str, Any]:
    workflow, _level = service.get_workflow(db, user, workflow_id, "edit")
    return graphs.validate(body.graph, scope=workflow.scope, db=db)


@router.post("/workflows/{workflow_id}/publish")
def publish(workflow_id: WorkflowId, db: DB, user: FlowUser, _: Writer, ip: ClientIP) -> dict[str, Any]:
    """Publish the draft as the next version (422 with ``details.errors`` when invalid). ``webhooks`` lists the
    addresses of new webhook triggers: their tokens are shown only here."""
    workflow, level = service.get_workflow(db, user, workflow_id, "edit")
    version, tokens = service.publish(db, user, workflow)
    audit.record(db, "flow.workflow.publish", actor=user, target_type="flow_workflow", target_id=workflow.id,
                 ip_address=ip, details={"version": version.number})  # fmt: skip
    return {
        "version": version.number,
        "workflow": views.workflow_full(db, user, workflow, level),
        "webhooks": tokens,
    }


@router.get("/workflows/{workflow_id}/versions")
def list_versions(workflow_id: WorkflowId, db: DB, user: FlowUser) -> dict[str, Any]:
    from sqlalchemy import select

    workflow, _level = service.get_workflow(db, user, workflow_id)
    rows = db.scalars(select(FlowWorkflowVersion).where(FlowWorkflowVersion.workflow_id == workflow.id)
                      .order_by(FlowWorkflowVersion.number.desc()))  # fmt: skip
    return {"items": [views.version_out(db, v) for v in rows]}


@router.get("/workflows/{workflow_id}/versions/{number}")
def get_version(
    workflow_id: WorkflowId, number: Annotated[int, Path(ge=1)], db: DB, user: FlowUser
) -> dict[str, Any]:
    from sqlalchemy import select

    workflow, _level = service.get_workflow(db, user, workflow_id)
    version = db.scalar(select(FlowWorkflowVersion).where(FlowWorkflowVersion.workflow_id == workflow.id,
                                                          FlowWorkflowVersion.number == number))  # fmt: skip
    if version is None:
        raise NotFound("Version not found.")
    return views.version_out(db, version, with_graph=True)


@router.post("/workflows/{workflow_id}/duplicate", status_code=status.HTTP_201_CREATED)
def duplicate(workflow_id: WorkflowId, db: DB, user: FlowUser, _: Writer) -> dict[str, Any]:
    workflow, _level = service.get_workflow(db, user, workflow_id)
    return views.workflow_full(db, user, service.duplicate(db, user, workflow))


@router.delete("/workflows/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workflow(workflow_id: WorkflowId, db: DB, user: FlowUser, _: Writer, ip: ClientIP) -> Response:
    """Cancel its active runs and delete it with its versions, history and approvals (owner or flow.manage)."""
    workflow, _level = service.get_workflow(db, user, workflow_id, "admin")
    service.delete(db, user, workflow, ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/workflows/{workflow_id}/shares")
def set_shares(workflow_id: WorkflowId, body: list[ShareIn], db: DB, user: FlowUser, _: Writer,
               ip: ClientIP) -> dict[str, Any]:  # fmt: skip
    """Replace the shares (owner or flow.manage). Sharing a personal workflow makes it a shared one."""
    workflow, level = service.get_workflow(db, user, workflow_id, "admin")
    service.set_shares(db, user, workflow, [s.model_dump() for s in body])
    audit.record(db, "flow.workflow.share", actor=user, target_type="flow_workflow", target_id=workflow.id,
                 ip_address=ip, details={"shares": len(body)})  # fmt: skip
    return views.workflow_full(db, user, workflow, level)


@router.post("/workflows/{workflow_id}/suspend")
def suspend(workflow_id: WorkflowId, db: DB, user: FlowUser, _: Writer, ip: ClientIP) -> dict[str, Any]:
    workflow, level = service.get_workflow(db, user, workflow_id, "admin")
    service.suspend_workflow(db, user, workflow)
    audit.record(db, "flow.workflow.suspend", actor=user, target_type="flow_workflow", target_id=workflow.id,
                 ip_address=ip)  # fmt: skip
    return views.workflow_full(db, user, workflow, level)


@router.post("/workflows/{workflow_id}/resume")
def resume(workflow_id: WorkflowId, db: DB, user: FlowUser, _: Writer, ip: ClientIP) -> dict[str, Any]:
    workflow, level = service.get_workflow(db, user, workflow_id, "admin")
    service.resume_workflow(db, user, workflow)
    audit.record(db, "flow.workflow.resume", actor=user, target_type="flow_workflow", target_id=workflow.id,
                 ip_address=ip)  # fmt: skip
    return views.workflow_full(db, user, workflow, level)


@router.get("/workflows/{workflow_id}/warnings")
def warnings(workflow_id: WorkflowId, db: DB, user: FlowUser) -> dict[str, Any]:
    workflow, _level = service.get_workflow(db, user, workflow_id)
    return {"items": service.warnings(db, user, workflow)}


@router.get("/workflows/{workflow_id}/last-results")
def last_results(workflow_id: WorkflowId, db: DB, user: FlowUser) -> dict[str, Any]:
    workflow, _level = service.get_workflow(db, user, workflow_id)
    return {"nodes": service.last_results(db, workflow)}


@router.post("/workflows/{workflow_id}/webhooks/{node_id}/token")
def regenerate_webhook(workflow_id: WorkflowId, node_id: Annotated[str, Path(max_length=64)], db: DB,
                       user: FlowUser, _: Writer) -> dict[str, Any]:  # fmt: skip
    """A new secret address for a published webhook trigger (the old one stops working; shown once)."""
    workflow, _level = service.get_workflow(db, user, workflow_id, "admin")
    return service.regenerate_webhook(db, workflow, node_id)


# --- import, export and templates -------------------------------------------------------------------------------


@router.get("/workflows/{workflow_id}/export")
def export_workflow(workflow_id: WorkflowId, db: DB, user: FlowUser,
                    version: Annotated[int | None, Query(ge=1)] = None) -> dict[str, Any]:  # fmt: skip
    """The portable file (``<name>.sonara-flow.json``) of the draft, or of a published ``version``: without secrets,
    this server's ids and owner data (``needs_setup`` lists what was removed)."""
    from sqlalchemy import select

    from sonara.services.flow import portable

    workflow, _level = service.get_workflow(db, user, workflow_id)
    graph = workflow.draft
    if version is not None:
        row = db.scalar(select(FlowWorkflowVersion).where(FlowWorkflowVersion.workflow_id == workflow.id,
                                                          FlowWorkflowVersion.number == version))  # fmt: skip
        if row is None:
            raise NotFound("Version not found.")
        graph = row.graph
    return portable.export(db, workflow, graph)


@router.post("/import", status_code=status.HTTP_201_CREATED)
def import_workflow(request: Request, body: ImportIn, db: DB, user: FlowUser, _: Writer,
                    ip: ClientIP) -> dict[str, Any]:  # fmt: skip
    """Import a portable file as a new workflow: switched off and unpublished (it never runs before you review,
    publish and enable it). Returns ``{workflow, review}``."""
    from sonara.services.flow import portable

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > portable.MAX_FILE + 64 * 1024:
        raise portable.FileTooLarge(
            f"A workflow file can be at most {portable.MAX_FILE // (1024 * 1024)} MB."
        )
    workflow, review = portable.import_file(db, user, body.file, name=body.name)
    audit.record(db, "flow.workflow.import", actor=user, target_type="flow_workflow", target_id=workflow.id,
                 ip_address=ip, details={"name": workflow.name, "scope": workflow.scope})  # fmt: skip
    return {"workflow": views.workflow_full(db, user, workflow), "review": review}


@router.get("/templates")
def list_templates(db: DB, user: FlowUser) -> dict[str, Any]:
    """Workflow templates in the registry this server reads; official ones are signed with the official key."""
    from sonara.services.flow import portable
    from sonara.services.modules import registry

    states = registry.fetch_all()
    return {"items": portable.template_items(states),
            "configured": any(s["configured"] for s in states.values())}  # fmt: skip


@router.post("/templates/{template_id}/use", status_code=status.HTTP_201_CREATED)
def use_template(template_id: Annotated[str, Path(max_length=64)], db: DB, user: FlowUser, _: Writer,
                 ip: ClientIP, body: TemplateUseIn | None = None) -> dict[str, Any]:  # fmt: skip
    """Create a workflow from a template (checksum and signature checked), switched off and unpublished, with the
    same ``review`` as an import (in the answer, next to the workflow's fields)."""
    from sonara.services.flow import portable

    workflow, review, found = portable.use_template(db, user, template_id, version=body.version if body else None,
                                                    name=body.name if body else None)  # fmt: skip
    audit.record(db, "flow.template.use", actor=user, target_type="flow_workflow", target_id=workflow.id,
                 ip_address=ip, details={"template": template_id, "version": found["release"]["version"],
                                         "official": bool(found["entry"].get("official")), "sha256": found["digest"]})  # fmt: skip
    return {**views.workflow_full(db, user, workflow), "review": review}


# --- runs -------------------------------------------------------------------------------------------------------


@router.post("/workflows/{workflow_id}/run")
def run_workflow(workflow_id: WorkflowId, body: RunIn, db: DB, auth: Auth, _: Writer) -> dict[str, Any]:
    """Run the current version now (manual trigger). Also for API keys with the ``flow:run`` scope."""
    user = _flow_user(auth.user)
    workflow, _level = service.get_workflow(db, user, workflow_id, "run")
    execution = service.run(db, user, workflow, entity_type=body.entity_type, entity_id=body.entity_id,
                            inputs=body.input, via_api=auth.api_key is not None)  # fmt: skip
    return views.execution_full(db, execution)


@router.post("/workflows/{workflow_id}/test")
def run_test(workflow_id: WorkflowId, body: TestIn, db: DB, user: FlowUser, _: Writer) -> dict[str, Any]:
    """A dry run of ``graph`` (default: the draft): simulated actions, no waits, approvals as ``approvals``."""
    workflow, _level = service.get_workflow(db, user, workflow_id, "edit")
    execution = service.test_run(db, user, workflow, graph=body.graph,
                                 sample=body.sample.model_dump(mode="json") if body.sample else None,
                                 approvals=body.approvals)  # fmt: skip
    return views.execution_full(db, execution)


@router.get("/manual")
def manual(db: DB, user: FlowUser,
           entity_type: Annotated[Literal["track", "album", "artist", "playlist"], Query()]) -> dict[str, Any]:  # fmt: skip
    """Workflows you can run on this kind of item (context menus)."""
    return {
        "items": [{"id": str(w.id), "name": w.name} for w in service.manual_workflows(db, user, entity_type)]
    }


@router.get("/people")
def people(
    db: DB,
    user: FlowUser,
    q: Annotated[str, Query(max_length=64)] = "",
    ids: Annotated[str | None, Query(max_length=2000)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    """People to choose in step settings: active accounts (you included) matched by user name or display name, or
    ``ids`` (comma-separated) to name people chosen earlier."""
    chosen = None
    if ids is not None:
        chosen = [u for u in (as_uuid(part) for part in ids.split(",")[:50]) if u is not None]
    return {"items": service.find_people(db, q, chosen, limit)}


# --- executions -------------------------------------------------------------------------------------------------


@router.get("/executions")
def list_executions(
    db: DB,
    user: FlowUser,
    workflow_id: Annotated[uuid.UUID | None, Query()] = None,
    state: Annotated[Literal["pending", "running", "waiting", "awaiting_approval", "completed", "partial", "failed",
                             "cancelled", "timed_out", "skipped"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=500)] = None,
) -> dict[str, Any]:  # fmt: skip
    rows, next_cursor = service.executions_page(db, user, workflow_id=workflow_id, state=state, limit=limit,
                                                cursor=cursor)  # fmt: skip
    return {"items": views.executions_list(db, rows), "next_cursor": next_cursor}


@router.get("/executions/{execution_id}")
def get_execution(execution_id: uuid.UUID, db: DB, user: FlowUser) -> dict[str, Any]:
    return _executions(db, user, execution_id)


@router.post("/executions/{execution_id}/cancel")
def cancel_execution(execution_id: uuid.UUID, db: DB, user: FlowUser, _: Writer) -> dict[str, Any]:
    """Cancel: pending, waiting and approval steps stop at once; a running step finishes its node first."""
    from sonara.services.flow import engine

    execution = service.get_execution(db, user, execution_id, "run")
    engine.cancel(db, execution)
    return views.execution_full(db, execution)


@router.post("/executions/{execution_id}/retry")
def retry_execution(execution_id: uuid.UUID, db: DB, user: FlowUser, _: Writer) -> dict[str, Any]:
    """Start a new execution with the same trigger, on the current version."""
    execution = service.get_execution(db, user, execution_id, "run")
    return views.execution_full(db, service.retry(db, user, execution))


# --- approvals --------------------------------------------------------------------------------------------------


@router.get("/approvals")
def list_approvals(db: DB, user: CurrentUser,
                   state: Annotated[Literal["pending", "all"], Query()] = "pending") -> dict[str, Any]:  # fmt: skip
    """Approvals you can decide (or decided, or that belong to workflows you manage)."""
    return {"items": [views.approval_out(db, user, a) for a in service.approvals(db, user, state)]}


@router.post("/approvals/{approval_id}")
def decide(approval_id: uuid.UUID, body: DecisionIn, db: DB, user: CurrentUser, _: Writer) -> dict[str, Any]:
    approval = service.decide(db, user, approval_id, body.decision, body.note)
    return views.approval_out(db, user, approval)


# --- incoming webhooks ------------------------------------------------------------------------------------------


@router.post("/hooks/{token}", status_code=status.HTTP_202_ACCEPTED)
async def receive_webhook(token: Annotated[str, Path(max_length=200)], request: Request) -> JSONResponse:
    """Start a webhook-triggered run (no sign-in: the secret address authenticates; signed when the trigger has a
    secret). JSON body up to 64 KB. Answers ``202 {execution_id}`` or ``202 {skipped: reason}``."""
    from starlette.concurrency import run_in_threadpool

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > service.MAX_WEBHOOK_BODY:
        raise service.PayloadTooLarge("A webhook body can be at most 64 KB.")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > service.MAX_WEBHOOK_BODY:
            raise service.PayloadTooLarge("A webhook body can be at most 64 KB.")
    headers = {k.lower(): v for k, v in request.headers.items()}
    result = await run_in_threadpool(_receive, token, body, headers)
    return JSONResponse(result, status_code=status.HTTP_202_ACCEPTED)


def _receive(token: str, body: bytes, headers: dict[str, str]) -> dict[str, Any]:
    from sonara.db.session import session_scope

    with session_scope() as db:
        return service.receive_webhook(db, token, body, headers)
