"""Duplicate tracks: groups found by identifiers and fingerprints, and their resolution."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field

from sonara.api.deps import DB, ClientIP, require
from sonara.api.v1._tracks import track_outs
from sonara.core.sql import in_values
from sonara.models import AudioFile, DuplicateBackup, DuplicateGroup, User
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
    duplicate_class: str | None = Field(
        default=None,
        description="identical_files | re_encode | quality_variant | mastering | modified_performance | "
        "independent_performance | other_version | different_recording | similar_metadata (null: found before "
        "classes existed).",
    )
    status: str
    resolution: str | None
    confidence: float
    suggested_keep_track_id: uuid.UUID
    members: list[MemberOut]
    warnings: list[str] = Field(
        default_factory=list,
        description="Why these recordings shouldn't be merged without a look (different confirmed version types, "
        "confirmed recordings of different songs). Automatic merges skip such groups.",
    )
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
        default=False,
        description="Move the other files of writable libraries to the duplicates backup folder (restorable).",
    )


class ResolveOut(Schema):
    group: GroupOut
    kept_track_id: uuid.UUID | None = None
    merged: int = 0
    warnings: list[str] = Field(
        default_factory=list, description="What stood against merging (merged anyway)."
    )
    dropped_links: int = Field(
        default=0,
        description="Confirmed or hand-made relationships the merge couldn't carry over (they'd have linked the "
        "kept track to itself or made a derivation loop); listed in the merge's review row.",
    )
    files_moved_to_trash: int = Field(default=0, description="Files moved to the backup folder.")
    files_left_in_place: int = 0
    backup_problem: str | None = Field(
        default=None, description="Why no file could be moved (the backup folder is unusable), if so."
    )


class BackupOut(Schema):
    id: uuid.UUID
    group_id: uuid.UUID | None
    track_id: uuid.UUID | None
    library_root_id: uuid.UUID | None
    root_name: str
    relative_path: str
    backup_path: str
    title: str
    artist: str
    size_bytes: int | None
    status: str
    automatic: bool
    created_at: UTCDateTime
    restored_at: UTCDateTime | None
    restored_path: str | None

    @classmethod
    def from_row(cls, row: DuplicateBackup) -> BackupOut:
        return cls(id=row.id, group_id=row.group_id, track_id=row.track_id, library_root_id=row.library_root_id,
                   root_name=row.root_name, relative_path=row.relative_path, backup_path=row.backup_path,
                   title=row.title, artist=row.artist, size_bytes=row.size_bytes, status=row.status,
                   automatic=row.moved_by_id is None, created_at=row.created_at, restored_at=row.restored_at,
                   restored_path=row.restored_path)  # fmt: skip


class BackupsOut(Schema):
    items: list[BackupOut]
    total: int
    folder: str = Field(description="Where merges move the other copies now.")
    folder_problem: str | None = Field(description="Why that folder can't be used, if so.")


def _groups_out(db: DB, user: User, groups: list[DuplicateGroup]) -> list[GroupOut]:
    """Groups as the page shows them, read together: members, tracks, file counts and qualities in a few queries for
    the whole page (one set per group made the page slow)."""
    from sqlalchemy import func, select

    by_group = duplicates.members_of(db, [g.id for g in groups])
    tracks = list({t.id: t for rows in by_group.values() for _, t in rows}.values())
    ids = [t.id for t in tracks]
    outs = {o.id: o for o in track_outs(db, user, tracks)}
    files = dict(
        db.execute(
            select(AudioFile.track_id, func.count()).where(in_values(AudioFile.track_id, ids)).group_by(AudioFile.track_id)
        ).all()
    ) if ids else {}  # fmt: skip
    infos = duplicates.qualities(db, ids)
    from sonara.services.versions import merging

    open_groups = {
        g.id: [t.id for _, t in by_group.get(g.id, [])] for g in groups if g.status == "open" and g.tier < 4
    }
    warnings = merging.conflicts_for(db, open_groups)
    result = []
    for group in groups:
        rows = by_group.get(group.id, [])
        members = [t.id for _, t in rows]
        result.append(GroupOut(
            id=group.id, kind=group.kind, tier=group.tier, duplicate_class=group.duplicate_class, status=group.status,
            resolution=group.resolution, confidence=group.confidence, warnings=warnings.get(group.id, []),
            suggested_keep_track_id=duplicates.best_of(infos, members) if members else group.id,
            members=[MemberOut(track=outs[t.id], reasons=list(m.reasons or []), similarity=m.similarity,
                               file_count=int(files.get(t.id, 0))) for m, t in rows if t.id in outs],
            created_at=group.created_at, resolved_at=group.resolved_at,
        ))  # fmt: skip
    return result


def _group_out(db: DB, user: User, group: DuplicateGroup) -> GroupOut:
    return _groups_out(db, user, [group])[0]


class BulkResolveIn(Schema):
    group_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    action: Literal["keep_suggested", "keep_both"]
    remove_files: bool = Field(
        default=False,
        description="Move the other files of writable libraries to the duplicates backup folder.",
    )


class BulkResolveOut(Schema):
    resolved: int
    skipped: int = Field(
        description="Already resolved, gone, related versions (they can't be merged), or (keeping suggested copies) "
        "groups with a warning, which are merged one by one."
    )
    merged: int
    files_moved_to_trash: int
    files_left_in_place: int
    backup_problem: str | None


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
    return GroupsOut(items=_groups_out(db, user, groups), total=total,
                     tiers=duplicates.tier_counts(db, status=status_filter))  # fmt: skip


@router.post("/resolve", response_model=BulkResolveOut)
def resolve_many(body: BulkResolveIn, db: DB, user: Manager, ip: ClientIP) -> BulkResolveOut:
    """Resolve several groups at once: keep each group's suggested (best-quality) track, or keep both."""
    summary = duplicates.resolve_many(
        db, user, body.group_ids, action=body.action, remove_files=body.remove_files
    )
    audit.record(db, "duplicates.resolve_many", actor=user, target_type="duplicate_group", ip_address=ip,
                 details={"action": body.action, **{k: str(v) for k, v in summary.items()}})  # fmt: skip
    return BulkResolveOut.model_validate(summary)


