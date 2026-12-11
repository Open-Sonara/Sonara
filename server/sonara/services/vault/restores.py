"""Selective and full restores (owner: restore builder, decisions §10): the preview (what would change, conflicts),
then the ``restore`` job (staging database, rowgraph into live with the conflict policy, media from objects, a
``restore_safety`` snapshot of everything it overwrites).

Stub until the restore builder implements it.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User, VaultJob, VaultRestore

__all__ = ["preview", "start"]


def preview(
    db: Session,
    *,
    actor: User,
    point_id: uuid.UUID | None,
    source: str,
    selection: dict[str, Any],
    conflict_policy: str,
    target: dict[str, Any] | None = None,
) -> VaultRestore:
    """Create a ``vault_restores`` row (``state="preview"``) for ``selection`` from ``source`` (``RESTORE_SOURCES``:
    ``point``, ``revision``, ``recycle_bin``) and work out its preview; ``conflict_policy`` is one of
    ``CONFLICT_POLICIES``; ``target`` names somewhere other than the original (a library root, a user). Permission
    checks per selected entity happen here."""
    raise NotImplementedError("restore builder: preview")


def start(
    db: Session, *, actor: User, restore_id: uuid.UUID, decisions: dict[str, Any] | None = None
) -> VaultJob:
    """Start a previewed restore (``decisions`` answer per-conflict questions for ``ask``) and return its job."""
    raise NotImplementedError("restore builder: start")
