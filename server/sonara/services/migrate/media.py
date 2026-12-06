"""Copy, move and cloud transfers (builder MA; decisions §12, spec §54.18, §54.31, §54.32): through Sonara Storage's
migration jobs (existing transfer kind, staging, checksum verification, budgets, windows, allowances).

Contract: :func:`request_transfer` creates a storage migration job for the adopted files and records its id in the
journal (``storage_job_id``); the media step raises ``engine.WaitFor("storage")`` until :func:`transfer_state` says
it finished (MA calls ``engine.wake`` when it does). Move mode only with explicit administrator authorization on a
writable source, deleting a source file only after verification, never by default; no transcoding; metadata-only
creates no copies. Rollback removes storage copies through storage job rollback and never touches source files.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import StageContext


def request_transfer(ctx: StageContext, *, mode: str, location_id: uuid.UUID,
                     audio_file_ids: list[uuid.UUID]) -> uuid.UUID:  # fmt: skip
    """Start a storage migration job copying (``copy``/``cloud``) or moving (``move``, authorized) the files; returns
    the storage job id (journaled)."""
    not_built("Copying and moving migrated media")


def transfer_state(db: Session, storage_job_id: uuid.UUID) -> str:
    """The storage job's state (``queued``, ``running``, ``completed``, ``failed``…)."""
    not_built("Copying and moving migrated media")


__all__ = ["request_transfer", "transfer_state"]
