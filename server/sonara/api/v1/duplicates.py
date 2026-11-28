"""Duplicate tracks: groups found by identifiers and fingerprints, and their resolution."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field

from sonara.api.deps import DB, ClientIP, require
from sonara.api.v1._tracks import track_outs
from sonara.core.sql import in_values
from sonara.models import AudioFile, DuplicateGroup, User
from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.library import TrackOut
from sonara.services import audit
from sonara.services.library import duplicates
from sonara.worker import dispatch

router = APIRouter(prefix="/library/duplicates", tags=["library"])
Manager = Annotated[User, Depends(require("library.manage"))]


class MemberOut(Schema):
    track: TrackOut
    reasons: list[str]
    similarity: float | None
    file_count: int


class GroupOut(Schema):
    id: uuid.UUID
    kind: str
    tier: int
    status: str
    resolution: str | None
    confidence: float
    suggested_keep_track_id: uuid.UUID
    members: list[MemberOut]
    created_at: UTCDateTime
    resolved_at: UTCDateTime | None


class GroupsOut(Schema):
    items: list[GroupOut]
    total: int
    tiers: dict[str, int] = Field(description="Groups per tier (1-4) with the requested status.")


class ResolveIn(Schema):
    action: Literal["keep_both", "merge"]
    keep_track_id: uuid.UUID | None = None
    remove_files: bool = Field(
        default=False, description="Move the other files of writable libraries to the quarantine folder."
    )


class ResolveOut(Schema):
    group: GroupOut
    kept_track_id: uuid.UUID | None = None
    merged: int = 0
    files_moved_to_trash: int = 0
    files_left_in_place: int = 0


def _group_out(db: DB, user: User, group: DuplicateGroup) -> GroupOut:
    from sqlalchemy import func, select

    rows = duplicates.members(db, group)
    ids = [t.id for _, t in rows]
    outs = {o.id: o for o in track_outs(db, user, [t for _, t in rows])}
    files = dict(
        db.execute(
            select(AudioFile.track_id, func.count()).where(in_values(AudioFile.track_id, ids)).group_by(AudioFile.track_id)
        ).all()
    ) if ids else {}  # fmt: skip
    return GroupOut(
        id=group.id, kind=group.kind, tier=group.tier, status=group.status, resolution=group.resolution,
        confidence=group.confidence,
        suggested_keep_track_id=duplicates.best_track(db, ids) if ids else group.id,
        members=[MemberOut(track=outs[t.id], reasons=list(m.reasons or []), similarity=m.similarity,
                           file_count=int(files.get(t.id, 0))) for m, t in rows if t.id in outs],
        created_at=group.created_at, resolved_at=group.resolved_at,
    )  # fmt: skip


@router.get("", response_model=GroupsOut)
def list_groups(
    db: DB,
    user: Manager,
    status_filter: Annotated[Literal["open", "resolved"], Query(alias="status")] = "open",
    tier: Annotated[
        int | None, Query(ge=1, le=4, description="Only this tier; tiers 1-3 when omitted.")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> GroupsOut:
    groups, total = duplicates.list_groups(db, status=status_filter, tier=tier, limit=limit, offset=offset)
    return GroupsOut(items=[_group_out(db, user, g) for g in groups], total=total,
                     tiers=duplicates.tier_counts(db, status=status_filter))  # fmt: skip


@router.post("/scan", status_code=status.HTTP_202_ACCEPTED)
def scan(db: DB, _: Manager) -> dict[str, bool]:
    dispatch.enqueue_after_commit(db, "library.duplicates", queue="default")
    return {"queued": True}


@router.get("/{group_id}", response_model=GroupOut)
def get_group(group_id: uuid.UUID, db: DB, user: Manager) -> GroupOut:
    return _group_out(db, user, duplicates.get_group(db, group_id))


@router.post("/{group_id}/resolve", response_model=ResolveOut)
def resolve(group_id: uuid.UUID, body: ResolveIn, db: DB, user: Manager, ip: ClientIP) -> ResolveOut:
    group = duplicates.get_group(db, group_id)
    if body.action == "keep_both":
        duplicates.keep_both(db, user, group)
        audit.record(db, "duplicates.keep_both", actor=user, target_type="duplicate_group", target_id=group.id,
                     ip_address=ip)  # fmt: skip
        return ResolveOut(group=_group_out(db, user, group))
    summary = duplicates.merge(
        db, user, group, keep_track_id=body.keep_track_id, remove_files=body.remove_files
    )
    audit.record(db, "duplicates.merge", actor=user, target_type="duplicate_group", target_id=group.id, ip_address=ip,
                 details={k: str(v) for k, v in summary.items()})  # fmt: skip
    return ResolveOut(
        group=_group_out(db, user, group),
        kept_track_id=summary["kept_track_id"],
        merged=int(str(summary["merged"])),
        files_moved_to_trash=int(str(summary["files_moved_to_trash"])),
        files_left_in_place=int(str(summary["files_left_in_place"])),
    )
