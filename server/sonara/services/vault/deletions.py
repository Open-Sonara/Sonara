"""Deletion records (owner: recycle builder, decisions §12): permanent deletions are recorded (and written to every
destination as ``deletions/<id>.json``) so a restore of an older point doesn't bring them back.

Stub until the recycle builder implements it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import VaultDeletionRecord

__all__ = ["hidden_subjects", "reapply", "record"]


def record(
    db: Session, *, kind: str, subject: dict[str, Any], actor_id: uuid.UUID | None, reason: str | None = None
) -> VaultDeletionRecord:
    """Record a permanent deletion of ``kind`` (``DELETION_KINDS``); ``subject`` identifies it without secrets or
    absolute paths (ids, a content hash, a relative path)."""
    raise NotImplementedError("recycle builder: deletions.record")


def reapply(db: Session, *, since: datetime) -> dict[str, Any]:
    """After a restore, delete again what was permanently deleted since ``since``; returns counts per kind."""
    raise NotImplementedError("recycle builder: reapply")


def hidden_subjects(db: Session) -> dict[str, set[str]]:
    """Subjects a restore must leave out: kind → set of subject keys."""
    raise NotImplementedError("recycle builder: hidden_subjects")