@router.post("/scan", status_code=status.HTTP_202_ACCEPTED)
def scan(db: DB, _: Manager) -> dict[str, bool]:
    dispatch.enqueue_after_commit(db, "library.duplicates", queue="default")
    return {"queued": True}


@router.get("/backups", response_model=BackupsOut)
def list_backups(
    db: DB,
    _: Manager,
    status_filter: Annotated[Literal["backed_up", "restored"] | None, Query(alias="status")] = "backed_up",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> BackupsOut:
    """Copies merges moved out of their library, newest first, and the backup folder in use."""
    rows, total = duplicates.list_backups(db, status=status_filter, limit=limit, offset=offset)
    folder = duplicates.backup_base(duplicates.settings(db))
    return BackupsOut(items=[BackupOut.from_row(r) for r in rows], total=total, folder=str(folder),
                      folder_problem=duplicates.backup_folder_problem(db, str(folder)))  # fmt: skip


@router.post("/backups/{backup_id}/restore", response_model=BackupOut)
def restore_backup(backup_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> BackupOut:
    """Put a backed-up copy back in its library (its place, or "name (2)" if taken); the library is scanned."""
    backup = duplicates.restore(db, user, duplicates.get_backup(db, backup_id))
    audit.record(db, "duplicates.restore", actor=user, target_type="duplicate_backup", target_id=backup.id,
                 ip_address=ip, details={"path": backup.restored_path or ""})  # fmt: skip
    return BackupOut.from_row(backup)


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
        warnings=[str(w) for w in summary.get("warnings") or []],  # type: ignore[attr-defined]
        dropped_links=int(str(summary.get("dropped_links") or 0)),
        files_moved_to_trash=int(str(summary["files_moved_to_trash"])),
        files_left_in_place=int(str(summary["files_left_in_place"])),
        backup_problem=str(summary["backup_problem"]) if summary.get("backup_problem") else None,
    )
