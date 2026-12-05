"""Sonara Quality (Phase 36), QP: quality profiles (personal with ``quality.use``, shared with ``quality.manage``;
officials read-only), assignments, the effective profile of recordings and a recording's quality status with the
fallback decisions on it. Parts that aren't built yet answer ``501 not_supported``.
"""

from __future__ import annotations

import dataclasses
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.models import User
from sonara.schemas.common import Schema
from sonara.services.quality import assign, profiles, status

router = APIRouter(tags=["quality"])
QualityUser = Annotated[User, Depends(require("quality.use"))]
QualityManager = Annotated[User, Depends(require("quality.manage"))]
TargetKind = Literal["server", "library_root", "genre", "artist", "album", "track", "collection"]


class ProfileIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    scope: Literal["personal", "system"] = "personal"
    settings: dict[str, Any]


class ProfilePatch(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    settings: dict[str, Any] | None = None


class CopyIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    scope: Literal["personal", "system"] = "personal"


class ImportIn(Schema):
    content: dict[str, Any]
    name: str | None = Field(default=None, min_length=1, max_length=100)


class PreviewIn(Schema):
    settings: dict[str, Any]


class AssignmentIn(Schema):
    target_kind: TargetKind
    target_id: uuid.UUID | None = None
    profile_id: uuid.UUID | None  # null removes the target's assignment
    priority: int = Field(default=0, ge=-100, le=100)


class TrackProfileIn(Schema):
    profile_id: uuid.UUID | None  # null removes the track's own assignment


class AcceptIn(Schema):
    permanent: bool = True  # false undoes a permanent acceptance


@router.get("/quality/profiles")
def quality_profiles(db: DB, user: QualityUser) -> Any:
    """QP: officials, system profiles and your personal ones."""
    return profiles.visible(db, user)


@router.post("/quality/profiles", status_code=201)
def quality_profile_create(body: ProfileIn, db: DB, user: QualityUser) -> Any:
    """QP: a new profile (``scope`` "system" needs ``quality.manage``)."""
    return profiles.create(db, user, name=body.name, settings=body.settings, scope=body.scope,
                           description=body.description)  # fmt: skip


@router.post("/quality/profiles/import", status_code=201)
def quality_profile_import(body: ImportIn, db: DB, user: QualityUser) -> Any:
    """QP: a personal profile from a portable one (marked for review)."""
    return profiles.import_portable(db, user, body.content, origin="import", name=body.name)


@router.post("/quality/profiles/preview")
def quality_profile_preview(body: PreviewIn, db: DB, user: QualityUser) -> Any:
    """QP: how the library would classify under these settings (counts; not assessable counted apart)."""
    return profiles.preview(db, user, body.settings)


@router.get("/quality/profiles/{profile_id}")
def quality_profile(profile_id: uuid.UUID, db: DB, user: QualityUser) -> Any:
    return profiles.get(db, user, profile_id)


@router.patch("/quality/profiles/{profile_id}")
def quality_profile_update(profile_id: uuid.UUID, body: ProfilePatch, db: DB, user: QualityUser) -> Any:
    """QP: change a profile (officials are read-only; ``version`` bumps)."""
    return profiles.update(db, user, profiles.get(db, user, profile_id), name=body.name,
                           description=body.description, settings=body.settings)  # fmt: skip


@router.delete("/quality/profiles/{profile_id}", status_code=204)
def quality_profile_delete(profile_id: uuid.UUID, db: DB, user: QualityUser) -> Response:
    profiles.delete(db, user, profiles.get(db, user, profile_id))
    return Response(status_code=204)


@router.post("/quality/profiles/{profile_id}/copy", status_code=201)
def quality_profile_copy(profile_id: uuid.UUID, body: CopyIn, db: DB, user: QualityUser) -> Any:
    return profiles.copy(db, user, profiles.get(db, user, profile_id), name=body.name, scope=body.scope)


@router.post("/quality/profiles/{profile_id}/review")
def quality_profile_review(profile_id: uuid.UUID, db: DB, user: QualityUser) -> Any:
    """QP: mark an imported or template profile reviewed."""
    return profiles.review(db, user, profiles.get(db, user, profile_id))


@router.get("/quality/profiles/{profile_id}/export")
def quality_profile_export(profile_id: uuid.UUID, db: DB, user: QualityUser) -> Any:
    """QP: the portable form (template kind ``quality_profile``'s content)."""
    return profiles.export_portable(profiles.get(db, user, profile_id))


@router.get("/quality/assignments")
def quality_assignments(db: DB, user: QualityUser, target_kind: TargetKind | None = None,
                        target_id: uuid.UUID | None = None, profile_id: uuid.UUID | None = None) -> Any:  # fmt: skip
    return assign.list_assignments(db, target_kind=target_kind, target_id=target_id, profile_id=profile_id)


@router.put("/quality/assignments")
def quality_assignment_set(body: AssignmentIn, db: DB, user: QualityManager) -> Any:
    """QP: assign a profile to the server, a library folder, a genre, an artist, an album, a track or a collection
    (null ``profile_id`` removes it)."""
    return assign.assign(db, user, body.profile_id, body.target_kind, body.target_id, priority=body.priority)


@router.delete("/quality/assignments/{assignment_id}", status_code=204)
def quality_assignment_delete(assignment_id: uuid.UUID, db: DB, user: QualityManager) -> Response:
    assign.unassign(db, user, assignment_id)
    return Response(status_code=204)


@router.get("/quality/effective")
def quality_effective(db: DB, user: QualityUser,
                      track_id: list[uuid.UUID] = Query(min_length=1, max_length=200)) -> dict[str, Any]:  # fmt: skip
    """QP: the effective profile of each recording and where it comes from (``{track id: {profile_id, name,
    version, source, shared, limited}}``; the settings document is left out)."""
    found = profiles.effective(db, track_id, user=user)
    return {
        str(k): {f: v for f, v in dataclasses.asdict(e).items() if f != "settings"} for k, e in found.items()
    }


@router.get("/tracks/{track_id}/quality")
def track_quality(track_id: uuid.UUID, db: DB, user: QualityUser) -> Any:
    """QP: the recording's quality status and effective profile."""
    return status.view(db, user, track_id)


@router.put("/tracks/{track_id}/quality/profile")
def track_quality_profile(track_id: uuid.UUID, body: TrackProfileIn, db: DB, user: QualityManager) -> Any:
    """QP: assign a profile to this recording (null removes its own assignment)."""
    return assign.assign(db, user, body.profile_id, "track", track_id)


@router.post("/tracks/{track_id}/quality/accept-fallback")
def track_quality_accept_fallback(track_id: uuid.UUID, body: AcceptIn, db: DB, user: QualityUser) -> Any:
    """QP: accept the current asset permanently (no more upgrade searches), or undo that."""
    return status.accept_permanently(db, user, track_id, accepted=body.permanent)


@router.post("/tracks/{track_id}/quality/approve-fallback")
def track_quality_approve_fallback(track_id: uuid.UUID, db: DB, user: QualityUser) -> Any:
    """QP: approve a temporary fallback (it stays monitored)."""
    return status.approve_temporary(db, user, track_id)
