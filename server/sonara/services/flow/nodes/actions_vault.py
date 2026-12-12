"""Sonara Vault conditions and actions (Phase 40, spec §55.34): check that backups exist, are recent, verified,
protected and restorable; make, verify, test, pin and report on backups; pause and resume backup jobs; ask for a
restoration preview and run an approved restoration; review what retention would expire; tell the administrators.

Every node calls the Vault service its API route calls (``services/vault``), with the same checks. Rules on top:

* **Permissions** (checked when the step runs, against the workflow's owner): ``vault.manage`` for everything except
  the two restoration requests, which need ``vault.restore``. System workflows act as the system, except the
  restoration requests, which act for the person chosen in "For whom" (who must hold ``vault.restore``).
* **Conditions** (category ``condition``) continue on "true" or "false", change nothing and run in test runs too.
* **Restoration** happens in two steps: "Request restoration preview" makes a preview (nothing is restored), and
  "Request authorized restoration" starts a previewed restoration only when an **Approval** step earlier in the
  workflow was approved by someone who holds ``vault.restore``, and "Confirm the restoration" is on (turned off when
  a workflow is imported). Anything else is refused (``approval_required``, ``confirmation_required``).
* **Nothing here deletes or weakens protection**: "Review expired backups" reports what retention would remove and
  never removes it; pinning only keeps points longer. Flow can't override a required protection (``guard`` refuses
  an override from a workflow), and actions that change the library go through the guarded services, so a workflow
  is blocked exactly like a request (``protection_blocked``).
* **Test runs simulate** every action; nothing is queued, pinned, restored or sent.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import select

from sonara.models import (
    FlowApproval,
    FlowStep,
    User,
    VaultDestination,
    VaultJob,
    VaultPolicy,
    VaultProtectedAsset,
    VaultRecoveryPoint,
    VaultRestore,
)
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import (
    Field,
    NodeResult,
    NodeType,
    Option,
    Port,
    Produced,
    StepError,
    Wait,
    node,
)
from sonara.services.flow.nodes._common import AS_USER, TRACK, check_person, person, quote, service_errors
from sonara.services.flow.nodes._common import track as track_of
from sonara.services.vault import registry

if TYPE_CHECKING:
    from sonara.services.flow.nodes.base import Category, DryRun
    from sonara.services.flow.runtime import RunContext

GROUP = "Vault"
MAX_WAIT_S = 86_400
CHECK_EVERY_S = 60
JOB_DONE = frozenset({"completed"})
JOB_FAILED = frozenset({"failed", "cancelled"})
CONTROLLED_JOBS = ("backup", "verify", "restore_test")  # what "Pause/Resume backup job" may control
RESTORABLE = frozenset({"preview", "ready"})

POLICY = Field("policy_id", "Backup policy", "vault_policy", required=True, default="{{trigger.policy_id}}",
               help="The trigger's policy (backup, objective and retention events), or one you choose.")  # fmt: skip
ANY_POLICY = Field("policy_id", "Backup policy", "vault_policy",
                   help="Leave empty for any policy (and points made outside policies).")  # fmt: skip
POINT = Field("point_id", "Recovery point", "vault_recovery_point", required=True, default="{{trigger.point_id}}",
              help="The trigger's recovery point (backup, verification and point events), or one you choose.")  # fmt: skip
DESTINATION = Field("destination_id", "Destination", "vault_destination", required=True,
                    default="{{trigger.destination_id}}")  # fmt: skip
WAIT = Field("wait", "Wait until it finishes", "boolean", default=False, expressions=False,
             help="Off: continue at once with the job's id. On: this step waits for the job (without holding a "
                  "worker) and continues with its result.")  # fmt: skip
WAIT_FOR = Field("wait_timeout", "Give up waiting after", "duration", default=3600, min=60, max=MAX_WAIT_S,
                 expressions=False, show_if={"field": "wait", "equals": True})  # fmt: skip
JOB_PRODUCES = (Produced("job_id", "text", "Vault job id"), Produced("status", "text", "Job status"),
                Produced("point_id", "text", "Recovery point (once the job has one)"),
                Produced("result", "object", "Result (when waited for)"))  # fmt: skip
CONDITION_PORTS = (Port("true", "True"), Port("false", "False"))


# --- helpers ------------------------------------------------------------------------------------------------------


def _point_of(job: VaultJob) -> str | None:
    return str(job.point_id) if job.point_id is not None else None


def _actor_id(ctx: RunContext) -> uuid.UUID | None:
    return ctx.owner.id if ctx.owner is not None else None


def _policy(ctx: RunContext, value: Any, *, required: bool = True) -> VaultPolicy | None:
    policy_id = as_uuid(value)
    if policy_id is None:
        if required:
            raise StepError("config_invalid", "Choose a backup policy.", retry=False)
        if value not in (None, ""):
            raise StepError("config_invalid", f"“{str(value)[:60]}” isn't a policy's id.", retry=False)
        return None
    found = ctx.db.get(VaultPolicy, policy_id)
    if found is None:
        raise StepError("not_found", "That backup policy doesn't exist any more.", retry=False)
    return found


def _point(ctx: RunContext, value: Any) -> VaultRecoveryPoint:
    point_id = as_uuid(value)
    if point_id is None:
        raise StepError("config_invalid", "Choose a recovery point.", retry=False)
    found = ctx.db.get(VaultRecoveryPoint, point_id)
    if found is None or found.status == "deleted":
        raise StepError("not_found", "That recovery point doesn't exist any more.", retry=False)
    return found


def _destination(ctx: RunContext, value: Any) -> VaultDestination:
    destination_id = as_uuid(value)
    if destination_id is None:
        raise StepError("config_invalid", "Choose a destination.", retry=False)
    found = ctx.db.get(VaultDestination, destination_id)
    if found is None:
        raise StepError("not_found", "That destination doesn't exist any more.", retry=False)
    return found


def _job(ctx: RunContext, value: Any) -> VaultJob:
    job_id = as_uuid(value)
    if job_id is None:
        raise StepError("config_invalid", "Give a Vault job's id.", retry=False)
    found = ctx.db.get(VaultJob, job_id)
    if found is None:
        raise StepError("not_found", "That Vault job doesn't exist any more.", retry=False)
    return found


def _seconds(value: Any, default: int) -> int:
    from sonara.services.flow import conditions

    parsed = conditions.parse_duration(value)
    return int(parsed) if parsed else default


def _name(ctx: RunContext, model: Any, value: Any, fallback: str) -> str:
    found_id = as_uuid(value)
    found = ctx.db.get(model, found_id) if found_id is not None else None
    return quote(found.name) if found is not None else fallback


class _Condition(NodeType):
    """A Vault check: continues on "true" or "false" and changes nothing."""

    category: Category = "condition"
    group = GROUP
    permission = "vault.manage"
    idempotent = True
    dry_run: DryRun = "safe"
    icon = "shield-question"
    outputs = CONDITION_PORTS
    produces: tuple[Produced, ...] = (Produced("result", "boolean", "Result"),)

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        raise NotImplementedError

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        with service_errors():
            result, details = self.evaluate(ctx, config)
        return NodeResult(port="true" if result else "false", output={"result": result, **details})


class _Action(NodeType):
    category: Category = "action"
    group = GROUP
    permission = "vault.manage"
    idempotent = False
    dry_run: DryRun = "simulated"
    icon = "archive"


class _JobAction(_Action):
    """Starts a Vault job: returns its id at once, or waits for it with "Wait until it finishes"."""

    lease_s = 900

    def finish(self, ctx: RunContext, config: dict[str, Any], job: VaultJob, **extra: Any) -> NodeResult:
        ref = {"job_id": str(job.id), "status": job.status, "point_id": _point_of(job)}
        if not config.get("wait"):
            return NodeResult(output={**ref, "result": None, **extra})
        timeout = int(float(config.get("wait_timeout") or 3600))
        deadline = ctx.now + timedelta(seconds=max(60, min(timeout, MAX_WAIT_S)))
        return self._check(ctx, {"job": ref, "extra": extra, "deadline": deadline.isoformat()})

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return self._check(ctx, data)

    def _check(self, ctx: RunContext, data: dict[str, Any]) -> NodeResult:
        ref = dict(data.get("job") or {})
        job = ctx.db.get(VaultJob, as_uuid(ref.get("job_id")))
        if job is None:
            raise StepError("not_found", "The Vault job is gone.", retry=False)
        if job.status in JOB_DONE:
            return NodeResult(output={**ref, "status": job.status, "point_id": _point_of(job) or ref.get("point_id"),
                                      "result": dict(job.result or {}), **(data.get("extra") or {})})  # fmt: skip
        if job.status in JOB_FAILED:
            raise StepError("job_failed", f"The Vault job ended {job.status}" + (f": {job.error}" if job.error else "."),
                            retry=False)  # fmt: skip
        deadline = expr.parse_date(data.get("deadline")) or ctx.now
        if ctx.now >= deadline:
            raise StepError(
                "timeout", f"The Vault job was still {job.status} when the wait ended.", retry=False
            )
        return NodeResult(wait=Wait(min(ctx.now + timedelta(seconds=CHECK_EVERY_S), deadline), data))


# --- conditions (vault.manage) ------------------------------------------------------------------------------------


def _newest(ctx: RunContext, policy: VaultPolicy | None, *, verified: bool = False,
            category: str | None = None) -> VaultRecoveryPoint | None:  # fmt: skip
    query = select(VaultRecoveryPoint).where(VaultRecoveryPoint.status == "complete")
    if policy is not None:
        query = query.where(VaultRecoveryPoint.policy_id == policy.id)
    if verified:
        query = query.where(VaultRecoveryPoint.verified_at.is_not(None))
    if category:
        query = query.where(VaultRecoveryPoint.categories.contains([category]))
    return ctx.db.scalar(query.order_by(VaultRecoveryPoint.created_at.desc()).limit(1))


CATEGORY_OPTIONS = (Option("", "Any"), *(Option(c.key, c.label) for c in registry.CATEGORIES.values()))


@node
class VerifiedBackupExists(_Condition):
    type = "condition.vault.verified_backup"
    label = "Verified backup exists"
    description = "True when a complete recovery point that passed a verification exists (of the policy, holding " \
                  "the category, and newer than the age you give)."  # fmt: skip
    icon = "shield-check"
    fields = (ANY_POLICY, Field("category", "Holding", "select", default="", options=CATEGORY_OPTIONS,
                                expressions=False),
              Field("max_age", "No older than", "duration", default=None, min=60, max=3650 * 86400,
                    help="Leave empty for any age."))  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("point_id", "text", "Newest verified point"),
                Produced("verified_at", "date", "Verified at"))  # fmt: skip

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        point = _newest(ctx, _policy(ctx, config.get("policy_id"), required=False), verified=True,
                        category=str(config.get("category") or "") or None)  # fmt: skip
        oldest = ctx.now - timedelta(seconds=_seconds(config.get("max_age"), 86400))
        if point is not None and config.get("max_age") and point.created_at < oldest:
            point = None
        return point is not None, {"point_id": str(point.id) if point else None,
                                   "verified_at": point.verified_at.isoformat() if point and point.verified_at
                                   else None}  # fmt: skip


@node
class BackupAgeExceeds(_Condition):
    type = "condition.vault.backup_age"
    label = "Backup age exceeds threshold"
    description = "True when the newest complete recovery point (of the policy) is older than the threshold, or " \
                  "there is none."  # fmt: skip
    icon = "clock-alert"
    fields = (ANY_POLICY, Field("threshold", "Older than", "duration", required=True, default=86400, min=60,
                                max=3650 * 86400))  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("newest_point_at", "date", "Newest point at"),
                Produced("age_minutes", "number", "Age in minutes"))  # fmt: skip

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        point = _newest(ctx, _policy(ctx, config.get("policy_id"), required=False))
        if point is None:
            return True, {"newest_point_at": None, "age_minutes": None}
        age = (ctx.now - point.created_at).total_seconds()
        return age > _seconds(config.get("threshold"), 86400), {
            "newest_point_at": point.created_at.isoformat(), "age_minutes": int(age // 60)}  # fmt: skip


@node
class DestinationAvailable(_Condition):
    type = "condition.vault.destination_available"
    label = "Backup destination is available"
    description = (
        "True when the destination is turned on and its last health check didn't find it unavailable."
    )
    icon = "hard-drive"
    fields = (DESTINATION,)
    produces = (Produced("result", "boolean", "Result"), Produced("health", "text", "Health"),
                Produced("last_check_at", "date", "Last checked"))  # fmt: skip

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        destination = _destination(ctx, config.get("destination_id"))
        available = destination.enabled and destination.health != "unavailable"
        return available, {"health": destination.health if destination.enabled else "off",
                           "last_check_at": destination.last_check_at.isoformat()
                           if destination.last_check_at else None}  # fmt: skip


@node
class QuotaPermits(_Condition):
    type = "condition.vault.quota_permits"
    label = "Backup quota permits operation"
    description = "True when moving the given amount to (or from) the destination now stays within its storage, " \
                  "transfer and cost limits."  # fmt: skip
    icon = "gauge"
    fields = (DESTINATION, ANY_POLICY,
              Field("size", "Bytes", "number", required=True, default=0, min=0),
              Field("direction", "Direction", "select", default="upload", expressions=False,
                    options=(Option("upload", "Upload (backing up)"), Option("download", "Download (restoring)"))))  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("reason", "text", "Why not"))

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.vault import budgets

        destination = _destination(ctx, config.get("destination_id"))
        policy = _policy(ctx, config.get("policy_id"), required=False)
        try:
            size = max(0, int(float(config.get("size") or 0)))
        except (TypeError, ValueError):
            raise StepError("config_invalid", "Give the size in bytes.", retry=False) from None
        direction: Literal["upload", "download"] = (
            "download" if config.get("direction") == "download" else "upload"
        )
        reason = budgets.check_object(ctx.db, policy_id=policy.id if policy else None,
                                      destination_id=destination.id, size=size, direction=direction)  # fmt: skip
        return reason is None, {"reason": reason}


@node
class PointProtected(_Condition):
    type = "condition.vault.point_protected"
    label = "Recovery point is protected"
    description = "True when the recovery point is pinned or protected from removal until a later date."
    icon = "pin"
    fields = (POINT,)
    produces = (Produced("result", "boolean", "Result"), Produced("pinned", "boolean", "Pinned"),
                Produced("protected_until", "date", "Protected until"))  # fmt: skip

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        point = _point(ctx, config.get("point_id"))
        held = point.protected_until is not None and point.protected_until > ctx.now
        return bool(point.pinned or held), {
            "pinned": bool(point.pinned),
            "protected_until": point.protected_until.isoformat() if point.protected_until else None}  # fmt: skip


@node
class ChainValid(_Condition):
    type = "condition.vault.chain_valid"
    label = "Recovery chain is valid"
    description = "True when the recovery point and every point it depends on are complete and undamaged."
    icon = "link"
    fields = (POINT,)

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.vault import verification

        point = _point(ctx, config.get("point_id"))
        return bool(verification.chain_valid(ctx.db, point.id)), {"point_id": str(point.id)}


@node
class RestoreTestOverdue(_Condition):
    type = "condition.vault.restore_test_overdue"
    label = "Restore test is overdue"
    description = (
        "True when the policy's last passing restore test is older than its interval, or there is none."
    )
    icon = "flask-conical"
    fields = (POLICY,)

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.vault import restore_tests

        policy = _policy(ctx, config.get("policy_id"))
        assert policy is not None
        return bool(restore_tests.overdue(ctx.db, policy.id)), {"policy_id": str(policy.id)}


@node
class IndependentBackup(_Condition):
    type = "condition.vault.independent_backup"
    label = "Media asset has independent backup"
    description = "True when the track's preferred file is stored on a destination that survives the loss of this " \
                  "server (another machine or a cloud provider), not only on the same disk."  # fmt: skip
    icon = "copy-check"
    fields = (TRACK,)
    produces = (Produced("result", "boolean", "Result"), Produced("destinations", "number", "Destinations"),
                Produced("independent", "number", "Independent destinations"))  # fmt: skip

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.vault import destinations

        found = track_of(ctx, config.get("track_id"))
        if found.primary_audio_file_id is None:
            return False, {"destinations": 0, "independent": 0}
        rows = list(ctx.db.scalars(select(VaultDestination).join(
            VaultProtectedAsset, VaultProtectedAsset.destination_id == VaultDestination.id).where(
            VaultProtectedAsset.asset_type == "audio",
            VaultProtectedAsset.asset_id == found.primary_audio_file_id).distinct()))  # fmt: skip
        independent = sum(1 for d in rows if destinations.effective_role(ctx.db, d) == "independent")
        return independent > 0, {"destinations": len(rows), "independent": independent}


@node
class ObjectiveSatisfied(_Condition):
    type = "condition.vault.objective_met"
    label = "Recovery objective is satisfied"
    description = "True when the policy meets its recovery point and recovery time objectives now."
    icon = "target"
    fields = (POLICY,)
    produces = (Produced("result", "boolean", "Result"), Produced("status", "text", "Status (met, at_risk, "
                "missed, unknown)"), Produced("reasons", "list", "Reasons"))  # fmt: skip

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.vault import objectives

        policy = _policy(ctx, config.get("policy_id"))
        assert policy is not None
        state = objectives.evaluate(ctx.db, policy.id)
        status = str(state.get("status") or "unknown")
        return status == "met", {
            "status": status,
            "reasons": [str(r) for r in state.get("reasons") or []][:20],
        }


OPERATION_OPTIONS = tuple(Option(kind, op.label) for kind, op in registry.OPERATIONS.items()
                          if kind != "flow.checkpoint")  # fmt: skip


@node
class OperationRequiresPoint(_Condition):
    type = "condition.vault.operation_requires_point"
    label = "Operation requires protected recovery point"
    description = "True when the kind of operation must be protected before it runs (required; with “Count best " \
                  "effort”, also when protection is tried but doesn't stop it)."  # fmt: skip
    icon = "shield-alert"
    fields = (Field("operation", "Operation", "select", required=True, options=OPERATION_OPTIONS,
                    default="{{trigger.kind}}"),
              Field("best_effort", "Count best effort", "boolean", default=False, expressions=False))  # fmt: skip
    produces = (Produced("result", "boolean", "Result"), Produced("requirement", "text", "Requirement"),
                Produced("source", "text", "Where it comes from"))  # fmt: skip

    def evaluate(self, ctx: RunContext, config: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        from sonara.services.vault import protection

        kind = str(config.get("operation") or "")
        if kind not in registry.OPERATIONS:
            raise StepError("config_invalid", "Choose an operation.", retry=False)
        value, source = protection.requirement(ctx.db, kind)
        result = value == "required" or (bool(config.get("best_effort")) and value == "best_effort")
        return result, {"requirement": value, "source": source}


# --- actions (vault.manage) ---------------------------------------------------------------------------------------

KIND_OPTIONS = (Option("", "The policy's backup type"), Option("full", "Full"), Option("incremental", "Incremental"),
                Option("differential", "Differential"))  # fmt: skip


@node
class CreateBackup(_JobAction):
    type = "action.vault.create_backup"
    label = "Create backup"
    description = "Queues a backup of the policy to its destinations, as “Back up now” does."
    icon = "archive"
    fields = (POLICY, Field("kind", "Backup type", "select", default="", options=KIND_OPTIONS, expressions=False),
              Field("note", "Note", "template", placeholder="Before {{trigger.kind}}"), WAIT, WAIT_FOR)  # fmt: skip
    produces = (*JOB_PRODUCES, Produced("policy_id", "text", "Policy"))
    emits = ("vault.backup_started", "vault.backup_completed", "vault.backup_failed", "vault.recovery_point_created",
             "vault.backup_quota_reached", "vault.recovery_point_expiring", "vault.retention_threshold_reached")  # fmt: skip
    lease_s = 1800

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Back up {_name(ctx, VaultPolicy, config.get('policy_id'), 'the policy')}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.vault import engine

        policy = _policy(ctx, config.get("policy_id"))
        assert policy is not None
        if policy.needs_review:
            raise StepError("needs_review", "Review the policy before it backs anything up.", retry=False)
        kind = str(config.get("kind") or "") or policy.backup_type
        if kind not in registry.BACKUP_TYPES:
            raise StepError("config_invalid", "Choose a backup type.", retry=False)
        note = expr.to_text(config.get("note"))[:500] or None
        with service_errors():
            job = engine.create_point(ctx.db, policy_id=policy.id, kind=kind, categories=list(policy.categories),
                                      destination_ids=[], origin="flow", actor_id=_actor_id(ctx), note=note)  # fmt: skip
        return self.finish(ctx, config, job, policy_id=str(policy.id))


@node
class CreateOperationPoint(_JobAction):
    type = "action.vault.checkpoint"
    label = "Create operation recovery point"
    description = "Queues a recovery point of the database and configuration on the protected operations' " \
                  "destination, for a workflow to make before it changes things. Recorded as a protected operation " \
                  "(“A workflow's recovery point”) so it shows in the operations list."  # fmt: skip
    icon = "save"
    fields = (Field("note", "Note", "template", placeholder="Before the nightly clean-up"), WAIT, WAIT_FOR)
    produces = (*JOB_PRODUCES, Produced("operation_id", "text", "Operation"))
    emits = (
        "vault.backup_started",
        "vault.backup_completed",
        "vault.backup_failed",
        "vault.recovery_point_created",
    )
    lease_s = 1800

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Make a recovery point of the database and configuration"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.vault import engine, protection

        note = expr.to_text(config.get("note"))[:500] or None
        summary = f"Workflow {quote(ctx.workflow.name)}" + (f": {note}" if note else "")
        with service_errors():
            op = protection.guard(ctx.db, "flow.checkpoint", actor_id=_actor_id(ctx), origin="flow",
                                  entities=[("flow_workflow", str(ctx.workflow.id))], summary=summary)  # fmt: skip
            try:
                destination = protection.operation_destination(ctx.db)
            except protection.Unavailable as exc:
                protection.finish(ctx.db, op.id, status="failed", error=exc.message)
                raise StepError("destination_unavailable", exc.message, retry=False) from exc
            job = engine.create_point(ctx.db, policy_id=None, kind="operation",
                                      categories=list(protection.DATABASE_CATEGORIES),
                                      destination_ids=[destination.id], origin="flow", actor_id=_actor_id(ctx),
                                      operation_id=op.id, note=note)  # fmt: skip
            protection.finish(ctx.db, op.id, status="completed")
        return self.finish(ctx, config, job, operation_id=str(op.id))


LEVEL_OPTIONS = tuple(
    Option(level, level.replace("_", " ").capitalize()) for level in registry.VERIFICATION_LEVELS
)


@node
class VerifyBackup(_JobAction):
    type = "action.vault.verify"
    label = "Verify backup"
    description = "Queues a verification of the recovery point at the level you choose (an active verification " \
                  "of the same point and level is reused)."  # fmt: skip
    icon = "shield-check"
    fields = (POINT, Field("level", "Level", "select", default="checksum", options=LEVEL_OPTIONS, expressions=False),
              WAIT, WAIT_FOR)  # fmt: skip
    produces = JOB_PRODUCES
    emits = ("vault.verification_completed", "vault.verification_failed")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Verify the recovery point ({str(config.get('level') or 'checksum').replace('_', ' ')})"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.vault import verification

        point = _point(ctx, config.get("point_id"))
        level = str(config.get("level") or "checksum")
        if level not in registry.VERIFICATION_LEVELS:
            raise StepError("config_invalid", "Choose a verification level.", retry=False)
        with service_errors():
            job = verification.start(
                ctx.db, point_id=point.id, level=level, origin="flow", actor_id=_actor_id(ctx)
            )
        return self.finish(ctx, config, job, point_id=str(point.id))


SCOPE_OPTIONS = (Option("metadata", "Database only"), Option("sample_media", "Database and a sample of media"),
                 Option("full", "Everything"))  # fmt: skip


@node
class ScheduleRestoreTest(_JobAction):
    type = "action.vault.restore_test"
    label = "Schedule isolated restore test"
    description = "Queues a restore test: the recovery point is restored into a temporary database (and folder) " \
                  "that the live library never sees, checked, then removed."  # fmt: skip
    icon = "flask-conical"
    fields = (POINT, Field("test_scope", "What to restore", "select", default="metadata", options=SCOPE_OPTIONS,
                           expressions=False), WAIT, WAIT_FOR)  # fmt: skip
    produces = JOB_PRODUCES
    emits = ("vault.restore_test_completed", "vault.restore_test_failed")
    lease_s = 3600

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Test restoring the recovery point in isolation"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.vault import restore_tests

        point = _point(ctx, config.get("point_id"))
        scope = str(config.get("test_scope") or "metadata")
        if scope not in registry.RESTORE_TEST_SCOPES:
            raise StepError("config_invalid", "Choose what to restore.", retry=False)
        with service_errors():
            job = restore_tests.start(
                ctx.db, point_id=point.id, scope=scope, origin="flow", actor_id=_actor_id(ctx)
            )
        return self.finish(ctx, config, job, point_id=str(point.id))


@node
class PinPoint(_Action):
    type = "action.vault.pin"
    label = "Pin recovery point"
    description = "Keeps the recovery point from retention: pinned until someone unpins it, or for the time you " \
                  "give. Never shortens how long a point is kept."  # fmt: skip
    icon = "pin"
    idempotent = True
    fields = (POINT, Field("keep_for", "Keep for", "duration", default=None, min=3600, max=3650 * 86400,
                           help="Leave empty to pin it until someone unpins it."))  # fmt: skip
    produces = (Produced("point_id", "text", "Point"), Produced("pinned", "boolean", "Pinned"),
                Produced("protected_until", "date", "Protected until"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        if config.get("keep_for"):
            return "Keep the recovery point for " + str(config.get("keep_for"))
        return "Pin the recovery point"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import audit
        from sonara.services.vault import events

        point = _point(ctx, config.get("point_id"))
        if point.status not in ("complete", "partial"):
            raise StepError("conflict", f"A {point.status} recovery point can't be pinned.", retry=False)
        if config.get("keep_for"):
            until = ctx.now + timedelta(seconds=_seconds(config.get("keep_for"), 30 * 86400))
            if point.protected_until is None or point.protected_until < until:
                point.protected_until = until
        else:
            point.pinned = True
        ctx.db.flush()
        audit.record(ctx.db, "vault.point.pin", actor=ctx.owner, target_type="vault_recovery_point",
                     target_id=point.id, details={"pinned": point.pinned, "workflow_id": str(ctx.workflow.id),
                                                  "protected_until": point.protected_until.isoformat()
                                                  if point.protected_until else None})  # fmt: skip
        events.publish(ctx.db, "vault.point", {"point_id": point.id, "status": point.status,
                                               "verification": point.verification, "policy_id": point.policy_id})  # fmt: skip
        return NodeResult(output={"point_id": str(point.id), "pinned": point.pinned,
                                  "protected_until": point.protected_until.isoformat()
                                  if point.protected_until else None})  # fmt: skip


REPORT_OPTIONS = (Option("backup_summary", "Backup summary"), Option("protection", "Protection"),
                  Option("restore_test", "Restore tests"), Option("usage", "Storage usage"))  # fmt: skip


@node
class GenerateReport(_Action):
    type = "action.vault.report"
    label = "Generate backup report"
    description = "Makes a Vault report from what the database says for the period (the same report as Vault's " \
                  "Reports page) and, if you like, tells the administrators."  # fmt: skip
    icon = "file-bar-chart"
    fields = (Field("kind", "Report", "select", required=True, default="backup_summary", options=REPORT_OPTIONS,
                    expressions=False),
              Field("period", "Covering the last", "duration", default=7 * 86400, min=3600, max=366 * 86400),
              Field("notify", "Tell the administrators", "boolean", default=False, expressions=False))  # fmt: skip
    produces = (Produced("report_id", "text", "Report"), Produced("kind", "text", "Kind"),
                Produced("data", "object", "Numbers"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        from sonara.services.vault import reports

        return f"Make a {reports.LABELS.get(str(config.get('kind')), 'Vault').lower()} report"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.vault import events, reports

        kind = str(config.get("kind") or "backup_summary")
        if kind not in reports.KINDS:
            raise StepError("config_invalid", "Choose a report.", retry=False)
        seconds = min(max(_seconds(config.get("period"), 7 * 86400), 3600), 366 * 86400)
        with service_errors():
            report = reports.generate(ctx.db, kind, period_start=ctx.now - timedelta(seconds=seconds),
                                      period_end=ctx.now, actor_id=_actor_id(ctx), origin="flow")  # fmt: skip
        if config.get("notify"):
            events.notify_admins(ctx.db, f"{reports.LABELS[kind]} report",
                                 f"Workflow {quote(ctx.workflow.name)} made a report.", severity="info",
                                 data={"event": "vault.report", "report_id": report.id, "kind": kind},
                                 group_key=f"vault-report:{report.id}")  # fmt: skip
        return NodeResult(output={"report_id": str(report.id), "kind": kind, "data": report.data})


class _JobControl(_Action):
    idempotent = True
    fields = (Field("job_id", "Vault job", "text", required=True, default="{{trigger.job_id}}",
                    help="The trigger's job (backup started or failed), or a job id from an earlier step."),)  # fmt: skip
    produces = (Produced("job_id", "text", "Job"), Produced("status", "text", "Status"))
    action = "pause"

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"{self.action.capitalize()} the Vault job"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import audit
        from sonara.services.vault import jobs

        job = _job(ctx, config.get("job_id"))
        if job.kind not in CONTROLLED_JOBS:
            raise StepError("not_allowed", "Workflows pause and resume backups, verifications and restore tests "
                            "only.", retry=False)  # fmt: skip
        job = jobs.pause(ctx.db, job) if self.action == "pause" else jobs.resume(ctx.db, job)
        audit.record(ctx.db, f"vault.job.{self.action}", actor=ctx.owner, target_type="vault_job", target_id=job.id,
                     details={"kind": job.kind, "status": job.status, "workflow_id": str(ctx.workflow.id)})  # fmt: skip
        return NodeResult(output={"job_id": str(job.id), "status": job.status})


@node
class PauseJob(_JobControl):
    type = "action.vault.pause_job"
    label = "Pause backup job"
    description = "Pauses a backup, verification or restore test: at once when it is waiting, else at its next " \
                  "checkpoint. What it already did is kept."  # fmt: skip
    icon = "pause"
    action = "pause"


@node
class ResumeJob(_JobControl):
    type = "action.vault.resume_job"
    label = "Resume backup job"
    description = "Resumes a paused backup, verification or restore test from where it stopped."
    icon = "play"
    action = "resume"


# --- restoration (vault.restore) ----------------------------------------------------------------------------------

CONFLICT_OPTIONS = (Option("missing_only", "Only what is missing"), Option("merge", "Merge"),
                    Option("keep_current", "Keep what is there now"), Option("use_backup", "Use the backup's version"),
                    Option("copy", "Restore as a copy"))  # fmt: skip


def _restorer(ctx: RunContext, config: dict[str, Any]) -> User:
    """Who asks for the restoration: the owner, or in a system workflow the person in "For whom" (``vault.restore``)."""
    return person(ctx, config, permission="vault.restore")


@node
class RequestRestorePreview(_Action):
    type = "action.vault.restore_preview"
    label = "Request restoration preview"
    description = "Works out what restoring the selection from the recovery point would change (conflicts, " \
                  "dependencies, media, estimated transfer). Nothing is restored; the preview expires after an hour."  # fmt: skip
    icon = "eye"
    permission = "vault.restore"
    fields = (POINT,
              Field("selection", "What to restore", "textarea", required=True,
                    placeholder='{"items": [{"type": "recording", "id": "{{trigger.track.id}}"}]}',
                    help="A JSON object, as the restore preview's “selection” takes it."),
              Field("conflict_policy", "When something is there now", "select", default="missing_only",
                    options=CONFLICT_OPTIONS, expressions=False),
              AS_USER)  # fmt: skip
    produces = (Produced("restore_id", "text", "Restoration preview"), Produced("state", "text", "State"),
                Produced("preview", "object", "Preview"), Produced("estimate", "object", "Estimate"))  # fmt: skip
    emits = ()

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return check_person(config, scope)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Preview restoring from the recovery point"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.vault import restores

        user = _restorer(ctx, config)
        point = _point(ctx, config.get("point_id"))
        raw = config.get("selection")
        try:
            selection = raw if isinstance(raw, dict) else json.loads(str(raw or ""))
        except ValueError:
            selection = None
        if not isinstance(selection, dict) or not selection:
            raise StepError("config_invalid", "“What to restore” must be a JSON object.", retry=False)
        policy = str(config.get("conflict_policy") or "missing_only")
        if policy not in registry.CONFLICT_POLICIES or policy == "ask":
            raise StepError("config_invalid", "Choose what happens when something is there now.", retry=False)
        with service_errors():
            restore = restores.preview(ctx.db, actor=user, point_id=point.id, source="point", selection=selection,
                                       conflict_policy=policy)  # fmt: skip
        return NodeResult(output={"restore_id": str(restore.id), "state": restore.state,
                                  "preview": dict(restore.preview or {}), "estimate": dict(restore.estimate or {})})  # fmt: skip


def approved_upstream(ctx: RunContext) -> FlowApproval | None:
    """An approval this execution got from someone who holds ``vault.restore``, at an Approval step whose "approved"
    path leads to this step (None: there isn't one)."""
    from sonara.services.flow.graph import Graph

    graph = Graph.of(ctx.graph)
    approvals = [nid for nid, n in graph.nodes.items() if n.get("type") == "logic.approval"
                 and ctx.node_id in graph.reachable(nid, port="approved")]  # fmt: skip
    if not approvals:
        return None
    rows = ctx.db.execute(
        select(FlowApproval, User).join(FlowStep, FlowStep.id == FlowApproval.step_id)
        .join(User, User.id == FlowApproval.decided_by_id)
        .where(FlowApproval.execution_id == ctx.execution.id, FlowApproval.state == "approved",
               FlowStep.node_id.in_(approvals))
        .order_by(FlowApproval.decided_at.desc())
    ).all()  # fmt: skip
    for approval, decider in rows:
        if decider.is_active and decider.has_permission("vault.restore"):
            return approval
    return None


@node
class RequestRestore(_Action):
    type = "action.vault.restore"
    label = "Request authorized restoration"
    description = "Starts a previewed restoration. Runs only after an Approval step earlier in the workflow was " \
                  "approved by someone who may restore (vault.restore), with “Confirm the restoration” on; it is " \
                  "turned off when a workflow is imported."  # fmt: skip
    icon = "history"
    permission = "vault.restore"
    destructive = True
    confirm_fields = ("confirm_restore",)
    fields = (Field("restore_id", "Restoration preview", "text", required=True,
                    placeholder="{{nodes.preview.restore_id}}",
                    help="The id a “Request restoration preview” step gave (its restore_id)."),
              Field("confirm_restore", "Confirm the restoration", "boolean", default=False, expressions=False,
                    help="Restoring changes the library. Turned off when a workflow is imported."),
              AS_USER)  # fmt: skip
    produces = (Produced("restore_id", "text", "Restoration"), Produced("job_id", "text", "Vault job"),
                Produced("approved_by", "text", "Approved by"))  # fmt: skip
    emits = ("vault.restore_completed", "vault.restore_failed")

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return check_person(config, scope)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Start the previewed restoration (after approval)"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.vault import restores

        if config.get("confirm_restore") is not True:
            raise StepError("confirmation_required", "Turn on “Confirm the restoration” to let this step restore.",
                            retry=False)  # fmt: skip
        user = _restorer(ctx, config)
        restore_id = as_uuid(config.get("restore_id"))
        restore = ctx.db.get(VaultRestore, restore_id) if restore_id is not None else None
        if restore is None:
            raise StepError("config_invalid", "Give the id of a restoration preview.", retry=False)
        if restore.state not in RESTORABLE or (
            restore.expires_at is not None and restore.expires_at <= ctx.now
        ):
            raise StepError("conflict", "That restoration preview isn't waiting to be started (it ran, expired or "
                            "was cancelled).", retry=False)  # fmt: skip
        if restore.requested_by_id != user.id and not user.has_permission("vault.manage"):
            raise StepError(
                "permission_missing", "That restoration preview was made for someone else.", retry=False
            )
        approval = approved_upstream(ctx)
        if approval is None:
            raise StepError("approval_required", "A restoration from a workflow needs an Approval step before it, "
                            "approved by someone who may restore (vault.restore).", retry=False)  # fmt: skip
        with service_errors():
            job = restores.start(ctx.db, actor=user, restore_id=restore.id)
        return NodeResult(output={"restore_id": str(restore.id), "job_id": str(job.id),
                                  "approved_by": str(approval.decided_by_id)})  # fmt: skip


# --- review and notify (vault.manage) -----------------------------------------------------------------------------


@node
class ReviewExpired(_Action):
    type = "action.vault.review_expired"
    label = "Review expired backups"
    description = "Works out which recovery points retention would remove now and why the others are kept, and " \
                  "tells the administrators. Nothing is removed: retention does that on its own schedule."  # fmt: skip
    icon = "calendar-x"
    idempotent = True
    dry_run: DryRun = "safe"
    fields = (ANY_POLICY, Field("notify", "Tell the administrators", "boolean", default=True, expressions=False,
                                help="Only when retention would remove something."))  # fmt: skip
    produces = (Produced("would_expire", "number", "Points retention would remove"),
                Produced("kept", "number", "Points kept"), Produced("point_ids", "list", "Points it would remove"))  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.vault import events, retention

        policy = _policy(ctx, config.get("policy_id"), required=False)
        with service_errors():
            rows = retention.preview(ctx.db, policy_id=policy.id if policy else None)
        expiring = [str(r.get("point_id")) for r in rows if not r.get("keep")]
        kept = len(rows) - len(expiring)
        if expiring and config.get("notify") and not ctx.test:
            scope = f" of {quote(policy.name)}" if policy else ""
            events.notify_admins(ctx.db, "Recovery points retention will remove",
                                 f"Retention would remove {len(expiring)} recovery point(s){scope} and keep {kept}. "
                                 "Pin any you want to keep.", severity="info",
                                 data={"event": "vault.retention_review", "policy_id": policy.id if policy else None,
                                       "would_expire": len(expiring), "kept": kept},
                                 group_key="vault-retention-review")  # fmt: skip
        return NodeResult(output={"would_expire": len(expiring), "kept": kept, "point_ids": expiring[:100]})


SEVERITY_OPTIONS = (
    Option("info", "Information"),
    Option("warning", "Warning"),
    Option("critical", "Critical"),
)


@node
class NotifyAdministrator(_Action):
    type = "action.vault.notify"
    label = "Notify administrator"
    description = "Sends a Backups and recovery notification to everyone who manages Vault. Critical ones are " \
                  "sent at once, even to people who get Vault notifications as a digest."  # fmt: skip
    icon = "bell-ring"
    idempotent = True
    fields = (Field("title", "Title", "template", required=True, placeholder="Backup of {{trigger.policy_name}} "
                    "failed"),
              Field("message", "Message", "template", placeholder="{{trigger.error}}"),
              Field("severity", "Severity", "select", default="warning", options=SEVERITY_OPTIONS,
                    expressions=False))  # fmt: skip
    produces = (Produced("sent", "number", "People notified"),)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Tell the Vault administrators {quote(expr.to_text(config.get('title')))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.vault import events

        title_text = expr.to_text(config.get("title")).strip()[:200]
        if not title_text:
            raise StepError("config_invalid", "Give the notification a title.", retry=False)
        severity = str(config.get("severity") or "warning")
        if severity not in ("info", "warning", "critical"):
            raise StepError("config_invalid", "Choose a severity.", retry=False)
        sent = events.notify_admins(ctx.db, title_text, expr.to_text(config.get("message"))[:2000],
                                    severity=severity,
                                    data={"event": "flow.vault_notice", "workflow_id": ctx.workflow.id,
                                          "execution_id": ctx.execution.id})  # fmt: skip
        return NodeResult(output={"sent": sent})
