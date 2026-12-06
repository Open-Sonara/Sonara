"""Sonara Migration actions for Sonara Flow (builder MC; decisions §16, spec §54.46): generate a preview, start an
**already approved** migration, pause, resume, retry failures, request review, generate a report, request a sync,
reconcile collection requirements, request quality analysis (bounded), suggest monitoring (suggestions, not
monitors), request replication (Storage's own limits and allowances still apply) and notify.

Each action calls the migration service its API route calls, as the person the workflow acts for (its owner, or in a
system workflow the person chosen in "For whom"), with the same checks: a person controls their own migrations and
``migration.manage`` every migration. Rules on top of the routes':

* **Flow can never approve a migration** (MX57): there is no approve action, and "Start an approved migration" fails
  with ``not_approved`` for a migration no person approved. Generating a preview writes nothing to the library. The
  one standing approval is a sync a workflow requests for its owner's own plan: like a scheduled sync, the owner set
  it up, so it is approved as them when its preview replaces or removes nothing (``sync.auto_approve``); anything
  else waits for a person.
* Nothing bypasses backups, limits or permissions: quality analysis goes through Quality's queue in bounded batches,
  replication through Storage's jobs (system workflows only, ``storage.manage``), suggestions land in the Discovery
  Inbox for the person to confirm.
* **Recursion**: jobs a step creates keep the step's origin (``params.origin``) and run inside it, so the
  ``migration.*`` events they cause later stay inside Flow's chain and depth limits.
* **Test runs simulate** every action; nothing is created, started, paused or requested.

A step whose source type this server can't use (a module source type whose module is off or no longer offers it)
fails with ``not_supported`` and says which.
The triggers (``migration.*``) are in ``triggers.py``; the ``migration`` entity and its condition fields in
``flow/entities.py`` and ``flow/fields.py`` (``services/migrate/flow.py``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from sonara.models import Collection, MigrationJob, MigrationJournalEntry, User
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes._common import AS_USER, check_person, person, quote, service_errors

if TYPE_CHECKING:
    from sonara.services.flow.nodes.base import DryRun, Scope
    from sonara.services.flow.runtime import RunContext

GROUP = "Migration"
MAX_COLLECTIONS = 200
MAX_ANALYSIS_BATCH = 1000

JOB = Field("migration_job_id", "Migration", "migration_job", required=True, default="{{trigger.migration_job_id}}",
            help="The trigger's migration (migration.* events), or one picked here. Removed when the workflow is "
                 "exported (it's this server's).")  # fmt: skip
PLAN_JOB = Field("migration_job_id", "Migration", "migration_job", default="{{trigger.migration_job_id}}",
                 help="Its plan is used. Leave empty to use a source instead.")  # fmt: skip
SOURCE = Field("migration_source_id", "Or a source", "migration_source",
               help="Its most recently changed plan (yours, or anyone's for migration managers). Removed when the "
                    "workflow is exported.")  # fmt: skip
JOB_OUT = (Produced("migration_job_id", "text", "Migration job id"), Produced("state", "text", "Migration state"),
           Produced("kind", "text", "Migration kind"))  # fmt: skip
RUNS = ("migration.started", "migration.stage_completed", "migration.records_imported", "migration.match_required",
        "migration.paused", "migration.quota_reached", "migration.completed", "migration.partially_completed",
        "migration.failed")  # fmt: skip


# --- helpers ------------------------------------------------------------------------------------------------------


def _job_out(job: MigrationJob, **extra: Any) -> NodeResult:
    return NodeResult(output={"migration_job_id": str(job.id), "state": job.state, "kind": job.kind, **extra})


def _job(ctx: RunContext, config: dict[str, Any], user: User) -> MigrationJob:
    from sonara.services.migrate import flow as migrate_flow

    job_id = as_uuid(config.get("migration_job_id"))
    if job_id is None:
        raise StepError("config_invalid", "Choose a migration (or use the trigger's).", retry=False)
    job = migrate_flow.job_for(ctx.db, user, job_id)
    if job is None:
        raise StepError(
            "not_found", "That migration doesn't exist, or this person can't see it.", retry=False
        )
    return job


def _job_name(ctx: RunContext, config: dict[str, Any]) -> str:
    from sonara.models import MigrationSource

    job_id = as_uuid(config.get("migration_job_id"))
    job = ctx.db.get(MigrationJob, job_id) if job_id else None
    source = ctx.db.get(MigrationSource, job.source_id) if job is not None and job.source_id else None
    return f"the migration from {quote(source.name)}" if source is not None else "the migration"


def _plan(ctx: RunContext, config: dict[str, Any], user: User) -> Any:
    """The plan of the chosen migration, or the chosen source's latest plan."""
    from sonara.models import MigrationPlan
    from sonara.services.migrate import flow as migrate_flow

    if as_uuid(config.get("migration_job_id")) is not None:
        job = _job(ctx, config, user)
        plan = ctx.db.get(MigrationPlan, job.plan_id) if job.plan_id else None
        if plan is None:
            raise StepError("not_found", "That migration's plan was deleted.", retry=False)
        return plan
    source_id = as_uuid(config.get("migration_source_id"))
    if source_id is None:
        raise StepError("config_invalid", "Choose a migration or a source.", retry=False)
    plan = migrate_flow.latest_plan(ctx.db, user, source_id)
    if plan is None:
        raise StepError("not_found", "That source has no plan this person can use.", retry=False)
    return plan


