"""Sonara Blend (Phase 42), foundation routes: your Blends, one Blend and its settings, archiving and deleting, the
vocabulary, your preferences, jobs, and the server administrator's list. The other areas have their own routers:
``blends_taste``, ``blends_generation``, ``blends_people``, ``blends_guests``, ``blends_voting``, ``blends_experience``,
``blends_library`` and ``blends_automation``. Who may call and what answers look like: ``api/blend_common.py``.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from typing import Any, Literal

from fastapi import Query, Response

from sonara.api.blend_common import (
    DEFAULT,
    BlendAdmin,
    BlendCreator,
    BlendUser,
    Cursor,
    Limit,
    WithNames,
    blend_out,
    blends_out,
    blends_router,
    job_out,
    next_time_cursor,
    out,
    time_cursor,
)
from sonara.api.deps import DB
from sonara.core.errors import Forbidden, NotFound
from sonara.schemas.blend import BlendCreate, BlendJobOut, BlendPreferencesIn, BlendRestore, BlendUpdate
from sonara.services import audit
from sonara.services.blend import access, config, jobs, preferences, registry, service
from sonara.services.timemachine.preferences import zone_name

router = blends_router()


# --- before the routes with an id -----------------------------------------------------------------------------------


@router.get("")
def blends_list(
    db: DB,
    user: BlendUser,
    names: WithNames,
    status: Literal["open", "archived", "all"] = "open",
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """The Blends you're in, newest first (``archived``: ended ones too)."""
    rows = service.list_for(db, user, status=status, limit=limit, before=time_cursor(cursor))
    return {"items": blends_out(db, user, rows, names=names), "next_cursor": next_time_cursor(rows, limit)}


@router.post("", status_code=201)
def blends_create(body: BlendCreate, db: DB, user: BlendCreator) -> dict[str, Any]:
    """Start a Blend. You're its owner and first participant with the choices sent; the first playlist is made when
    someone joins or when you ask for it."""
    blend = service.create(
        db, user, name=body.name, type_=body.type, choices=body.choices.choices(), description=body.description,
        settings=body.settings, timezone=body.timezone, expires_at=body.expires_at, allow_guests=body.allow_guests,
    )  # fmt: skip
    audit.record(db, "blend.create", actor=user, target_type="blend", target_id=blend.id,
                 details={"type": blend.type})  # fmt: skip
    db.refresh(blend)
    _, granted = access.get_blend(db, user, blend.id)
    return blend_out(db, user, blend, granted)


@router.get("/options")
def blends_options(db: DB, user: BlendUser) -> dict[str, Any]:
    """Every choice a client needs to show and change a Blend, with the words for it: types with what they start with,
    modes, rules, roles, switches, and this server's limits."""
    limits = config.settings(db)
    vocabulary = registry.options()
    for kind in vocabulary["types"]:
        kind["defaults"] = config.dump(config.defaults(kind["id"], limits))
        kind["defaults"]["artwork"].pop("inputs_hash", None)
    return {
        **vocabulary,
        "limits": {
            name: getattr(limits, name)
            for name in ("max_participants", "max_tracks", "max_blends_per_person", "manual_cooldown_minutes",
                         "min_interval_hours", "allow_links", "invitation_max_days", "guests_enabled",
                         "guests_per_blend", "guest_max_days", "external_discovery", "advanced_analysis")
        },
        "timezone": zone_name(db, user),
        "can_create": user.has_permission(access.PERMISSION),
    }  # fmt: skip


@router.get("/preferences")
def blends_preferences(db: DB, user: BlendUser) -> dict[str, Any]:
    """Your Blend preferences: whether you can be invited, what the dialog starts with when you join, notifications."""
    return preferences.get(db, user).model_dump(mode="json")


@router.put("/preferences")
def blends_preferences_update(body: BlendPreferencesIn, db: DB, user: BlendUser) -> dict[str, Any]:
    """Change some of them. No Blend you're in changes: each keeps the choices you made when you joined."""
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    return preferences.update(db, user, changes).model_dump(mode="json")


@router.get("/administration")
def blends_administration(
    db: DB, admin: BlendAdmin, limit: Limit = DEFAULT, cursor: Cursor = None
) -> dict[str, Any]:
    """Every Blend of the server: its name, owner, size and dates. Nothing in it, and nothing about what people share."""
    rows = service.administration(db, limit=limit, before=time_cursor(cursor))
    return {"items": [out(asdict(r)) for r in rows], "next_cursor": next_time_cursor(rows, limit)}


