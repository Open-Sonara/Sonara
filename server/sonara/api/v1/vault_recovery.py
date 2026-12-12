"""Sonara Vault (Phase 40) recovery readiness — owner: the recovery builder (decisions §9, §11). Routes:
``GET /vault/overview``, ``GET /vault/health`` (alerts, objectives), verification (``POST
/vault/recovery-points/{id}/verify``, ``GET /vault/verifications``), restore tests (``GET/POST
/vault/restore-tests``), keys (``GET/POST /vault/keys``, recovery kit, passphrase, offline recipients, rotation),
``GET/PUT /vault/settings`` (the ``vault`` group), recovery mode (``GET /vault/recovery-mode``, ``POST
/vault/recovery-mode/checks``, ``POST /vault/recovery-mode/approve``).

Everything here needs ``vault.manage`` except ``GET /vault/recovery-mode``, which tells anyone with ``vault.use``
whether recovery mode is on (the checklist only with ``vault.manage``). Demo guests and API keys are refused by the
router (``sonara.api.vault_common``). Keys are never returned except once in the recovery kit (audited, no-store).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import Body, Query, Response
from pydantic import ValidationError
from sqlalchemy import select, tuple_

from sonara.api.deps import DB, ClientIP
from sonara.api.vault_common import (
    DEFAULT,
    Cursor,
    Limit,
    VaultManager,
    VaultUser,
    accepted,
    is_manager,
    next_time_cursor,
    obj,
    time_cursor,
    vault_router,
)
from sonara.core.errors import BadRequest, NotFound, ValidationFailed
from sonara.core.security import verify_password
from sonara.models import VaultDestination, VaultKey, VaultRestoreTest, VaultVerification
from sonara.models.vault import VERIFICATION_RESULTS
from sonara.schemas.vault import VaultJobAccepted
from sonara.schemas.vault_recovery import (
    ApproveIn,
    KeyCreateIn,
    KitIn,
    PassphraseIn,
    RecipientIn,
    RestoreTestAccepted,
    RestoreTestIn,
    RestoreTestOut,
    RestoreTestPage,
    VerificationOut,
    VerificationPage,
    VerifyIn,
)
from sonara.services import audit
from sonara.services.settings import VaultSettings, get_group, put_group
from sonara.services.vault import (
    config as vault_config,
)
from sonara.services.vault import (
    keys,
    recovery_health,
    recovery_keys,
    recovery_mode,
    registry,
    restore_tests,
    verification,
)
from sonara.worker import dispatch

router = vault_router()

NO_STORE = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}


# --- overview and health ------------------------------------------------------------------------------------------


@router.get("/overview")
def vault_overview(db: DB, _: VaultManager) -> dict[str, Any]:
    """The Vault dashboard's figures (spec 55.36): computed on every call, nothing cached."""
    return obj(recovery_health.overview(db))


@router.get("/health")
def vault_health(db: DB, _: VaultManager) -> dict[str, Any]:
    """Protection health: policies and their objectives, destinations, open alerts, unprotected categories and
    assets, and PostgreSQL's own WAL archiving (detected, not a Sonara feature)."""
    return obj(recovery_health.health(db))


# --- verification -------------------------------------------------------------------------------------------------


@router.post("/recovery-points/{point_id}/verify", status_code=202)
def vault_verify(
    point_id: uuid.UUID, body: VerifyIn, db: DB, user: VaultManager, ip: ClientIP
) -> VaultJobAccepted:
    job = verification.start(db, point_id=point_id, level=body.level, origin="manual", actor_id=user.id,
                             destination_id=body.destination_id)  # fmt: skip
    audit.record(db, "vault.point.verify", actor=user, target_type="vault_point", target_id=point_id, ip_address=ip,
                 details={"level": body.level, "job_id": str(job.id)})  # fmt: skip
    return accepted(job)


