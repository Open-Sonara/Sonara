"""Version types from modules (Phase 33): the manifest's ``version_types`` and ``versions:write``.

A module with the ``versions:write`` permission can

* register its own version types (the manifest's ``version_types``: slug, name, description, category, same
  performance, keywords). They exist while the module is enabled and the permission granted, and detection finds them
  in titles by their keywords like an administrator's custom types;
* suggest version types for tracks (``PUT /tracks/{id}/version-types/module``): any active type, its own or Sonara's.
  Each suggestion is kept as the module's source on the assignment (origin ``module``), with its confidence and
  evidence; a module replaces only what it said itself, and a person's decision always wins.

Lifecycle
    Switched off, no longer granted ``versions:write`` or no longer declaring a type: the type stays with its
    assignments (people's decisions and smart playlist rules keep working) but is marked inactive: it isn't offered
    in pickers, browsed or detected, and the module can't assign it. Switched on again, it's active again. Removed
    without its data: the same (an administrator may then delete the type). Removed with its data: its types go (their
    assignments with them; the recordings stay) and its suggestions on other types are withdrawn.

A slug that's already used by a built-in type, an administrator's type or another module's type isn't taken over:
the module's type is skipped and the module log says so.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.models import (
    Module,
    ModulePermission,
    RecordingVersionAssignment,
    RecordingVersionType,
    Track,
    User,
)
from sonara.services.versions import detect

PERMISSION = "versions:write"


def _granted(db: Session, module_id: str) -> bool:
    status = db.scalar(select(ModulePermission.status).where(ModulePermission.module_id == module_id,
                                                             ModulePermission.permission == PERMISSION))  # fmt: skip
    return status == "granted"


def usable(db: Session, module: Module | None) -> bool:
    return module is not None and module.status == "enabled" and _granted(db, module.id)


def declared(module: Module | None) -> list[dict[str, Any]]:
    """The manifest's ``version_types`` entries (validated when the manifest was registered)."""
    if module is None:
        return []
    return [
        t for t in (module.manifest or {}).get("version_types") or [] if isinstance(t, dict) and t.get("slug")
    ]


def sync(db: Session, module_id: str) -> list[str]:
    """Apply a module's state to its version types (called by the module lifecycle). Returns problems for the log."""
    module = db.get(Module, module_id)
    on = usable(db, module)
    wanted = {t["slug"]: t for t in declared(module)} if on else {}
    problems: list[str] = []
    rows = {
        r.slug: r
        for r in db.scalars(select(RecordingVersionType).where(RecordingVersionType.module_id == module_id))
    }
    added_keywords: list[str] = []
    for slug, spec in wanted.items():
        row = rows.get(slug) or db.get(RecordingVersionType, slug)
        if row is not None and row.module_id != module_id:
            problems.append(
                f"The version type “{slug}” already exists in Sonara, so the module's type wasn't added."
            )
            continue
        keywords = detect.clean_keywords(spec.get("keywords") or [])
        if row is None:
            row = RecordingVersionType(slug=slug, builtin=False, position=900, module_id=module_id)
            db.add(row)
            added_keywords += keywords
        elif not row.active:
            added_keywords += keywords
        else:
            added_keywords += [
                k for k in keywords if k.casefold() not in {x.casefold() for x in row.keywords}
            ]
        row.name = str(spec.get("name") or slug)[:60]
        row.description = spec.get("description") or None
        row.category = str(spec.get("category") or "other")
        row.same_performance = bool(spec.get("same_performance"))
        row.keywords = keywords
        row.active = True
    for slug, row in rows.items():
        if slug not in wanted:
            row.active = False  # kept with its assignments; hidden until the module can be used again
    db.flush()
    if added_keywords:
        from sonara.services.versions import service

        service._redetect_keywords(db, added_keywords)
    return problems


def remove(db: Session, module_id: str) -> dict[str, int]:
    """Remove a module's version types (with their assignments) and its suggestions on other types ("Remove module
    data"). Recordings stay."""
    from sonara.services.versions import service

    types = list(
        db.scalars(select(RecordingVersionType.slug).where(RecordingVersionType.module_id == module_id))
    )
    assignments = 0
    if types:
        assignments = len(list(db.scalars(select(RecordingVersionAssignment.track_id).where(
            RecordingVersionAssignment.version_slug.in_(types)))))  # fmt: skip
        db.execute(delete(RecordingVersionType).where(RecordingVersionType.module_id == module_id))
    cfg = service.config(db)
    withdrawn = 0
    rows = list(db.scalars(select(RecordingVersionAssignment).where(
        RecordingVersionAssignment.sources.contains([{"origin": "module", "module_id": module_id}]))))  # fmt: skip
    for row in rows:
        service.apply_sources(db, row.track_id, row.version_slug, [], cfg=cfg, row=row, lookup=False,
                              replaces=lambda e: e.get("origin") == "module" and e.get("module_id") == module_id)  # fmt: skip
        withdrawn += 1
    db.flush()
    return {
        "version_types": len(types),
        "version_type_assignments": assignments,
        "version_suggestions": withdrawn,
    }


def _module_of(db: Session, user: User) -> Module:
    from sonara.services.modules.service import module_for_service_user

    module = module_for_service_user(db, user.id)
    if module is None or not usable(db, module):
        raise Forbidden("Only modules granted versions:write can suggest version types.")
    return module


def assign(
    db: Session, user: User, track_id: uuid.UUID, items: list[dict[str, Any]]
) -> list[RecordingVersionAssignment]:
    """The calling module's version types for a track, replacing what it said before. Each becomes the module's
    source on the assignment: confirmed from ``type_auto_confirm`` like detection, a suggestion below it. People's
    decisions (and rejections) are kept."""
    from sonara.services.versions import service

    module = _module_of(db, user)
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    known = service.types_map(db)
    for n, item in enumerate(items):
        kind = known.get(str(item.get("slug")))
        if kind is None or not kind.active:
            raise ValidationFailed({f"types.{n}.slug": ["not an active version type"]})
    cfg = service.config(db)
    mine = {str(i["slug"]): service._entry("module", float(i["confidence"]), i.get("evidence") or f"Suggested by {module.name}",
                                           module.id) for i in items}  # fmt: skip
    current = set(db.scalars(select(RecordingVersionAssignment.version_slug).where(
        RecordingVersionAssignment.track_id == track.id,
        RecordingVersionAssignment.sources.contains([{"origin": "module", "module_id": module.id}]))))  # fmt: skip
    for slug in set(mine) | current:
        service.apply_sources(db, track.id, slug, [mine[slug]] if slug in mine else [], cfg=cfg,
                              replaces=lambda e: e.get("origin") == "module" and e.get("module_id") == module.id)  # fmt: skip
    track.versions_checked_at = None  # relationships follow the new types on the next pass
    service._touch(db, track.id)
    db.flush()
    return list(db.scalars(select(RecordingVersionAssignment).where(RecordingVersionAssignment.track_id == track.id)
                           .order_by(RecordingVersionAssignment.status, RecordingVersionAssignment.version_slug)))  # fmt: skip


def withdraw(db: Session, user: User, track_id: uuid.UUID) -> None:
    """Withdraw everything the calling module said about a track's version types."""
    assign(db, user, track_id, [])
