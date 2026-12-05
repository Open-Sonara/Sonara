"""Sonara Quality (Phase 36), QP: quality profiles (personal with ``quality.use``, shared with ``quality.manage``;
officials read-only, editable as copies), assignments, the effective profile of recordings, your own profile for
display, and a recording's quality status with the fallback decisions on it (``quality.manage``: they change what
Sonara does for everyone).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select

from sonara.api.deps import DB, require
from sonara.models import QualityProfile, QualityProfileAssignment, User
from sonara.schemas.common import Items
from sonara.schemas.quality_profiles import (
    AcceptIn,
    AssignmentIn,
    AssignmentOut,
    CopyIn,
    EffectiveOut,
    ImportIn,
    ImportOut,
    PersonalProfileIn,
    PersonalProfileOut,
    PortableOut,
    PreviewIn,
    PreviewOut,
    ProfileIn,
    ProfileListOut,
    ProfileOut,
    ProfilePatch,
    TargetKind,
    TrackProfileIn,
    TrackQualityOut,
)
from sonara.services.library import browse
from sonara.services.quality import assign, profiles, status

router = APIRouter(tags=["quality"])
QualityUser = Annotated[User, Depends(require("quality.use"))]
QualityManager = Annotated[User, Depends(require("quality.manage"))]


def _profile(db: DB, user: User, profile: QualityProfile) -> ProfileOut:
    return ProfileOut.model_validate(profiles.out(db, user, profile))


def _assignments(db: DB, rows: list[QualityProfileAssignment]) -> list[AssignmentOut]:
    names = assign.target_names(db, rows)
    found = db.execute(select(QualityProfile.id, QualityProfile.name).where(
        QualityProfile.id.in_({r.profile_id for r in rows}))).all() if rows else []  # fmt: skip
    profile_names = {row.id: row.name for row in found}
    return [AssignmentOut(id=r.id, profile_id=r.profile_id, profile_name=profile_names.get(r.profile_id),
                          target_kind=r.target_kind, target_id=r.target_id,
                          target_name=names.get(r.id), priority=r.priority, assigned_by_id=r.assigned_by_id,
                          created_at=r.created_at) for r in rows]  # fmt: skip


@router.get("/quality/profiles", response_model=ProfileListOut)
def quality_profiles(db: DB, user: QualityUser) -> ProfileListOut:
    """Officials, system profiles and your personal ones (officials first), with what the editor offers."""
    rows = profiles.visible(db, user)
    used = profiles.usage(db, [p.id for p in rows])
    return ProfileListOut.model_validate({
        "items": [profiles.out(db, user, p, used_by=used.get(p.id, 0)) for p in rows],
        "personal_profile_id": profiles.personal_id(db, user),
        "default_settings": profiles.default_settings(db),
        "options": profiles.options(db, user),
    })  # fmt: skip


@router.post("/quality/profiles", response_model=ProfileOut, status_code=201)
def quality_profile_create(body: ProfileIn, db: DB, user: QualityUser) -> ProfileOut:
    """A new profile (``scope`` "system" needs ``quality.manage``)."""
    return _profile(db, user, profiles.create(db, user, name=body.name, settings=body.settings, scope=body.scope,
                                              description=body.description))  # fmt: skip


@router.post("/quality/profiles/import", response_model=ImportOut, status_code=201)
def quality_profile_import(body: ImportIn, db: DB, user: QualityUser) -> ImportOut:
    """A personal profile from a portable one (marked for review; monitoring off)."""
    profile, review = profiles.import_portable(db, user, body.content, origin="import", name=body.name)
    return ImportOut.model_validate({"profile": profiles.out(db, user, profile), "review": review})


@router.post("/quality/profiles/preview", response_model=PreviewOut)
def quality_profile_preview(body: PreviewIn, db: DB, user: QualityUser) -> PreviewOut:
    """How the library would classify under these settings (counts over a sample; not assessable counted apart)."""
    return PreviewOut.model_validate(profiles.preview(db, user, body.settings, sample=body.sample))


@router.get("/quality/profiles/{profile_id}", response_model=ProfileOut)
def quality_profile(profile_id: uuid.UUID, db: DB, user: QualityUser) -> ProfileOut:
    profiles.ensure_official(db)
    return _profile(db, user, profiles.get(db, user, profile_id))


@router.patch("/quality/profiles/{profile_id}", response_model=ProfileOut)
def quality_profile_update(
    profile_id: uuid.UUID, body: ProfilePatch, db: DB, user: QualityUser
) -> ProfileOut:
    """Change a profile (officials are read-only; ``version`` bumps; a system profile needs ``quality.manage``)."""
    profile = profiles.update(db, user, profiles.get(db, user, profile_id), name=body.name,
                              description=body.description, settings=body.settings)  # fmt: skip
    return _profile(db, user, profile)


@router.delete("/quality/profiles/{profile_id}", status_code=204)
def quality_profile_delete(profile_id: uuid.UUID, db: DB, user: QualityUser) -> Response:
    profiles.delete(db, user, profiles.get(db, user, profile_id))
    return Response(status_code=204)


@router.post("/quality/profiles/{profile_id}/copy", response_model=ProfileOut, status_code=201)
def quality_profile_copy(profile_id: uuid.UUID, body: CopyIn, db: DB, user: QualityUser) -> ProfileOut:
    """An editable copy (``scope`` "system" needs ``quality.manage``)."""
    copied = profiles.copy(db, user, profiles.get(db, user, profile_id), name=body.name, scope=body.scope)
    return _profile(db, user, copied)


@router.post("/quality/profiles/{profile_id}/review", response_model=ProfileOut)
def quality_profile_review(profile_id: uuid.UUID, db: DB, user: QualityUser) -> ProfileOut:
    """Mark an imported or template profile reviewed (it can be used and assigned then)."""
    return _profile(db, user, profiles.review(db, user, profiles.get(db, user, profile_id)))


@router.get("/quality/profiles/{profile_id}/export", response_model=PortableOut)
def quality_profile_export(profile_id: uuid.UUID, db: DB, user: QualityUser) -> PortableOut:
    """The portable form (template kind ``quality_profile``'s content; ids stripped)."""
    return PortableOut.model_validate(profiles.export_portable(profiles.get(db, user, profile_id)))


@router.get("/quality/personal-profile", response_model=PersonalProfileOut)
def quality_personal_profile(db: DB, user: QualityUser) -> PersonalProfileOut:
    """The profile your own view of compliance uses (None: the shared one)."""
    own = profiles.personal(db, user)
    return PersonalProfileOut(profile=_profile(db, user, own) if own is not None else None)


@router.put("/quality/personal-profile", response_model=PersonalProfileOut)
def quality_personal_profile_set(body: PersonalProfileIn, db: DB, user: QualityUser) -> PersonalProfileOut:
    """Choose the profile your own view of compliance uses (it never changes shared files); null clears it."""
    own = profiles.set_personal(db, user, body.profile_id)
    return PersonalProfileOut(profile=_profile(db, user, own) if own is not None else None)


@router.get("/quality/assignments", response_model=Items[AssignmentOut])
def quality_assignments(db: DB, user: QualityUser, target_kind: TargetKind | None = None,
                        target_id: uuid.UUID | None = None,
                        profile_id: uuid.UUID | None = None) -> Items[AssignmentOut]:  # fmt: skip
    rows = assign.list_assignments(db, target_kind=target_kind, target_id=target_id, profile_id=profile_id)
    return Items(items=_assignments(db, rows))


@router.put("/quality/assignments", response_model=AssignmentOut | None)
def quality_assignment_set(body: AssignmentIn, db: DB, user: QualityManager) -> AssignmentOut | None:
    """Assign a shared profile to the server, a library folder, a genre, an artist, an album, a track or a
    collection (null ``profile_id`` removes it; the answer is null then)."""
    row = assign.assign(db, user, body.profile_id, body.target_kind, body.target_id, priority=body.priority)
    return _assignments(db, [row])[0] if row is not None else None


@router.delete("/quality/assignments/{assignment_id}", status_code=204)
def quality_assignment_delete(assignment_id: uuid.UUID, db: DB, user: QualityManager) -> Response:
    assign.unassign(db, user, assignment_id)
    return Response(status_code=204)


@router.get("/quality/effective", response_model=dict[str, EffectiveOut])
def quality_effective(db: DB, user: QualityUser,
                      track_id: list[uuid.UUID] = Query(min_length=1, max_length=200)) -> dict[str, EffectiveOut]:  # fmt: skip
    """The effective profile of each recording and where it comes from (your own profile when you chose one;
    ``{track id: {profile_id, name, version, source, shared, limited}}``)."""
    found = profiles.effective(db, track_id, user=user)
    return {str(k): EffectiveOut(profile_id=e.profile_id, name=e.name, version=e.version, source=e.source,
                                 shared=e.shared, limited=list(e.limited)) for k, e in found.items()}  # fmt: skip


@router.get("/tracks/{track_id}/quality", response_model=TrackQualityOut)
def track_quality(track_id: uuid.UUID, db: DB, user: QualityUser) -> TrackQualityOut:
    """The recording's quality status under its shared profile (and under your own, when you chose one)."""
    return TrackQualityOut.model_validate(status.view(db, user, track_id))


@router.put("/tracks/{track_id}/quality/profile", response_model=TrackQualityOut)
def track_quality_profile(
    track_id: uuid.UUID, body: TrackProfileIn, db: DB, user: QualityManager
) -> TrackQualityOut:
    """Assign a shared profile to this recording (null removes its own assignment); answers its new status."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    assign.assign(db, user, body.profile_id, "track", track_id)
    status.refresh(db, [track_id])
    return TrackQualityOut.model_validate(status.view(db, user, track_id))


@router.post("/tracks/{track_id}/quality/accept-fallback", response_model=TrackQualityOut)
def track_quality_accept_fallback(
    track_id: uuid.UUID, body: AcceptIn, db: DB, user: QualityUser
) -> TrackQualityOut:
    """Accept the current asset permanently (no more upgrade searches), or undo that. Needs ``quality.manage``."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    status.accept_permanently(db, user, track_id, accepted=body.permanent)
    return TrackQualityOut.model_validate(status.view(db, user, track_id))


@router.post("/tracks/{track_id}/quality/approve-fallback", response_model=TrackQualityOut)
def track_quality_approve_fallback(track_id: uuid.UUID, db: DB, user: QualityUser) -> TrackQualityOut:
    """Approve a temporary fallback (ask-before-fallback profiles; it stays monitored). Needs ``quality.manage``."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    status.approve_temporary(db, user, track_id)
    return TrackQualityOut.model_validate(status.view(db, user, track_id))