@router.get("/verifications")
def vault_verifications(db: DB, _: VaultManager, point_id: uuid.UUID | None = None,
                        destination_id: uuid.UUID | None = None,
                        status: str | None = Query(default=None, max_length=16),
                        limit: Limit = DEFAULT, cursor: Cursor = None) -> VerificationPage:  # fmt: skip
    """Verification runs, newest first."""
    if status is not None and status not in VERIFICATION_RESULTS:
        raise BadRequest("Unknown verification status.", details={"statuses": list(VERIFICATION_RESULTS)})
    query = select(VaultVerification)
    if point_id is not None:
        query = query.where(VaultVerification.point_id == point_id)
    if destination_id is not None:
        query = query.where(VaultVerification.destination_id == destination_id)
    if status is not None:
        query = query.where(VaultVerification.status == status)
    after = time_cursor(cursor)
    if after is not None:
        query = query.where(tuple_(VaultVerification.started_at, VaultVerification.id) < tuple_(*after))
    rows = list(db.scalars(query.order_by(VaultVerification.started_at.desc(), VaultVerification.id.desc())
                           .limit(limit)))  # fmt: skip
    items = [VerificationOut.model_validate(r) for r in rows]
    cursor_rows = [_TimeRow(r.started_at, r.id) for r in rows]
    return VerificationPage(items=items, next_cursor=next_time_cursor(cursor_rows, limit))


class _TimeRow:
    def __init__(self, created_at: Any, row_id: uuid.UUID) -> None:
        self.created_at, self.id = created_at, row_id


# --- restore tests ------------------------------------------------------------------------------------------------


@router.post("/restore-tests", status_code=202)
def vault_restore_test_start(
    body: RestoreTestIn, db: DB, user: VaultManager, ip: ClientIP
) -> RestoreTestAccepted:
    """Restore a point into a temporary database (and sample media into a drill folder) and check it. Nothing runs
    against the copy but the checks; it's dropped afterwards."""
    job = restore_tests.start(db, point_id=body.point_id, scope=body.scope, origin="manual", actor_id=user.id,
                              destination_id=body.destination_id)  # fmt: skip
    test = db.get(VaultRestoreTest, job.test_id) if job.test_id else None
    if test is None:
        raise NotFound("Restore test not found.")
    audit.record(db, "vault.restore_test.start", actor=user, target_type="vault_restore_test", target_id=test.id,
                 ip_address=ip, details={"point_id": str(body.point_id), "scope": body.scope})  # fmt: skip
    return RestoreTestAccepted(test=RestoreTestOut.model_validate(test), job_id=job.id)


@router.get("/restore-tests")
def vault_restore_tests(db: DB, _: VaultManager, point_id: uuid.UUID | None = None,
                        policy_id: uuid.UUID | None = None,
                        status: str | None = Query(default=None, max_length=16),
                        limit: Limit = DEFAULT, cursor: Cursor = None) -> RestoreTestPage:  # fmt: skip
    if status is not None and status not in registry.RESTORE_TEST_STATUSES:
        raise BadRequest(
            "Unknown restore test status.", details={"statuses": list(registry.RESTORE_TEST_STATUSES)}
        )
    query = select(VaultRestoreTest)
    if point_id is not None:
        query = query.where(VaultRestoreTest.point_id == point_id)
    if policy_id is not None:
        query = query.where(VaultRestoreTest.policy_id == policy_id)
    if status is not None:
        query = query.where(VaultRestoreTest.status == status)
    after = time_cursor(cursor)
    if after is not None:
        query = query.where(tuple_(VaultRestoreTest.created_at, VaultRestoreTest.id) < tuple_(*after))
    rows = list(db.scalars(query.order_by(VaultRestoreTest.created_at.desc(), VaultRestoreTest.id.desc())
                           .limit(limit)))  # fmt: skip
    return RestoreTestPage(items=[RestoreTestOut.model_validate(r) for r in rows],
                           next_cursor=next_time_cursor(rows, limit))  # fmt: skip


