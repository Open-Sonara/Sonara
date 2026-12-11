"""Protected operations (owner: automation builder, decisions §10 and §14): before a destructive operation runs, it
is guarded by what ``vault.protection`` requires for its kind (nothing, a recent point, rowgraph snapshots, media
objects), recorded in ``vault_operations`` so it can be rolled back.

Stub until the automation builder implements it.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import VaultOperation

__all__ = ["finish", "guard"]


def guard(
    db: Session,
    kind: str,
    *,
    actor_id: uuid.UUID | None,
    origin: str,
    entities: list[tuple[str, str]] | None = None,
    media: list[dict[str, Any]] | None = None,
    summary: str,
    override: dict[str, Any] | None = None,
) -> VaultOperation:
    """Protect an operation of ``kind`` (``OPERATION_KINDS``) before it runs: snapshot ``entities`` (entity type,
    id), store ``media`` as objects, or make sure a recent point exists, as the settings require. Returns the
    operation (``status="protected"``; ``operation.objects`` maps asset keys to stored objects). Raises
    ``ProtectionBlocked`` when protection is required and can't be had (``override`` lets an admin proceed), or
    ``ProtectionPending`` when a point is being made first (retry with the job)."""
    raise NotImplementedError("automation builder: guard")


def finish(db: Session, operation_id: uuid.UUID, *, status: str, error: str | None = None) -> None:
    """Record how the protected operation ended (``completed`` or ``failed``) and publish it."""
    raise NotImplementedError("automation builder: finish")
