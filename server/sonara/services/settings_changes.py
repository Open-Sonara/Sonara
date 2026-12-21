"""Saving a public settings group with everything that follows from it: the checks beyond the schema, the jobs and
caches a group drives, and the setup steps it completes. The Settings pages (``PUT /settings/{group}``) and the
restore of a settings revision (Phase 40) both go through :func:`save_group`, so a restored group takes effect the
same way an edited one does."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import User
from sonara.services.settings import GROUPS, _Group, all_public_groups, put_group

_SETUP_STEP_FOR_GROUP = {"audio": "audio", "library": "audio", "background": "background"}
_SCHEDULED_GROUPS = ("background", "library", "analysis", "lyrics", "backups", "maintenance", "recognition", "inbox",
                     "storage_cache", "storage_streaming", "collections", "quality", "watch",
                     "timemachine", "blend", "insights")  # fmt: skip


def validation_failed(exc: ValidationError) -> ValidationFailed:
    fields: dict[str, list[str]] = {}
    for err in exc.errors():
        name = ".".join(str(p) for p in err.get("loc", ())) or "value"
        fields.setdefault(name, []).append(str(err.get("msg", "invalid value")).removeprefix("Value error, "))
    return ValidationFailed(fields)


def _check_vault_destination(db: Session, destination_id: str | None) -> None:
    """Protected operations store their media on this destination: it must exist (as ``PUT /vault/settings`` checks),
    or every required operation would be refused."""
    import uuid

    from sonara.models.vault import VaultDestination

    if destination_id is not None and db.get(VaultDestination, uuid.UUID(destination_id)) is None:
        raise ValidationFailed({"operation_destination_id": ["no such destination"]})


def save_group(db: Session, group: str, body: dict[str, Any], *, actor: User) -> _Group:
    """Validate and save a public settings group (the caller checked the permission), then apply what it drives."""
    from sonara.services import scheduling
    from sonara.services import setup as setup_service
    from sonara.worker import dispatch

    schema = GROUPS.get(group)
    if schema is None:
        raise NotFound(f"Unknown settings group '{group}'.")
    try:
        validated = schema.model_validate(body)
    except ValidationError as exc:
        raise validation_failed(exc) from exc
    if group == "duplicates":
        from sonara.services.library.duplicates import backup_folder_problem

        problem = backup_folder_problem(db, getattr(validated, "backup_folder", None))
        if problem:
            raise ValidationFailed({"backup_folder": [problem]})
    if group == "vault":
        _check_vault_destination(db, getattr(validated, "operation_destination_id", None))
    previous = all_public_groups(db).get(group)
    put_group(db, group, validated, actor=actor)
    if group == "metadata" and previous is not None and previous != validated:
        dispatch.enqueue_after_commit(db, "metadata.reresolve", queue="default")
    if group in _SCHEDULED_GROUPS:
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
    if group == "timemachine":
        from sonara.services.timemachine import config as timemachine_config

        timemachine_config.invalidate()
        dispatch.after_commit(db, timemachine_config.invalidate)
    if group == "blend":
        from sonara.services.blend import config as blend_config

        blend_config.invalidate()
        dispatch.after_commit(db, blend_config.invalidate)
    if group == "insights":
        from sonara.services.insights import config as insights_config
        from sonara.services.insights import methodology

        methodology.remember(db, previous, validated)
        insights_config.invalidate()
        dispatch.after_commit(db, insights_config.invalidate)
    if group == "visualizer":
        from sonara.services.visualizer import config as visualizer_config

        visualizer_config.saved(db, previous, validated)
    if group == "scrobbling":
        from sonara.services.scrobble import accounts as scrobble_accounts
        from sonara.services.scrobble import config as scrobble_config

        scrobble_config.invalidate()
        dispatch.after_commit(db, scrobble_config.invalidate)
        scrobble_accounts.settings_changed(db, validated)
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
    return validated
