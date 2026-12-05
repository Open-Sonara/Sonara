"""Sonara Collections (Phase 35), profiles (B2): reusable monitoring profiles (``/api/v1/collection-profiles``).
System profiles need ``collections.manage`` to change (checked by the service); official ones are read-only."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status

from sonara.api.deps import DB, require
from sonara.models import CollectionProfile, User
from sonara.schemas.collections import PortableIn, ProfileApplyIn, ProfileIn, ProfilePatch
from sonara.schemas.watch import WatchProfileCopyIn
from sonara.services.collections import profiles

router = APIRouter(prefix="/collection-profiles", tags=["collections"])
Member = Annotated[User, Depends(require("collections.use"))]


def _full(db: DB, user: User, profile: CollectionProfile) -> dict[str, Any]:
    return profiles.get(db, user, profile.id)


@router.get("")
def profiles_list(db: DB, user: Member) -> dict[str, Any]:
    return {"items": profiles.list_profiles(db, user)}


@router.get("/options")
def profiles_options(db: DB, user: Member) -> dict[str, Any]:
    """What the profile editor offers (modes, release types, exclusion presets and fields, events) and the
    server's limits."""
    return profiles.options(db, user)


@router.get("/effective")
def profiles_effective(db: DB, user: Member, follow_id: uuid.UUID | None = None, target_id: uuid.UUID | None = None,
                       collection_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Sonara Watch (Phase 37, WP): the effective monitoring settings of one of your follows, targets or
    collections, each with where it comes from (target, follow, profile, your default, library, server) and the
    administrator limits that applied."""
    from sonara.services.watch import profiles as watch_profiles

    return watch_profiles.explain(
        db, user, follow_id=follow_id, target_id=target_id, collection_id=collection_id
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def profiles_create(body: ProfileIn, db: DB, user: Member) -> dict[str, Any]:
    return _full(db, user, profiles.create(db, user, body.model_dump()))


@router.post("/import", status_code=status.HTTP_201_CREATED)
def profiles_import(body: PortableIn, db: DB, user: Member) -> dict[str, Any]:
    """Import a portable profile (automatic acquisition off, marked for review)."""
    profile, review = profiles.import_portable(db, user, body.content, origin="import", name=body.name)
    return {"profile": _full(db, user, profile), "review": review}


@router.get("/{profile_id}")
def profiles_get(profile_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    return profiles.get(db, user, profile_id)


@router.post("/{profile_id}/copy", status_code=status.HTTP_201_CREATED)
def profiles_copy(profile_id: uuid.UUID, body: WatchProfileCopyIn, db: DB, user: Member) -> dict[str, Any]:
    """Sonara Watch (Phase 37, WP): your own copy of a profile you can see (official ones included), to edit."""
    from sonara.services.watch import profiles as watch_profiles

    return _full(db, user, watch_profiles.copy(db, user, profile_id, name=body.name))


@router.patch("/{profile_id}")
def profiles_update(profile_id: uuid.UUID, body: ProfilePatch, db: DB, user: Member) -> dict[str, Any]:
    return _full(db, user, profiles.update(db, user, profile_id, body.model_dump(exclude_unset=True)))


@router.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
def profiles_delete(profile_id: uuid.UUID, db: DB, user: Member) -> Response:
    profiles.delete(db, user, profile_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{profile_id}/export")
def profiles_export(profile_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    return profiles.export_portable(db, user, profile_id)


@router.post("/{profile_id}/apply")
def profiles_apply(profile_id: uuid.UUID, body: ProfileApplyIn, db: DB, user: Member) -> dict[str, Any]:
    return profiles.apply(db, user, profile_id, body.model_dump(mode="json"))
