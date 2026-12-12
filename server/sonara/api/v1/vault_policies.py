"""Sonara Vault (Phase 40) policies and destinations — owner: the policies builder (decisions §3, §5, §7, §9).

Every route needs ``vault.manage`` (demo guests and API keys are refused by the router): destinations (list, create,
change, delete, test), policies (list, create, change, delete, export, import, a 3-2-1 assessment of a proposed set
of destinations), the official profiles, policy assignments and the effective policy of a target, the schedule of
upcoming runs, usage and budgets, and retention (preview and execute). "Run now" is ``POST /vault/backups`` (the
engine's routes).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Query, status
from sqlalchemy import select

from sonara.api.deps import DB, ClientIP
from sonara.api.vault_common import VaultManager, accepted, obj, out, vault_router
from sonara.core.errors import NotFound
from sonara.models import VaultDestination, VaultPolicy
from sonara.schemas.vault import VaultJobAccepted
from sonara.schemas.vault_policies import (
    VaultAssessIn,
    VaultAssignmentIn,
    VaultAssignmentPatch,
    VaultDestinationIn,
    VaultDestinationPatch,
    VaultPolicyImportIn,
    VaultPolicyIn,
    VaultProfileUseIn,
    VaultRetentionIn,
)
from sonara.services.vault import (
    budgets,
    destinations,
    policies,
    policies_assessment,
    policies_profiles,
    policies_schedule,
    policies_templates,
    retention,
)

router = vault_router()


# --- destinations ---------------------------------------------------------------------------------------------------


@router.get("/destinations")
def vault_destinations(db: DB, user: VaultManager) -> dict[str, Any]:
    """Every destination with health, usage, role, capabilities, immutability and encryption."""
    usage = destinations.usage_by_destination(db)
    rows = db.scalars(select(VaultDestination).order_by(VaultDestination.kind, VaultDestination.name))
    return obj({"items": [destinations.describe(db, d, usage=usage.get(d.id, {"objects": 0, "stored_bytes": 0}))
                          for d in rows]})  # fmt: skip


@router.post("/destinations", status_code=status.HTTP_201_CREATED)
def vault_destination_create(
    body: VaultDestinationIn, db: DB, user: VaultManager, ip: ClientIP
) -> dict[str, Any]:
    """A destination on a Storage location and prefix; writes the repository (or adopts the one found there)."""
    destination, adopted = destinations.create_destination(db, actor=user, ip_address=ip, **body.model_dump())
    return obj({"destination": destinations.describe(db, destination), "adopted": adopted})


@router.get("/destinations/{destination_id}")
def vault_destination(destination_id: uuid.UUID, db: DB, user: VaultManager) -> dict[str, Any]:
    return obj(destinations.describe(db, destinations.get(db, destination_id)))


@router.patch("/destinations/{destination_id}")
def vault_destination_update(destination_id: uuid.UUID, body: VaultDestinationPatch, db: DB, user: VaultManager,
                             ip: ClientIP) -> dict[str, Any]:  # fmt: skip
    destination = destinations.update_destination(db, destinations.get(db, destination_id),
                                                  body.model_dump(exclude_unset=True), actor=user, ip_address=ip)  # fmt: skip
    return obj(destinations.describe(db, destination))


@router.delete("/destinations/{destination_id}")
def vault_destination_delete(destination_id: uuid.UUID, db: DB, user: VaultManager, ip: ClientIP,
                             forget: bool = False) -> dict[str, Any]:  # fmt: skip
    """Refused while the destination holds copies unless ``forget=true``, which removes Sonara's records only (the
    data on the destination stays)."""
    removed = destinations.delete_destination(db, destinations.get(db, destination_id), actor=user, forget=forget,
                                              ip_address=ip)  # fmt: skip
    return obj({"removed": removed})


@router.post("/destinations/{destination_id}/test")
def vault_destination_test(destination_id: uuid.UUID, db: DB, user: VaultManager) -> dict[str, Any]:
    """Write, read back and delete a small probe object, check the repository and refresh the capabilities."""
    return obj(destinations.check_connection(db, destinations.get(db, destination_id), actor=user))


# --- policies -------------------------------------------------------------------------------------------------------


@router.get("/policies")
def vault_policies(db: DB, user: VaultManager) -> dict[str, Any]:
    rows = db.scalars(select(VaultPolicy).order_by(VaultPolicy.name))
    return obj({"items": [policies.describe(db, p) for p in rows]})


@router.post("/policies", status_code=status.HTTP_201_CREATED)
def vault_policy_create(body: VaultPolicyIn, db: DB, user: VaultManager, ip: ClientIP) -> dict[str, Any]:
    policy = policies.create_policy(db, body.model_dump(exclude_unset=True), actor=user, ip_address=ip)
    return obj(policies.describe(db, policy))


@router.post("/policies/assess")
def vault_policy_assess(body: VaultAssessIn, db: DB, user: VaultManager) -> dict[str, Any]:
    """The 3-2-1 assessment of a set of destinations before a policy is saved."""
    rows = [destinations.get(db, i) for i in dict.fromkeys(body.destination_ids)]
    return obj(policies_assessment.assess_destinations(db, rows, target=body.protection_target))


@router.post("/policies/import", status_code=status.HTTP_201_CREATED)
def vault_policy_import(
    body: VaultPolicyImportIn, db: DB, user: VaultManager, ip: ClientIP
) -> dict[str, Any]:
    """A portable policy (``sonara.backup_policy``), created switched off and needing review."""
    policy, review = policies_templates.import_portable(db, user, body.content, origin="template", name=body.name,
                                                        ip_address=ip)  # fmt: skip
    return obj({"policy": policies.describe(db, policy), "review": review})


@router.get("/policies/{policy_id}")
def vault_policy(policy_id: uuid.UUID, db: DB, user: VaultManager) -> dict[str, Any]:
    return obj(policies.describe(db, policies.get(db, policy_id)))


@router.patch("/policies/{policy_id}")
def vault_policy_update(policy_id: uuid.UUID, body: VaultPolicyIn, db: DB, user: VaultManager,
                        ip: ClientIP) -> dict[str, Any]:  # fmt: skip
    policy = policies.update_policy(db, policies.get(db, policy_id), body.model_dump(exclude_unset=True), actor=user,
                                    ip_address=ip)  # fmt: skip
    return obj(policies.describe(db, policy))


@router.delete("/policies/{policy_id}")
def vault_policy_delete(policy_id: uuid.UUID, db: DB, user: VaultManager, ip: ClientIP,
                        confirm: bool = False) -> dict[str, Any]:  # fmt: skip
    """Needs ``confirm=true`` (409 ``confirmation_required`` with the number of points otherwise); the points stay."""
    return obj(
        policies.delete_policy(db, policies.get(db, policy_id), actor=user, confirm=confirm, ip_address=ip)
    )


@router.get("/policies/{policy_id}/export")
def vault_policy_export(policy_id: uuid.UUID, db: DB, user: VaultManager) -> dict[str, Any]:
    """The portable form (template kind ``backup_policy``): no destinations, libraries, keys or credentials."""
    return obj({"kind": "backup_policy",
                "content": policies_templates.export_portable(db, policies.get(db, policy_id))})  # fmt: skip


# --- profiles -------------------------------------------------------------------------------------------------------


@router.get("/profiles")
def vault_profiles(db: DB, user: VaultManager) -> dict[str, Any]:
    return obj({"items": policies_profiles.list_profiles(db)})


@router.post("/profiles/{key}/use", status_code=status.HTTP_201_CREATED)
def vault_profile_use(
    key: str, body: VaultProfileUseIn, db: DB, user: VaultManager, ip: ClientIP
) -> dict[str, Any]:
    """A new editable policy from an official profile, with the destinations chosen here."""
    policy = policies_profiles.use(db, key, actor=user, destination_ids=list(dict.fromkeys(body.destination_ids)),
                                   name=body.name, library_root_ids=body.library_root_ids, enabled=body.enabled,
                                   ip_address=ip)  # fmt: skip
    return obj(policies.describe(db, policy))


# --- assignments and the effective policy ---------------------------------------------------------------------------


@router.get("/assignments")
def vault_assignments(db: DB, user: VaultManager, policy_id: uuid.UUID | None = None,
                      target_kind: str | None = Query(default=None, max_length=16)) -> dict[str, Any]:  # fmt: skip
    rows = policies.list_assignments(db, policy_id=policy_id, target_kind=target_kind)
    return obj({"items": [policies.assignment_out(db, r) for r in rows]})


@router.post("/assignments", status_code=status.HTTP_201_CREATED)
def vault_assignment_create(
    body: VaultAssignmentIn, db: DB, user: VaultManager, ip: ClientIP
) -> dict[str, Any]:
    row = policies.create_assignment(db, actor=user, policy_id=body.policy_id, target_kind=body.target_kind,
                                     target_id=body.target_id, required=body.required, ip_address=ip)  # fmt: skip
    return obj(policies.assignment_out(db, row))


@router.patch("/assignments/{assignment_id}")
def vault_assignment_update(assignment_id: uuid.UUID, body: VaultAssignmentPatch, db: DB, user: VaultManager,
                            ip: ClientIP) -> dict[str, Any]:  # fmt: skip
    row = policies.update_assignment(db, assignment_id, actor=user, required=body.required, ip_address=ip)
    return obj(policies.assignment_out(db, row))


@router.delete("/assignments/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT)
def vault_assignment_delete(assignment_id: uuid.UUID, db: DB, user: VaultManager, ip: ClientIP) -> None:
    policies.delete_assignment(db, assignment_id, actor=user, ip_address=ip)


@router.get("/effective")
def vault_effective(db: DB, user: VaultManager, target_kind: str = Query(max_length=16),
                    target_id: str | None = Query(default=None, max_length=200)) -> dict[str, Any]:  # fmt: skip
    """The policies that apply to a library, collection, operation kind (or everything) and where each comes from."""
    return obj(policies.effective(db, target_kind, target_id))


# --- schedule, usage ------------------------------------------------------------------------------------------------


@router.get("/schedule")
def vault_schedule(db: DB, user: VaultManager, runs: int = Query(default=3, ge=1, le=10)) -> dict[str, Any]:
    """Upcoming runs of every policy (Scheduled Backups), with time zones, jitter, catch-up and overdue state."""
    return obj({"items": policies_schedule.upcoming(db, runs=runs)})


@router.get("/usage")
def vault_usage(db: DB, user: VaultManager, months: int = Query(default=3, ge=1, le=24),
                policy_id: uuid.UUID | None = None, destination_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Stored and transferred bytes, requests and estimated costs per month, destination and policy."""
    return obj(budgets.usage(db, months=months, policy_id=policy_id, destination_id=destination_id))


# --- retention ------------------------------------------------------------------------------------------------------


@router.post("/retention/preview")
def vault_retention_preview(body: VaultRetentionIn, db: DB, user: VaultManager) -> dict[str, Any]:
    """Per point: kept or removed now, with the reasons and what blocks removal (a deleted policy's id previews the
    points it left)."""
    points = retention.preview(db, policy_id=body.policy_id)
    summary = {"points": len(points), "keep": sum(1 for p in points if p["keep"]),
               "remove": sum(1 for p in points if p["removable"]),
               "waiting_for_lock": sum(1 for p in points if not p["keep"] and p["blockers"])}  # fmt: skip
    return {"summary": summary, "points": out(points)}


@router.post("/retention/execute", status_code=status.HTTP_202_ACCEPTED)
def vault_retention_execute(body: VaultRetentionIn, db: DB, user: VaultManager) -> VaultJobAccepted:
    """Re-evaluate and remove what retention lets go (a ``retention`` job), then garbage-collect."""
    if body.policy_id is not None and db.get(VaultPolicy, body.policy_id) is None:
        raise NotFound("Policy not found.")
    return accepted(retention.start_execute(db, policy_id=body.policy_id, origin="manual", actor_id=user.id))