@router.delete("/administration/{blend_id}", status_code=204)
def blends_administration_delete(blend_id: uuid.UUID, db: DB, admin: BlendAdmin) -> Response:
    """Delete a Blend as the server's administrator."""
    blend = service.get_any(db, blend_id)
    audit.record(db, "blend.delete", actor=admin, target_type="blend", target_id=blend.id,
                 details={"name": blend.name, "administration": True})  # fmt: skip
    service.delete(db, blend, actor=admin)
    return Response(status_code=204)


# --- one Blend ------------------------------------------------------------------------------------------------------


@router.get("/{blend_id}")
def blends_get(blend_id: uuid.UUID, db: DB, user: BlendUser, names: WithNames) -> dict[str, Any]:
    blend, granted = access.get_blend(db, user, blend_id, "view")
    return blend_out(db, user, blend, granted, names=names)


@router.patch("/{blend_id}")
def blends_update(blend_id: uuid.UUID, body: BlendUpdate, db: DB, user: BlendUser) -> dict[str, Any]:
    """Change its name, dates, type and settings (owner, and administrators while the owner lets them; only the owner
    changes what roles may do). New rules make the playlist out of date."""
    blend, granted = access.get_blend(db, user, blend_id, "configure", lock=True)
    changes = body.model_dump(exclude_unset=True, exclude={"expected_version", "settings"})
    for name in (
        "name",
        "type",
        "timezone",
        "allow_guests",
        "paused",
    ):  # null isn't a value for these: no change
        if changes.get(name, ...) is None:
            del changes[name]
    changes |= body.settings or {}
    changed = service.update_settings(
        db, blend, changes, actor=user, granted=granted, expected_version=body.expected_version
    )
    if changed:
        audit.record(db, "blend.update", actor=user, target_type="blend", target_id=blend.id,
                     details={"fields": changed})  # fmt: skip
    db.refresh(blend)
    _, granted = access.get_blend(db, user, blend_id)
    return blend_out(db, user, blend, granted)


@router.delete("/{blend_id}", status_code=204)
def blends_delete(blend_id: uuid.UUID, db: DB, user: BlendUser) -> Response:
    """Delete a Blend with its playlists, votes and history (the owner). Playlists people kept become ordinary ones."""
    blend, _ = access.get_blend(db, user, blend_id, "delete", lock=True)
    audit.record(db, "blend.delete", actor=user, target_type="blend", target_id=blend.id,
                 details={"name": blend.name})  # fmt: skip
    service.delete(db, blend, actor=user)
    return Response(status_code=204)


@router.post("/{blend_id}/archive")
def blends_archive(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """Keep the Blend as it is: nothing refreshes and nobody changes anything until it's restored (the owner)."""
    blend, _ = access.get_blend(db, user, blend_id, "delete", lock=True)
    service.archive(db, blend, actor=user)
    audit.record(db, "blend.archive", actor=user, target_type="blend", target_id=blend.id)
    db.refresh(blend)
    _, granted = access.get_blend(db, user, blend_id)
    return blend_out(db, user, blend, granted)


@router.post("/{blend_id}/restore")
def blends_restore(
    blend_id: uuid.UUID, db: DB, user: BlendUser, body: BlendRestore | None = None
) -> dict[str, Any]:
    """Open an archived or ended Blend again (the owner). One whose end passed gets ``expires_at`` as its new end."""
    blend, _ = access.get_blend(db, user, blend_id, "delete", lock=True)
    service.restore(db, blend, actor=user, expires_at=body.expires_at if body else None)
    audit.record(db, "blend.restore", actor=user, target_type="blend", target_id=blend.id)
    db.refresh(blend)
    _, granted = access.get_blend(db, user, blend_id)
    return blend_out(db, user, blend, granted)


# --- jobs -----------------------------------------------------------------------------------------------------------


@router.get("/{blend_id}/jobs")
def blends_jobs(
    blend_id: uuid.UUID, db: DB, user: BlendUser, limit: int = Query(default=20, ge=1, le=100)
) -> dict[str, list[BlendJobOut]]:
    """What the server is doing or did for this Blend, newest first (work on one participant's data isn't listed)."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    return {"items": [job_out(job, user, granted) for job in jobs.listing(db, blend.id, limit=limit)]}


@router.post("/{blend_id}/jobs/{job_id}/cancel")
def blends_job_cancel(blend_id: uuid.UUID, job_id: uuid.UUID, db: DB, user: BlendUser) -> BlendJobOut:
    """Stop a job: at once when it hasn't started, else at its next step. Whoever started it, or may make playlists."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    job = jobs.visible(db, user, job_id)
    if job.blend_id != blend.id:
        raise NotFound("Job not found.")
    if not job_out(job, user, granted).yours and not granted.generate:
        raise Forbidden(
            "You can't do that in this Blend.", details={"need": "generate", "role": granted.role}
        )
    return job_out(jobs.cancel(db, job), user, granted)