def _journaled(ctx: RunContext, job: MigrationJob, table: str, limit: int) -> list[Any]:
    rows = ctx.db.scalars(select(MigrationJournalEntry.target_id).where(
        MigrationJournalEntry.job_id == job.id, MigrationJournalEntry.target_table == table,
        MigrationJournalEntry.op.in_(("created", "linked")), MigrationJournalEntry.revert_state.is_(None))
        .order_by(MigrationJournalEntry.created_at).limit(limit))  # fmt: skip
    return [i for i in (as_uuid(v) for v in rows) if i is not None]


class _Action(NodeType):
    category = "action"
    group = GROUP
    permission = "migration.use"
    idempotent = True  # everything is written in the step's transaction; jobs are deduplicated per source
    dry_run: DryRun = "simulated"
    icon = "arrow-right-left"

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return check_person(config, scope)

    def acting(self, ctx: RunContext, config: dict[str, Any]) -> User:
        return person(ctx, config, permission=self.permission)


class _PlanAction(_Action):
    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = super().check(config, scope)
        if config.get("migration_job_id") in (None, "") and config.get("migration_source_id") in (None, ""):
            problems.append(("migration_job_id", "Choose a migration or a source."))
        return problems


# --- the job ------------------------------------------------------------------------------------------------------


@node
class GeneratePreview(_PlanAction):
    type = "action.migration.preview"
    label = "Generate a migration preview"
    description = "Makes the dry run of a migration again (a migration waiting for approval), or creates a new one " \
                  "from the plan of the chosen migration or source. Nothing is imported: a person reviews and " \
                  "approves the preview in the Migration center (a workflow can't)."  # fmt: skip
    icon = "scan-eye"
    fields = (PLAN_JOB, SOURCE, AS_USER)
    produces = JOB_OUT
    emits = ("migration.created", "migration.preview_completed")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Preview {_job_name(ctx, config)} again" if config.get("migration_job_id") \
            else "Preview a new migration from the source's plan"  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.migrate import engine

        user = self.acting(ctx, config)
        if as_uuid(config.get("migration_job_id")) is not None:
            job = _job(ctx, config, user)
            if job.state == "ready" or (
                job.state == "queued" and job.step in ("validate", "discover", "preview")
            ):
                with service_errors():
                    return _job_out(engine.request_preview(ctx.db, job, user))
        plan = _plan(ctx, config, user)
        with service_errors():
            return _job_out(engine.create_job(ctx.db, plan, user, kind="import"))


@node
class StartApproved(_Action):
    type = "action.migration.start"
    label = "Start an approved migration"
    description = "Starts a migration a person already approved that waits paused (approved with “start later”). " \
                  "A workflow can never approve a migration: one no person approved fails with not_approved."  # fmt: skip
    icon = "play"
    fields = (JOB, AS_USER)
    produces = JOB_OUT
    emits = RUNS

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Start {_job_name(ctx, config)} (only if a person approved it)"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.migrate import engine

        user = self.acting(ctx, config)
        job = _job(ctx, config, user)
        if job.approved_at is None:
            raise StepError("not_approved", "This migration hasn't been approved by a person; a workflow can't "
                            "approve it.", retry=False)  # fmt: skip
        with service_errors():
            return _job_out(engine.start(ctx.db, job, user))


