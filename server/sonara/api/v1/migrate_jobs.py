"""Sonara Migration (Phase 38): plans (the wizard's server-side draft, user mappings, templates, sync, cutover), jobs
(preview, approval, control, reports, rollback, follow-up automation) and the review queue. Every route needs
``migration.use``; services enforce ownership (someone else's plan, job or review answers 404) and the administrator
rules (server sources, user mappings, destructive steps, everyone's data). Async work answers 202 with the job.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import Response, status
from fastapi.responses import StreamingResponse

from sonara.api.deps import DB
from sonara.api.migrate_common import (
    Cursor,
    Limit,
    MigrationAdmin,
    Migrator,
    job_cursor,
    migration_router,
    next_job_cursor,
    obj,
    out,
)
from sonara.core.errors import Conflict, Forbidden
from sonara.models import MigrationJob, User
from sonara.schemas.migrate import (
    JobStateIn,
    MigrationApproveIn,
    MigrationFollowupIn,
    MigrationJobIn,
    MigrationPlanIn,
    MigrationPlanPatch,
    MigrationReviewBulkIn,
    MigrationReviewResolveIn,
    MigrationSyncIn,
    MigrationTemplateApplyIn,
    MigrationUserMappingIn,
    MigrationWizardStepIn,
)
from sonara.services.migrate import (
    accounts,
    automation,
    cutover,
    engine,
    journal,
    plans,
    reports,
    reviews,
    rollback,
    sync,
    templates,
    views,
    wizard,
)
from sonara.services.vault import restore_explorer

router = migration_router()


def _everyone(user: User, everyone: bool) -> bool:
    if everyone and not user.has_permission("migration.manage"):
        raise Forbidden("Only administrators see everyone's migrations.")
    return everyone


def _job(db: DB, job: MigrationJob, user: User | None = None) -> dict[str, Any]:
    data = views.job_view(db, job).to_json()
    if user is not None:
        data["vault_comparison"] = restore_explorer.migration_comparison(db, user, job)
    return obj(data)


# --- plans --------------------------------------------------------------------------------------------------------


@router.get("/plans")
def migration_plans(db: DB, user: Migrator, state: Literal["draft", "ready", "archived"] | None = None,
                    source_id: uuid.UUID | None = None, everyone: bool = False, limit: Limit = 200) -> dict[str, Any]:  # fmt: skip
    """Your saved configurations (plans), newest first."""
    rows = plans.list_plans(db, user, state=state, source_id=source_id, everyone=_everyone(user, everyone),
                            limit=limit)  # fmt: skip
    return {"items": [out(plans.out(db, p)) for p in rows]}


@router.post("/plans", status_code=status.HTTP_201_CREATED)
def migration_plan_create(body: MigrationPlanIn, db: DB, user: Migrator) -> dict[str, Any]:
    plan = plans.create(db, user, source_id=body.source_id, name=body.name, mode=body.mode, categories=body.categories,
                        media_mode=body.media_mode, matching=body.matching, metadata_policy=body.metadata_policy,
                        playlist_conflict=body.playlist_conflict, automation_policy=body.automation_policy,
                        sync=body.sync, template_ref=body.template_ref, wizard_step=body.wizard_step)  # fmt: skip
    return obj(plans.out(db, plan))


@router.get("/plans/{plan_id}")
def migration_plan(plan_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    return obj(plans.out(db, plans.get_for(db, user, plan_id)))


@router.patch("/plans/{plan_id}")
def migration_plan_update(
    plan_id: uuid.UUID, body: MigrationPlanPatch, db: DB, user: Migrator
) -> dict[str, Any]:
    plan = plans.update(db, user, plans.get_for(db, user, plan_id), **body.model_dump(exclude_unset=True))
    return obj(plans.out(db, plan))


@router.delete("/plans/{plan_id}", status_code=status.HTTP_204_NO_CONTENT)
def migration_plan_archive(plan_id: uuid.UUID, db: DB, user: Migrator) -> Response:
    """Archive a plan (its jobs, reports and mappings stay)."""
    plans.archive(db, user, plans.get_for(db, user, plan_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/plans/{plan_id}/wizard")
def migration_plan_wizard(
    plan_id: uuid.UUID, body: MigrationWizardStepIn, db: DB, user: Migrator
) -> dict[str, Any]:
    """Complete one wizard step (validated server-side; the draft resumes from ``wizard_step``)."""
    plan = wizard.advance(db, user, plans.get_for(db, user, plan_id), body.step, body.data)
    return obj(plans.out(db, plan))


@router.post("/plans/{plan_id}/template")
def migration_plan_template(
    plan_id: uuid.UUID, body: MigrationTemplateApplyIn, db: DB, user: Migrator
) -> dict[str, Any]:
    """Apply a plan preset (a ``migration_plan`` template's content) to a draft."""
    plan = plans.get_for(db, user, plan_id)
    data = templates.validate_plan_template(body.content)
    plan = templates.apply_template(db, user, plan, data, ref=body.ref)
    return obj(plans.out(db, plan))


@router.get("/plans/{plan_id}/user-mappings")
def migration_plan_user_mappings(plan_id: uuid.UUID, db: DB, user: MigrationAdmin) -> dict[str, Any]:
    """Where each source user's data goes, with the conflicts to resolve before a migration (MX): two source accounts
    onto one, an account mapped elsewhere, excluded accounts with data."""
    plan = plans.get_for(db, user, plan_id)
    return {
        "items": out(plans.out(db, plan)["user_mappings"]),
        "conflicts": out(accounts.conflicts(db, plan)),
    }


@router.put("/plans/{plan_id}/user-mappings")
def migration_plan_set_user_mapping(plan_id: uuid.UUID, body: MigrationUserMappingIn, db: DB,
                                    user: MigrationAdmin) -> dict[str, Any]:  # fmt: skip
    """Confirm where one source user's data goes (existing account, a new inactive account with a claim invitation,
    a historical profile, or excluded)."""
    plan = plans.get_for(db, user, plan_id)
    plans.set_user_mapping(db, user, plan, source_user_id=body.source_user_id, action=body.action,
                           user_id=body.user_id, source_user_name=body.source_user_name)  # fmt: skip
    return obj(plans.out(db, plan))


@router.delete("/plans/{plan_id}/user-mappings/{source_user_id}", status_code=status.HTTP_204_NO_CONTENT)
def migration_plan_delete_user_mapping(plan_id: uuid.UUID, source_user_id: str, db: DB,
                                       user: MigrationAdmin) -> Response:  # fmt: skip
    plans.delete_user_mapping(db, user, plans.get_for(db, user, plan_id), source_user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/plans/{plan_id}/sync", status_code=status.HTTP_202_ACCEPTED)
def migration_plan_sync_now(plan_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Synchronize now (one way, source to Sonara): a ``sync`` job queued for its preview."""
    return _job(db, sync.request(db, plans.get_for(db, user, plan_id), user))


@router.put("/plans/{plan_id}/sync")
def migration_plan_sync(plan_id: uuid.UUID, body: MigrationSyncIn, db: DB, user: Migrator) -> dict[str, Any]:
    """Manual or scheduled synchronization (one way; never writes back to the source)."""
    plan = sync.schedule(db, plans.get_for(db, user, plan_id), user, body.model_dump())
    return obj(plans.out(db, plan))


@router.get("/plans/{plan_id}/cutover")
def migration_plan_cutover(plan_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """The cutover checklist (§54.34): what's left before you stop using the old app."""
    return {"items": out(cutover.checklist(db, plans.get_for(db, user, plan_id), user))}


@router.post("/plans/{plan_id}/cutover")
def migration_plan_mark_cut_over(plan_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Mark the plan as cut over (records it; never touches the source)."""
    plan = cutover.mark_cut_over(db, plans.get_for(db, user, plan_id), user)
    return obj(plans.out(db, plan))


# --- jobs ---------------------------------------------------------------------------------------------------------


@router.get("/jobs")
def migration_jobs(db: DB, user: Migrator, state: JobStateIn | None = None,
                   kind: Literal["import", "sync", "rollback", "export_bundle"] | None = None,
                   active: bool = False, source_id: uuid.UUID | None = None, plan_id: uuid.UUID | None = None,
                   everyone: bool = False, limit: Limit = 50, cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    """Your migrations, newest first (``active``: only those not finished)."""
    rows = engine.list_jobs(db, user, state=state, kind=kind, active_only=active, source_id=source_id,
                            plan_id=plan_id, everyone=_everyone(user, everyone), before=job_cursor(cursor),
                            limit=limit)  # fmt: skip
    return {"items": [out(views.job_view(db, j, with_stages=False).to_json()) for j in rows],
            "next_cursor": next_job_cursor(rows, limit)}  # fmt: skip


@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED)
def migration_job_create(body: MigrationJobIn, db: DB, user: Migrator) -> dict[str, Any]:
    """Start a migration from a plan: queued for its preview (a dry run that writes nothing). 409 ``job_active`` when
    the source already has one in progress (``details.job_id``)."""
    plan = plans.get_for(db, user, body.plan_id)
    return _job(db, engine.create_job(db, plan, user, kind=body.kind))


@router.get("/jobs/{job_id}")
def migration_job(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """A migration with its stages and counters, and ``vault_comparison`` (Sonara Vault's post-migration comparison:
    the recovery points before and after the run, for ``POST /vault/recovery-points/compare``; ``null`` without
    ``vault.use``)."""
    return _job(db, engine.get_job(db, user, job_id), user)


@router.get("/jobs/{job_id}/preview")
def migration_job_preview(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """The preview (§54.12): per category counts, unsupported items, proposed destructive steps, warnings, storage
    and transfer. ``fingerprint`` is what approval quotes back. 409 ``no_preview`` until it's made."""
    job = engine.get_job(db, user, job_id)
    if not job.preview:
        raise Conflict("The preview isn't ready yet.", details={"reason": "no_preview", "state": job.state})
    return obj({"job_id": job.id, "fingerprint": job.preview_fingerprint, "expires_at": job.preview_expires_at,
                "preview": job.preview})  # fmt: skip


@router.post("/jobs/{job_id}/preview", status_code=status.HTTP_202_ACCEPTED)
def migration_job_repreview(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Make the preview again (it expired, or the plan or source changed)."""
    return _job(db, engine.request_preview(db, engine.get_job(db, user, job_id), user))


@router.post("/jobs/{job_id}/approve", status_code=status.HTTP_202_ACCEPTED)
def migration_job_approve(
    job_id: uuid.UUID, body: MigrationApproveIn, db: DB, user: Migrator
) -> dict[str, Any]:
    """Approve the preview you saw and start (409 ``preview_stale`` when it expired or changed; 422 without
    ``confirm_destructive`` when it replaces or removes something; 409 ``approval_refused`` with the problems)."""
    job = engine.approve(db, engine.get_job(db, user, job_id), user, confirm_destructive=body.confirm_destructive,
                         automation_policy=body.automation_policy, start=body.start,
                         preview_fingerprint=body.preview_fingerprint)  # fmt: skip
    return _job(db, job)


@router.post("/jobs/{job_id}/start", status_code=status.HTTP_202_ACCEPTED)
def migration_job_start(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Start an approved migration that waits paused (never approves)."""
    return _job(db, engine.start(db, engine.get_job(db, user, job_id), user))


@router.post("/jobs/{job_id}/pause")
def migration_job_pause(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Pause (a running migration stops after its current batch)."""
    return _job(db, engine.pause(db, engine.get_job(db, user, job_id), user))


@router.post("/jobs/{job_id}/resume", status_code=status.HTTP_202_ACCEPTED)
def migration_job_resume(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Continue from the last checkpoint."""
    return _job(db, engine.resume(db, engine.get_job(db, user, job_id), user))


@router.post("/jobs/{job_id}/cancel")
def migration_job_cancel(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Stop for good. What was imported stays (roll it back to remove it)."""
    return _job(db, engine.cancel(db, engine.get_job(db, user, job_id), user))


@router.post("/jobs/{job_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def migration_job_retry(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Run what failed again (what was imported is recognized, never duplicated)."""
    return _job(db, engine.retry(db, engine.get_job(db, user, job_id), user))


@router.post("/jobs/{job_id}/sync", status_code=status.HTTP_202_ACCEPTED)
def migration_job_sync(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Synchronize this migration's plan again (a ``sync`` job queued for its preview)."""
    job = engine.get_job(db, user, job_id)
    if job.plan_id is None:
        raise Conflict("This migration has no plan to synchronize.", details={"reason": "no_plan"})
    return _job(db, sync.request(db, plans.get_for(db, user, job.plan_id), user))


@router.get("/jobs/{job_id}/report")
def migration_job_report(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """The durable report (§54.42; MP), with the journal's counts per table and operation."""
    job = engine.get_job(db, user, job_id)
    return obj({"job": views.job_view(db, job).to_json(), "report": job.report or reports.build(db, job),
                "journal": journal.summary(db, job.id)})  # fmt: skip


@router.get("/jobs/{job_id}/report.csv")
def migration_job_report_csv(job_id: uuid.UUID, db: DB, user: Migrator) -> StreamingResponse:
    job = engine.get_job(db, user, job_id)
    rows = reports.to_csv(db, job)
    return StreamingResponse(rows, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="migration-{job.id}.csv"'})  # fmt: skip


@router.get("/jobs/{job_id}/diagnostics")
def migration_job_diagnostics(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """A diagnostic bundle for support (no credentials, paths or personal data; MP)."""
    return obj(reports.diagnostics(db, engine.get_job(db, user, job_id)))


@router.get("/jobs/{job_id}/reviews")
def migration_job_reviews(job_id: uuid.UUID, db: DB, user: Migrator, state: str | None = None,
                          limit: Limit = 50, cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    job = engine.get_job(db, user, job_id)
    page = reviews.list_items(db, user, job_id=job.id, state=state, cursor=cursor, limit=limit)
    return obj(page)


@router.post("/jobs/{job_id}/rollback-preview")
def migration_job_rollback_preview(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """What a rollback would remove, restore and keep (rows changed since are kept and listed). Writes nothing."""
    return obj(rollback.rollback_preview(db, engine.get_job(db, user, job_id), user))


@router.post("/jobs/{job_id}/rollback", status_code=status.HTTP_202_ACCEPTED)
def migration_job_rollback(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """Roll the migration back (a ``rollback`` job; source files are never touched)."""
    return _job(db, rollback.request_rollback(db, engine.get_job(db, user, job_id), user))


@router.get("/jobs/{job_id}/followup")
def migration_job_followup(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """The automations held back during the import (``defer``), offered for approval (MC)."""
    return obj(automation.followup_preview(db, engine.get_job(db, user, job_id), user))


@router.post("/jobs/{job_id}/followup")
def migration_job_followup_approve(
    job_id: uuid.UUID, body: MigrationFollowupIn, db: DB, user: Migrator
) -> dict[str, Any]:
    return obj(automation.followup_approve(db, engine.get_job(db, user, job_id), user, body.selection))


# --- reviews ------------------------------------------------------------------------------------------------------


@router.get("/reviews")
def migration_reviews(db: DB, user: Migrator, state: str | None = None, kind: str | None = None,
                      job_id: uuid.UUID | None = None, source_id: uuid.UUID | None = None, everyone: bool = False,
                      limit: Limit = 50, cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    """The review queue: items waiting for your decision (``everyone`` for administrators)."""
    page = reviews.list_items(db, user, state=state, kind=kind, job_id=job_id, source_id=source_id,
                              everyone=_everyone(user, everyone), cursor=cursor, limit=limit)  # fmt: skip
    return obj(page)


@router.post("/reviews/resolve")
def migration_reviews_bulk(body: MigrationReviewBulkIn, db: DB, user: Migrator) -> dict[str, Any]:
    """One action for many items: ``{resolved, skipped: [{id, reason}]}`` (decisions stick across runs)."""
    return obj(reviews.bulk_resolve(db, user, body.ids, body.action, body.data))


@router.post("/reviews/{item_id}/resolve")
def migration_review_resolve(
    item_id: uuid.UUID, body: MigrationReviewResolveIn, db: DB, user: Migrator
) -> dict[str, Any]:
    return obj(reviews.resolve(db, user, item_id, body.action, body.data))
