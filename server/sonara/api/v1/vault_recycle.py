"""Sonara Vault (Phase 40) recycle bin and deletion records — owner: the recycle builder (decisions §12). Routes:
``GET /vault/recycle-bin`` (one's own; library items with ``vault.restore``; everyone's with ``vault.manage``),
``GET /vault/recycle-bin/retention`` (how long entries are kept), ``GET /vault/recycle-bin/{id}``,
``POST /vault/recycle-bin/trash`` (recordings, albums, artists, audio files;
``library.manage``), ``POST /vault/recycle-bin/{id}/restore`` and bulk ``POST /vault/recycle-bin/restore``,
``POST /vault/recycle-bin/{id}/purge/preview``, ``POST /vault/recycle-bin/{id}/purge`` and bulk purge,
``GET /vault/deletion-records`` (``vault.manage``), ``GET /vault/privacy``.

The router refuses demo guests and API keys (``vault_router``); services check permissions and ownership again.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from fastapi import Query, Response, status
from sqlalchemy import select

from sonara.api.deps import DB, ClientIP
from sonara.api.vault_common import (
    DEFAULT,
    Cursor,
    Limit,
    VaultManager,
    VaultUser,
    is_manager,
    job_out,
    next_time_cursor,
    time_cursor,
    vault_router,
)
from sonara.core.errors import BadRequest, NotFound
from sonara.models import User, VaultJob, VaultRecycleBin
from sonara.models.vault import BIN_ENTITIES, BIN_STATES, DELETION_KINDS
from sonara.schemas.vault_recycle import (
    BinBulkPurgeIn,
    BinBulkPurgeOut,
    BinBulkRestoreIn,
    BinBulkRestoreOut,
    BinEntryDetail,
    BinEntryOut,
    BinEntryPage,
    BinPurgeIn,
    BinPurgeOut,
    BinPurgePreviewOut,
    BinRestoreIn,
    BinRestoreOut,
    BinRetentionOut,
    BinTrashIn,
    BinTrashOut,
    DeletionRecordOut,
    DeletionRecordPage,
    PrivacyOut,
)
from sonara.services import audit
from sonara.services.vault import config, deletions, recycle, recycle_purge

router = vault_router()


def _not_told(db: DB, user: User, entry_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """The entries an audit entry by this person doesn't name: their own Blends, or the audit log would say who ran
    one (``recycle.entries_out`` doesn't)."""
    return set(db.scalars(select(VaultRecycleBin.id).where(
        VaultRecycleBin.id.in_(list(entry_ids)), VaultRecycleBin.entity_type == "blend",
        VaultRecycleBin.owner_id == user.id)))  # fmt: skip


def _entries(db: DB, rows: list[Any], user: User) -> list[BinEntryOut]:
    return [BinEntryOut.model_validate(item) for item in recycle.entries_out(db, rows, user)]


@router.get("/recycle-bin")
def recycle_bin(db: DB, user: VaultUser, entity_type: str | None = Query(default=None, max_length=32),
                owner_id: uuid.UUID | None = None, deleted_by_id: uuid.UUID | None = None,
                since: datetime | None = None, until: datetime | None = None,
                state: str | None = Query(default=None, max_length=16), q: str | None = Query(default=None, max_length=200),
                group_id: uuid.UUID | None = None, limit: Limit = DEFAULT, cursor: Cursor = None) -> BinEntryPage:  # fmt: skip
    """Entries newest first: one's own personal things (``vault.use``), library items (``vault.restore``), all
    (``vault.manage``). ``state`` ``open`` (default: in the bin), ``trashed``, ``expired``, ``restored``,
    ``purged`` or ``all``; ``group_id`` lists an album's or artist's recordings."""
    if entity_type is not None and entity_type not in BIN_ENTITIES:
        raise BadRequest("Unknown entity type.", details={"types": list(BIN_ENTITIES)})
    if state is not None and state not in (*BIN_STATES, "open", "all"):
        raise BadRequest("Unknown state.", details={"states": [*BIN_STATES, "open", "all"]})
    rows = recycle.list_entries(db, user, entity_type=entity_type, owner_id=owner_id, deleted_by_id=deleted_by_id,
                                since=since, until=until, state=state, q=q, group_id=group_id, limit=limit,
                                cursor=time_cursor(cursor))  # fmt: skip
    return BinEntryPage(items=_entries(db, rows, user), next_cursor=next_time_cursor(rows, limit))


@router.post("/recycle-bin/trash")
def recycle_bin_trash(body: BinTrashIn, db: DB, user: VaultUser, ip: ClientIP) -> BinTrashOut:
    """Move recordings, albums, artists or audio files to the recycle bin (``library.manage``). ``remove_files``
    moves files of managed, writable libraries to ``.sonara-trash`` (a ``trash`` job for many files or files on
    storage locations); files elsewhere stay where they are and the entry says why."""
    entries = recycle.trash(db, entity_type=body.entity_type, entity_ids=[str(i) for i in body.ids], actor=user,
                            reason=body.reason, remove_files=body.remove_files)  # fmt: skip
    audit.record(db, "vault.bin.trash", actor=user, target_type=body.entity_type, ip_address=ip,
                 details={"count": len(entries), "remove_files": body.remove_files,
                          "entries": [str(e.id) for e in entries[:50]]})  # fmt: skip
    job_id = recycle.moving_job(db)
    job = db.get(VaultJob, job_id) if job_id else None
    return BinTrashOut(entries=_entries(db, entries, user), job=job_out(job) if job is not None else None)


@router.post("/recycle-bin/restore")
def recycle_bin_restore_many(
    body: BinBulkRestoreIn, db: DB, user: VaultUser, ip: ClientIP
) -> BinBulkRestoreOut:
    """Restore several entries; each on its own (one that can't come back leaves the others restored)."""
    results = recycle.restore_many(db, list(body.ids), actor=user, mode=body.mode)
    audit.record(db, "vault.bin.restore", actor=user, target_type="vault_recycle_bin", ip_address=ip,
                 details={"restored": sum(1 for r in results if r["ok"]), "failed": sum(1 for r in results if not r["ok"]),
                          "mode": body.mode})  # fmt: skip
    return BinBulkRestoreOut.model_validate({"results": results})


@router.post("/recycle-bin/purge")
def recycle_bin_purge_many(body: BinBulkPurgeIn, db: DB, user: VaultUser, ip: ClientIP) -> BinBulkPurgeOut:
    """Delete several entries permanently; ``confirm`` is the sum of their previews' ``count``."""
    result = recycle_purge.purge_many(db, list(body.ids), actor=user, confirm=body.confirm)
    hidden = _not_told(db, user, body.ids)
    audit.record(db, "vault.bin.purge", actor=user, target_type="vault_recycle_bin", ip_address=ip,
                 details={"entries": [str(i) for i in body.ids[:50] if i not in hidden], "confirm": body.confirm})  # fmt: skip
    return BinBulkPurgeOut.model_validate(result)


@router.get("/recycle-bin/retention")
def recycle_bin_retention(db: DB, user: VaultUser) -> BinRetentionOut:
    """How many days the recycle bin keeps what's deleted, and whether expiring library items lose their held files:
    the website's delete dialogs say so. Anyone with ``vault.use``."""
    del user
    current = config.settings(db)
    return BinRetentionOut(days=current.recycle_bin_days, purge_files=current.recycle_bin_purge_files)


@router.get("/recycle-bin/{entry_id}")
def recycle_bin_entry(entry_id: uuid.UUID, db: DB, user: VaultUser) -> BinEntryDetail:
    """One entry with its original relationships, its files and (albums, artists) its recordings."""
    return BinEntryDetail.model_validate(recycle.detail(db, user, entry_id))


@router.post("/recycle-bin/{entry_id}/restore")
def recycle_bin_restore(entry_id: uuid.UUID, db: DB, user: VaultUser, ip: ClientIP,
                        body: BinRestoreIn | None = None) -> BinRestoreOut:  # fmt: skip
    """Put an entry back: recordings with their files (moved back; a numbered name when the path was taken),
    entities with their ids. ``409`` with ``details.reason`` ``conflict`` (``copy_possible``: retry with ``mode:
    copy``), ``library_unavailable``, ``missing_reference`` or ``not_restorable``."""
    mode = body.mode if body is not None else "same_ids"
    result = recycle.restore(db, entry_id, actor=user, mode=mode)
    hidden = bool(_not_told(db, user, [entry_id]))
    audit.record(db, "vault.bin.restore", actor=user, target_type="vault_recycle_bin",
                 target_id=None if hidden else entry_id, ip_address=ip,
                 details={"mode": mode} if hidden else {"mode": mode, "restored_as": result["restored_as"]})  # fmt: skip
    return BinRestoreOut.model_validate(result)


@router.post("/recycle-bin/{entry_id}/purge/preview")
def recycle_bin_purge_preview(entry_id: uuid.UUID, db: DB, user: VaultUser) -> BinPurgePreviewOut:
    """What deleting it permanently would delete and leave: entities, files, shared references, recovery points that
    still hold it and until when, the protection that runs first, and the consequence. Changes nothing."""
    return BinPurgePreviewOut.model_validate(recycle_purge.preview(db, entry_id, actor=user))


@router.post("/recycle-bin/{entry_id}/purge", responses={202: {"description": "A purge job started"}})
def recycle_bin_purge(entry_id: uuid.UUID, body: BinPurgeIn, db: DB, user: VaultUser, ip: ClientIP,
                      response: Response) -> BinPurgeOut:  # fmt: skip
    """Delete an entry permanently (``confirm`` = the preview's ``count``). Library items need ``vault.manage`` and
    are protected first (``409 protection_pending``/``protection_blocked`` when that can't happen now); a large
    purge answers ``202`` with its job."""
    result = recycle_purge.purge(db, entry_id, actor=user, confirm=body.confirm)
    job = result.get("job")
    audit.record(db, "vault.bin.purge", actor=user, target_type="vault_recycle_bin",
                 target_id=None if _not_told(db, user, [entry_id]) else entry_id,
                 ip_address=ip, details={"count": body.confirm, "job_id": str(job.id) if job else None})  # fmt: skip
    if job is not None:
        response.status_code = status.HTTP_202_ACCEPTED
    return BinPurgeOut(purged=int(result["purged"]), job=job_out(job) if job is not None else None)


@router.get("/deletion-records")
def deletion_records(db: DB, user: VaultManager, kind: str | None = Query(default=None, max_length=24),
                     limit: Limit = DEFAULT, cursor: Cursor = None) -> DeletionRecordPage:  # fmt: skip
    """Recorded permanent deletions (``vault.manage``), newest first. Subjects hold ids, scopes and library-relative
    paths only; records about a Blend don't say whose they are, and those of chosen plays not which."""
    if kind is not None and kind not in DELETION_KINDS:
        raise BadRequest("Unknown kind.", details={"kinds": list(DELETION_KINDS)})
    rows = recycle_purge.deletion_records(db, kind=kind, limit=limit, cursor=time_cursor(cursor))
    items = [DeletionRecordOut.model_validate(r) for r in rows]
    for item in items:
        item.subject = deletions.public_subject(item.kind, item.subject)
    return DeletionRecordPage(items=items,
                              next_cursor=next_time_cursor(rows, limit))  # fmt: skip


@router.get("/privacy")
def privacy(db: DB, user: VaultUser, user_id: uuid.UUID | None = None) -> PrivacyOut:
    """Which recovery points still hold the person's deleted data (listening history, Watch data) and until when,
    and what deleting their history or account now would leave in backups. Others' with ``vault.manage``."""
    subject: User | None = user
    if user_id is not None and user_id != user.id:
        subject = db.get(User, user_id) if is_manager(user) else None
        if subject is None or subject.kind != "person":
            raise NotFound("User not found.")
    assert subject is not None
    return PrivacyOut.model_validate(deletions.explain(db, subject, own=subject is user))
