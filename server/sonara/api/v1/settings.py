from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, ValidationError

from sonara.api.deps import DB, ClientIP, get_current_user, require
from sonara.core.config import get_settings
from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.models import User
from sonara.services import audit, scheduling, service_keys
from sonara.services import setup as setup_service
from sonara.services.settings import GROUPS, all_public_groups, put_group
from sonara.worker import dispatch

router = APIRouter(prefix="/settings", tags=["settings"])
SystemAdmin = Annotated[User, Depends(require("system.manage"))]
SettingsUser = Annotated[User, Depends(get_current_user)]
# Groups that a narrower permission may manage in addition to system.manage.
_GROUP_PERMISSIONS = {
    "acquisition": "acquisition.manage",
    "metadata": "metadata.edit",
    "analysis": "metadata.edit",
    "lyrics": "metadata.edit",
    "recognition": "metadata.edit",
    "duplicates": "library.manage",
    "inbox": "library.manage",
    "videos": "library.manage",
    "versions": "metadata.edit",
    "compilations": "library.manage",
    "discovery": "acquisition.manage",
    "flow": "flow.manage",
    "collections": "acquisition.manage",
    "storage": "storage.manage",
    "storage_cache": "storage.manage",
    "storage_budget": "storage.manage",
    "storage_protection": "storage.manage",
    "storage_background": "storage.manage",
    "storage_streaming": "storage.manage",
    # Phase 36: automatic replacement, analysis scans, backup retention and destructive cleanup are system-wide
    # administrator decisions (§52.42); backup destinations are Sonara Storage routing (storage.manage)
    "quality": "system.manage",
    # Phase 37 (Sonara Watch): monitoring budgets, intervals and caps, like collections and discovery
    "watch": "acquisition.manage",
    # Phase 38 (Sonara Migration): network policy, upload caps, concurrency and retention
    "migration": "migration.manage",
    # Phase 40 (Sonara Vault): time zone, job concurrency, protection rules, recycle bin and revision retention
    "vault": "vault.manage",
}


def _authorize_group(user: User, group: str) -> None:
    if user.has_permission("system.manage"):
        return
    needed = _GROUP_PERMISSIONS.get(group)
    if needed is None or not user.has_permission(needed):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["system.manage"]})


_SETUP_STEP_FOR_GROUP = {"audio": "audio", "library": "audio", "background": "background"}


def _validation_failed(exc: ValidationError) -> ValidationFailed:
    fields: dict[str, list[str]] = {}
    for err in exc.errors():
        name = ".".join(str(p) for p in err.get("loc", ())) or "value"
        fields.setdefault(name, []).append(str(err.get("msg", "invalid value")).removeprefix("Value error, "))
    return ValidationFailed(fields)


@router.get("")
def get_all(db: DB, _: SystemAdmin) -> dict[str, dict[str, Any]]:
    return {name: group.model_dump(mode="json") for name, group in all_public_groups(db).items()}


@router.get("/limits")
def limits(_: SystemAdmin) -> dict[str, int]:
    """Deployment ceilings set by environment variables (read-only in the UI)."""
    settings = get_settings()
    return {
        "max_download_concurrency": settings.max_download_concurrency,
        "worker_concurrency": settings.worker_concurrency,
    }


class ServiceKeysIn(BaseModel):
    """Keys to save; ``null`` or an empty value removes a saved key. Keys not listed stay as they are."""

    values: dict[str, str | None]


@router.get("/service-keys")
def get_service_keys(db: DB, _: SystemAdmin) -> dict[str, Any]:
    """API keys for other services: where each one comes from, never a secret's value."""
    return service_keys.listing(db)


@router.put("/service-keys")
def put_service_keys(body: ServiceKeysIn, db: DB, admin: SystemAdmin, ip: ClientIP) -> dict[str, Any]:
    changed = service_keys.update(db, body.values, actor=admin)
    if changed:
        audit.record(db, "settings.service_keys", actor=admin, target_type="settings", target_id="service_keys",
                     ip_address=ip, details={"changed": changed})  # fmt: skip
    return service_keys.listing(db)


@router.get("/{group}")
def get_one(group: str, db: DB, user: SettingsUser) -> dict[str, Any]:
    _authorize_group(user, group)
    if group not in GROUPS:
        raise NotFound(f"Unknown settings group '{group}'.")
    return all_public_groups(db)[group].model_dump(mode="json")


@router.put("/{group}")
def put_one(
    group: str, db: DB, admin: SettingsUser, ip: ClientIP, body: Annotated[dict[str, Any], Body()]
) -> dict[str, Any]:
    _authorize_group(admin, group)
    schema = GROUPS.get(group)
    if schema is None:
        raise NotFound(f"Unknown settings group '{group}'.")
    try:
        validated = schema.model_validate(body)
    except ValidationError as exc:
        raise _validation_failed(exc) from exc
    if group == "duplicates":
        from sonara.services.library.duplicates import backup_folder_problem

        problem = backup_folder_problem(db, getattr(validated, "backup_folder", None))
        if problem:
            raise ValidationFailed({"backup_folder": [problem]})
    previous = all_public_groups(db).get(group)
    put_group(db, group, validated, actor=admin)
    if group == "metadata" and previous is not None and previous != validated:
        dispatch.enqueue_after_commit(db, "metadata.reresolve", queue="default")
    if group in (
        "background",
        "library",
        "analysis",
        "lyrics",
        "backups",
        "maintenance",
        "recognition",
        "inbox",
        "storage_cache",
        "storage_streaming",
        "collections",
        "quality",
        "watch",
    ):
        scheduling.ensure_system_schedules(db)
    if group == "maintenance":
        from sonara.services import maintenance

        maintenance.invalidate()
    if group == "subsonic":
        from sonara.services.subsonic import config as subsonic_config

        subsonic_config.invalidate()
        dispatch.after_commit(db, subsonic_config.invalidate)
    if group == "vault":
        from sonara.services.vault import config as vault_config

        vault_config.invalidate()
        dispatch.after_commit(db, vault_config.invalidate)
    if group == "flow":
        from sonara.services.flow import intake

        intake.settings_changed(db)
    if group == "storage":
        from sonara.services.storage import config as storage_config

        storage_config.invalidate()
    if group == "storage_cache":
        from sonara.services.storage import cache as storage_cache

        storage_cache.invalidate_settings()
    if group == "storage_protection":
        from sonara.services.storage import enforce

        enforce.invalidate()
    if group == "storage_background":
        from sonara.services.storage import background as storage_background

        storage_background.invalidate()
    if group == "storage_streaming":
        from sonara.core import network
        from sonara.services.storage import variants

        network.invalidate()
        variants.invalidate()
        dispatch.after_commit(db, network.invalidate)
        dispatch.after_commit(db, variants.invalidate)
    if group in _SETUP_STEP_FOR_GROUP:
        setup_service.mark_step(db, _SETUP_STEP_FOR_GROUP[group])
    audit.record(
        db,
        "settings.update",
        actor=admin,
        target_type="settings",
        target_id=group,
        ip_address=ip,
        details=validated.model_dump(mode="json"),
    )
    return validated.model_dump(mode="json")