@node
class PauseMigration(_Action):
    type = "action.migration.pause"
    label = "Pause a migration"
    description = "Pauses a queued, waiting or running migration (a running one stops after its current batch). It " \
                  "continues from its last checkpoint when resumed."  # fmt: skip
    icon = "pause"
    fields = (JOB, AS_USER)
    produces = JOB_OUT
    emits = ("migration.paused",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Pause {_job_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.migrate import engine

        user = self.acting(ctx, config)
        job = _job(ctx, config, user)
        with service_errors():
            return _job_out(engine.pause(ctx.db, job, user))


@node
class ResumeMigration(_Action):
    type = "action.migration.resume"
    label = "Resume a migration"
    description = "Queues a paused migration again; it continues from its last checkpoint. A migration waiting for " \
                  "approval still needs a person to approve it."  # fmt: skip
    icon = "play"
    fields = (JOB, AS_USER)
    produces = JOB_OUT
    emits = ("migration.resumed", *RUNS)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Resume {_job_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.migrate import engine

        user = self.acting(ctx, config)
        job = _job(ctx, config, user)
        with service_errors():
            return _job_out(engine.resume(ctx.db, job, user))


@node
class RetryFailures(_Action):
    type = "action.migration.retry"
    label = "Retry a migration's failures"
    description = "Runs the parts of a finished migration that failed again. What was already imported is " \
                  "recognized and not imported twice."  # fmt: skip
    icon = "rotate-cw"
    fields = (JOB, AS_USER)
    produces = JOB_OUT
    emits = RUNS

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Retry what failed in {_job_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.migrate import engine

        user = self.acting(ctx, config)
        job = _job(ctx, config, user)
        with service_errors():
            return _job_out(engine.retry(ctx.db, job, user))


@node
class RequestReview(_Action):
    type = "action.migration.request_review"
    label = "Request a migration review"
    description = "Notifies the migration's owner that items wait for their decision in the review queue (one " \
                  "notification per migration until read). Nothing is decided for them."  # fmt: skip
    icon = "list-checks"
    fields = (JOB, AS_USER)
    produces = (*JOB_OUT, Produced("review_items", "number", "Items waiting for review"),
                Produced("notified", "boolean", "Notified"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Ask for a review of {_job_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.migrate import events, reviews

        user = self.acting(ctx, config)
        job = _job(ctx, config, user)
        count = reviews.count_open(ctx.db, job_id=job.id)
        if count:
            events.notify(ctx.db, job, "review_needed", extra={"review_items": count})
        return _job_out(job, review_items=count, notified=bool(count))


@node
class GenerateReport(_Action):
    type = "action.migration.report"
    label = "Generate a migration report"
    description = "Builds the report of a finished migration (what was imported, matched, skipped, failed and left " \
                  "for review) for the next steps, such as a notification or a webhook. Paths and credentials are " \
                  "never part of it."  # fmt: skip
    icon = "file-text"
    fields = (JOB, AS_USER)
    produces = (*JOB_OUT, Produced("report", "object", "Report"), Produced("url", "text", "Report page"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Generate the report of {_job_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.models.migrate import JOB_FINISHED
        from sonara.services.migrate import reports

        user = self.acting(ctx, config)
        job = _job(ctx, config, user)
        if job.state not in JOB_FINISHED:
            raise StepError("not_finished", "The migration hasn't finished yet.", retry=False)
        with service_errors():
            report = reports.build(ctx.db, job)
        return _job_out(job, report=report, url=f"/migration/jobs/{job.id}")


# --- follow-ups ---------------------------------------------------------------------------------------------------


@node
class RequestSync(_PlanAction):
    type = "action.migration.sync"
    label = "Request a migration sync"
    description = "Starts an incremental sync of a plan now: only what changed at the source since the last run is " \
                  "imported, and removals there never delete anything in Sonara. Scheduled workflows use it for " \
                  "parallel migrations until cutover. For your own plan it runs like a scheduled sync: it starts " \
                  "by itself when its preview replaces or removes nothing, otherwise it waits for your approval. " \
                  "In a system workflow, or for someone else's plan, it always waits for a person. When a " \
                  "migration of the source is already waiting or running, the step starts nothing and says so " \
                  "(already_running)."  # fmt: skip
    icon = "refresh-cw"
    fields = (PLAN_JOB, SOURCE, AS_USER)
    produces = (
        *JOB_OUT,
        Produced("already_running", "boolean", "A migration of the source was already in progress"),
    )
    emits = ("migration.created", "migration.sync_completed", *RUNS)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return (
            f"Sync {_job_name(ctx, config)}" if config.get("migration_job_id") else "Sync the source's plan"
        )

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.core.errors import Conflict
        from sonara.services.migrate import sync

        user = self.acting(ctx, config)
        plan = _plan(ctx, config, user)
        busy = sync.active_job(ctx.db, plan.source_id) if plan.source_id else None
        if busy is not None:
            return _job_out(busy, already_running=True)
        # a standing instruction only when the workflow's owner set it up for their own plan (never a system workflow)
        mine = not ctx.is_system and ctx.owner is not None and ctx.owner.id == plan.owner_id == user.id
        with service_errors():
            try:
                job = sync.request(ctx.db, plan, user, workflow_id=ctx.workflow.id if mine else None)
            except Conflict as exc:
                busy = sync.active_job(ctx.db, plan.source_id) if plan.source_id else None
                if (exc.details or {}).get("reason") != "job_active" or busy is None:
                    raise
                return _job_out(busy, already_running=True)
        return _job_out(job, already_running=False)


@node
class ReconcileCollections(_Action):
    type = "action.migration.reconcile_collections"
    label = "Reconcile a migration's collections"
    description = "Scans the collections a migration created: their requirements are rebuilt from the catalog and " \
                  "checked against this library, so completeness is counted here, never copied from the source. " \
                  "Monitoring and acquisition stay as they are (paused after an import)."  # fmt: skip
    icon = "scan-search"
    permission = "collections.use"
    fields = (JOB, AS_USER)
    produces = (
        *JOB_OUT,
        Produced("scans", "number", "Scans queued"),
        Produced("skipped", "number", "Skipped"),
    )
    emits = ("collection.requirement_discovered", "collection.completed", "collection.incomplete",
             "collection.review_required", "collection.requirement_satisfied")  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Scan the collections {_job_name(ctx, config)} created"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import requirements

        user = self.acting(ctx, config)
        if not user.has_permission("migration.use"):
            raise StepError("permission_missing", "This person needs migration.use.", retry=False)
        job = _job(ctx, config, user)
        scans = skipped = 0
        for collection_id in _journaled(ctx, job, "collections", MAX_COLLECTIONS):
            collection = ctx.db.get(Collection, collection_id)
            if collection is None or collection.state == "archived" or not (
                    collection.owner_id == user.id or user.has_permission("collections.manage")):  # fmt: skip
                skipped += 1
                continue
            with service_errors():
                requirements.scan(ctx.db, user, collection)
            scans += 1
        return _job_out(job, scans=scans, skipped=skipped)


@node
class RequestQualityAnalysis(_Action):
    type = "action.migration.quality_analysis"
    label = "Request quality analysis of migrated media"
    description = "Queues Sonara Quality's analysis of the audio files a migration brought in (adopted folders and " \
                  "imported files without a current analysis), in bounded batches through Quality's own queue; " \
                  "asking again continues where it stopped. Format names never count as verified quality: only " \
                  "the analysis decides. Nothing is replaced because of it."  # fmt: skip
    icon = "activity"
    fields = (JOB, Field("batch", "Files per analysis job", "number", default=500, min=1, max=MAX_ANALYSIS_BATCH,
                         expressions=False), AS_USER)  # fmt: skip
    produces = (*JOB_OUT, Produced("requested", "number", "Files queued"))
    emits = ("quality.analysis_completed", "quality.analysis_failed", "quality.suspected_transcode",
             "quality.profile_violation", "quality.target_achieved")  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Analyze the audio quality of what {_job_name(ctx, config)} imported"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.migrate import quality

        user = self.acting(ctx, config)
        job = _job(ctx, config, user)
        batch = int(float(config.get("batch") or 500))
        with service_errors():
            requested = quality.request_analysis(
                ctx.db, job, user, batch=max(1, min(batch, MAX_ANALYSIS_BATCH))
            )
        return _job_out(job, requested=requested)


@node
class SuggestMonitoring(_Action):
    type = "action.migration.suggest_monitoring"
    label = "Suggest monitoring from a migration"
    description = "Suggests monitoring for artists the migration's data points to (followed or liked at the " \
                  "source, most played there): proposals in the person's Discovery Inbox, which they confirm one by " \
                  "one. Nothing is monitored or acquired by this step."  # fmt: skip
    icon = "sparkles"
    fields = (
        JOB,
        Field("limit", "At most", "number", default=25, min=1, max=100, expressions=False),
        AS_USER,
    )
    produces = (*JOB_OUT, Produced("suggested", "number", "Artists suggested"),
                Produced("skipped", "number", "Skipped"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Suggest artists to monitor from {_job_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.migrate import monitoring

        user = self.acting(ctx, config)
        job = _job(ctx, config, user)
        with service_errors():
            outcome = monitoring.suggest(ctx.db, job, user, limit=int(float(config.get("limit") or 25)))
        return _job_out(job, **outcome)


@node
class RequestReplication(_Action):
    type = "action.migration.replicate"
    label = "Request replication of migrated media"
    description = "Starts a Storage replication job for the library folders a migration adopted, to the chosen " \
                  "location: verified copies, Storage's limits, allowances and approvals apply as for any " \
                  "replication. System workflows only (storage.manage)."  # fmt: skip
    icon = "layers"
    permission = "storage.manage"
    scopes: tuple[Scope, ...] = ("system",)
    fields = (
        JOB,
        Field("location_id", "Storage location", "storage_location", required=True,
              help="Removed when the workflow is exported (it's this server's)."),
        Field("role", "Copy kind", "select", default="replica", expressions=False,
              options=(Option("replica", "Read replica"), Option("backup", "Backup only"),
                       Option("secondary", "Secondary copy"))),
        AS_USER,
    )  # fmt: skip
    produces = (
        *JOB_OUT,
        Produced("job_id", "text", "Storage job id"),
        Produced("job_name", "text", "Job name"),
    )
    emits = ("storage.replication_completed",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        from sonara.services.flow.nodes.actions_storage import _location_name

        return f"Replicate what {_job_name(ctx, config)} adopted to {_location_name(ctx, config.get('location_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.flow.nodes.actions_storage import _location, _origin
        from sonara.services.storage import automation

        user = person(ctx, config, permission="migration.use")
        job = _job(ctx, config, user)
        roots = _journaled(ctx, job, "library_roots", 1000)
        if not roots:
            raise StepError("nothing_to_replicate", "This migration didn't adopt any library folders (copied files "
                            "already follow the library's storage rules).", retry=False)  # fmt: skip
        destination = _location(ctx, config.get("location_id"))
        role = str(config.get("role") or "replica")
        with service_errors():
            created = automation.create_replication(
                ctx.db, selection={"kind": "library_roots", "ids": [str(r) for r in roots]}, destination=destination,
                role=role if role in ("replica", "backup", "secondary") else "replica",
                name=f"{ctx.workflow.name}: {ctx.label}"[:200], actor=None, origin=_origin())  # fmt: skip
        return _job_out(job, job_id=created["id"], job_name=created["name"])


@node
class NotifyMigration(_Action):
    type = "action.migration.notify"
    label = "Notify about a migration"
    description = "Sends a notification about a migration (category Migration, opening the migration) to its " \
                  "owner, or also to the migration managers."  # fmt: skip
    icon = "bell"
    fields = (
        JOB,
        Field("title", "Title", "template", required=True, default="Migration update"),
        Field("message", "Message", "template", default="{{trigger.migration.state}}"),
        Field("to", "To", "select", default="owner", expressions=False,
              options=(Option("owner", "The migration's owner"),
                       Option("managers", "The owner and the migration managers"))),
        AS_USER,
    )  # fmt: skip
    produces = (*JOB_OUT, Produced("notified", "number", "People notified"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Notify about {_job_name(ctx, config)}: {quote(config.get('title'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.migrate import events
        from sonara.services.notifications import notify

        user = self.acting(ctx, config)
        job = _job(ctx, config, user)
        title = str(config.get("title") or "Migration update").strip()[:200] or "Migration update"
        body = str(config.get("message") or "").strip()[:1000]
        people = [job.owner_id] if job.owner_id else []
        if config.get("to") == "managers":
            people = list(dict.fromkeys([*people, *events.managers(ctx.db)]))
        sent = 0
        for user_id in people:
            if notify(ctx.db, user_id, "migration", title, body, data={"job_id": str(job.id), "event": "flow"},
                      group_key=f"migration:{job.id}:flow:{ctx.workflow.id}") is not None:  # fmt: skip
                sent += 1
        return _job_out(job, notified=sent)


__all__ = ["GROUP"]