@router.get("/restore-tests/{test_id}")
def vault_restore_test(test_id: uuid.UUID, db: DB, _: VaultManager) -> RestoreTestOut:
    test = db.get(VaultRestoreTest, test_id)
    if test is None:
        raise NotFound("Restore test not found.")
    return RestoreTestOut.model_validate(test)


# --- keys -------------------------------------------------------------------------------------------------------


def _key(db: DB, key_id: str) -> VaultKey:
    key = keys.get_key(db, key_id) if len(key_id) <= 16 else None
    if key is None:
        raise NotFound("Key not found.")
    return key


@router.get("/keys")
def vault_keys(db: DB, _: VaultManager) -> dict[str, Any]:
    """Every key with its recovery paths and the destinations using it: never key material."""
    rows = list(db.scalars(select(VaultKey).order_by(VaultKey.status, VaultKey.created_at.desc())))
    return obj(
        {
            "items": [recovery_keys.key_out(db, k) for k in rows],
            "offline_key_hint": recovery_keys.AGE_KEYGEN_HINT,
        }
    )


@router.post("/keys", status_code=201)
def vault_key_create(body: KeyCreateIn, db: DB, user: VaultManager) -> dict[str, Any]:
    """A new active key. Until it has a recovery path (kit, passphrase or offline key) the alert
    ``key_not_exported`` is open and destinations off this server can't use it."""
    key = keys.create_key(db, label=body.label, actor=user)
    return obj(recovery_keys.key_out(db, key))


@router.post("/keys/{key_id}/kit")
def vault_key_kit(
    key_id: str, body: KitIn, db: DB, user: VaultManager, ip: ClientIP, response: Response
) -> dict[str, Any]:
    """The recovery kit (the key and each destination's naming key) as text, once per request: never stored or
    cached. Needs ``confirm`` and the current password (people without a password confirm only). Audited."""
    key = _key(db, key_id)
    if not body.confirm:
        raise ValidationFailed({"confirm": ["confirm that you'll keep the recovery kit somewhere safe"]})
    if user.password_set and not verify_password(user.password_hash, body.current_password or ""):
        audit.record_separately("vault.key.kit_refused", actor=user, target_type="vault_key", target_id=key.key_id,
                                ip_address=ip)  # fmt: skip
        raise ValidationFailed({"current_password": ["is incorrect"]})
    try:
        text = keys.recovery_kit(db, key, actor=user)
    except keys.KeyUnavailable as exc:
        raise BadRequest(str(exc), details={"reason": "key_unavailable"}) from None
    recovery_keys.wake_rotations(db, key)
    response.headers.update(NO_STORE)
    return {"key_id": key.key_id, "filename": f"sonara-vault-recovery-kit-{key.key_id}.txt", "kit": text}


@router.put("/keys/{key_id}/passphrase")
def vault_key_passphrase(key_id: str, body: PassphraseIn, db: DB, user: VaultManager) -> dict[str, Any]:
    """Set or replace the recovery passphrase: the key is written, wrapped with it, to every destination using the
    key (``keys/<key_id>.pass.age``). The passphrase is never stored."""
    key = _key(db, key_id)
    recovery_keys.check_passphrase(body.passphrase, username=user.username)
    try:
        keys.set_passphrase(db, key, body.passphrase, actor=user)
    except keys.KeyUnavailable as exc:
        raise BadRequest(str(exc), details={"reason": "key_unavailable"}) from None
    recovery_keys.wake_rotations(db, key)
    return obj(recovery_keys.key_out(db, key))


@router.post("/keys/{key_id}/recipients", status_code=201)
def vault_key_recipient_add(key_id: str, body: RecipientIn, db: DB, user: VaultManager) -> dict[str, Any]:
    """Add an offline key (its public ``age1…`` part, from ``age-keygen -pq=false``): the key is written, encrypted
    to it, to every destination using the key (``keys/<key_id>.offline.age``)."""
    key = _key(db, key_id)
    recipient = body.recipient.strip()
    if recipient.lower().startswith("age1pq"):
        raise ValidationFailed({"recipient": [recovery_keys.AGE_KEYGEN_HINT]})
    try:
        keys.add_offline_recipient(db, key, label=body.label, recipient=recipient, actor=user)
    except BadRequest as exc:
        raise ValidationFailed({"recipient": [f"{exc.message} {recovery_keys.AGE_KEYGEN_HINT}"]}) from None
    recovery_keys.wake_rotations(db, key)
    return obj(recovery_keys.key_out(db, key))


