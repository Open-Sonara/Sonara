"""Sonara Vault (Phase 40) recycle bin, permanent deletion, deletion records and privacy API shapes (recycle builder).
Entries never show absolute paths: a held file is its library (id and name) and its path inside it."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.vault import VaultJobOut

BinState = Literal["trashed", "expired", "restored", "purged"]
RestoreMode = Literal["same_ids", "copy"]


class BinTrashIn(Schema):
    """Move recordings, albums, artists or audio files to the recycle bin (``library.manage``)."""

    entity_type: Literal["track", "album", "artist", "audio_file"]
    ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    reason: str | None = Field(default=None, max_length=500)
    remove_files: bool = False


class BinRestoreIn(Schema):
    mode: RestoreMode = "same_ids"


class BinBulkRestoreIn(Schema):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    mode: RestoreMode = "same_ids"


class BinPurgeIn(Schema):
    """``confirm``: the number of things the purge deletes (the preview's ``count``)."""

    confirm: int = Field(ge=0)


class BinBulkPurgeIn(Schema):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
    confirm: int = Field(ge=0)


class BinMediaOut(Schema):
    """A file of an entry. ``state``: ``in_place`` (never moved), ``moving``, ``held`` (in ``.sonara-trash``),
    ``trashed_in_place`` (an audio file entry kept where it is), ``read_only``, ``not_managed``, ``shared``,
    ``not_present``, ``move_failed``, ``restored``, ``missing``, ``deleted``, ``left_in_place``."""

    audio_file_id: str | None = None
    root_id: str | None = None
    root: str | None = None
    relative_path: str | None = None
    size: int | None = None
    sha256: str | None = None
    state: str | None = None
    note: str | None = None
    trash_path: str | None = None
    restored_path: str | None = None


class BinEntryOut(Schema):
    id: uuid.UUID
    entity_type: str
    entity_id: str
    label: str
    owner_id: uuid.UUID | None
    owner: str | None
    personal: bool
    deleted_by_id: uuid.UUID | None
    deleted_by: str | None
    reason: str | None
    operation_id: uuid.UUID | None
    state: BinState
    restorable: bool
    blocker: str | None
    deleted_at: UTCDateTime
    expires_at: UTCDateTime | None
    restored_at: UTCDateTime | None
    purged_at: UTCDateTime | None
    group_id: uuid.UUID | None
    children: dict[str, int]
    has_snapshot: bool
    copy_possible: bool
    files: int
    held_files: int


class BinEntryPage(Schema):
    items: list[BinEntryOut]
    next_cursor: str | None


class BinEntryDetail(BinEntryOut):
    relationships: dict[str, Any]
    media: list[BinMediaOut]
    entries: list[BinEntryOut]


class BinTrashOut(Schema):
    entries: list[BinEntryOut]
    job: VaultJobOut | None = None


class BinRetentionOut(Schema):
    """How long the recycle bin keeps entries (``vault.recycle_bin_days``) and whether an expiring library item's
    held files are deleted (``vault.recycle_bin_purge_files``): what delete dialogs tell people."""

    days: int
    purge_files: bool


class BinRestoreOut(Schema):
    entry_id: uuid.UUID
    state: BinState
    restored_as: str
    notes: list[str]


class BinBulkRestoreItem(Schema):
    entry_id: uuid.UUID
    ok: bool
    state: BinState | None = None
    restored_as: str | None = None
    notes: list[str] = []
    error: str | None = None
    reason: str | None = None


class BinBulkRestoreOut(Schema):
    results: list[BinBulkRestoreItem]


class BinPurgePreviewOut(Schema):
    entry_id: uuid.UUID
    entity_type: str
    label: str
    count: int
    items: list[dict[str, Any]]
    entities: dict[str, int]
    files: dict[str, int]
    shared: dict[str, Any]
    recovery_points: dict[str, Any]
    media_backups: dict[str, Any] | None
    protection: dict[str, Any] | None
    blockers: list[str]
    consequence: str


class BinPurgeOut(Schema):
    purged: int
    job: VaultJobOut | None = None


class BinBulkPurgeItem(Schema):
    entry_id: uuid.UUID
    ok: bool
    purged: int | None = None
    job_id: uuid.UUID | None = None
    error: str | None = None


class BinBulkPurgeOut(Schema):
    results: list[BinBulkPurgeItem]


class DeletionRecordOut(Schema):
    id: uuid.UUID
    kind: str
    subject: dict[str, Any]
    actor_id: uuid.UUID | None
    reason: str | None
    created_at: UTCDateTime
    mirrored_at: UTCDateTime | None


class DeletionRecordPage(Schema):
    items: list[DeletionRecordOut]
    next_cursor: str | None


class PrivacyDeletionOut(Schema):
    id: uuid.UUID
    kind: str
    created_at: UTCDateTime
    scope: str | None
    since: str | None
    points: dict[str, Any]
    text: str


class PrivacyOut(Schema):
    """What recovery points still hold of a person's deleted data, and what deleting more would leave in them."""

    user_id: uuid.UUID
    points: dict[str, Any]
    deletions: list[PrivacyDeletionOut]
    history_deletion: str
    selection_deletion: str  # when they delete selected plays (Phase 43)
    insights_deletion: str  # when they delete what Insights keeps about them (Phase 43)
    downloaded_files: str  # what deleting can't reach (Phase 43)
    watch_deletion: str
    timemachine_deletion: str
    blend_deletion: str  # when they leave a Blend (Phase 42)
    account_deletion: str
    reapplied: bool