@router.delete("/keys/{key_id}/recipients")
def vault_key_recipient_remove(key_id: str, db: DB, user: VaultManager,
                               recipient: str = Query(min_length=1, max_length=200)) -> dict[str, Any]:  # fmt: skip
    key = _key(db, key_id)
    keys.remove_offline_recipient(db, key, recipient.strip(), actor=user)
    return obj(recovery_keys.key_out(db, key))


@router.post("/keys/{key_id}/rotate", status_code=202)
def vault_key_rotate(key_id: str, db: DB, user: VaultManager) -> VaultJobAccepted:
    """Rotate: a new key encrypts from now on, the destinations switch to it, the old key is retired and still reads
    what it wrote. Waits (``key_not_exported``) until the new key has a recovery path when a destination is off this
    server."""
    job, _ = recovery_keys.start_rotation(db, _key(db, key_id), actor=user)
    return accepted(job)


# --- settings -----------------------------------------------------------------------------------------------------


@router.get("/settings")
def vault_settings(db: DB, _: VaultManager) -> dict[str, Any]:
    return get_group(db, "vault", VaultSettings).model_dump(mode="json")


@router.put("/settings")
def vault_settings_update(db: DB, user: VaultManager, ip: ClientIP,
                          body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:  # fmt: skip
    try:
        validated = VaultSettings.model_validate(body)
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            name = ".".join(str(p) for p in err.get("loc", ())) or "value"
            fields.setdefault(name, []).append(
                str(err.get("msg", "invalid value")).removeprefix("Value error, ")
            )
        raise ValidationFailed(fields) from None
    if validated.operation_destination_id is not None:
        destination = db.get(VaultDestination, uuid.UUID(validated.operation_destination_id))
        if destination is None:
            raise ValidationFailed({"operation_destination_id": ["no such destination"]})
    previous = get_group(db, "vault", VaultSettings)
    put_group(db, "vault", validated, actor=user)
    vault_config.invalidate()
    dispatch.after_commit(db, vault_config.invalidate)
    changed = sorted(k for k in VaultSettings.model_fields if getattr(previous, k) != getattr(validated, k))
    audit.record(db, "settings.update", actor=user, target_type="settings", target_id="vault", ip_address=ip,
                 details={"changed": changed})  # fmt: skip
    return validated.model_dump(mode="json")


# --- recovery mode ------------------------------------------------------------------------------------------------


@router.get("/recovery-mode")
def vault_recovery_mode(db: DB, user: VaultUser) -> dict[str, Any]:
    """Whether the server is in recovery mode; with ``vault.manage`` also the restore checklist."""
    if not is_manager(user):
        return {"active": recovery_mode.is_active(db)}
    return obj(recovery_mode.checklist(db))


@router.post("/recovery-mode/checks")
def vault_recovery_checks(db: DB, user: VaultManager) -> dict[str, Any]:
    """Run the relationship, permission and schema checks and decode a few files now; stored in the checklist."""
    recovery_mode.run_checks(db)
    audit.record(db, "vault.recovery_mode.checks", actor=user, target_type="vault_recovery")
    return obj(recovery_mode.checklist(db))


@router.post("/recovery-mode/approve")
def vault_recovery_approve(body: ApproveIn, db: DB, user: VaultManager) -> dict[str, Any]:
    """Approve production activation: schedules, Flow, downloads and outbound deliveries start again."""
    if not body.confirm:
        raise ValidationFailed({"confirm": ["confirm that the restored server may go back to production"]})
    recovery_mode.approve(db, actor=user)
    return obj(recovery_mode.checklist(db))
