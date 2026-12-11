"""The recycle bin (owner: recycle builder, decisions §12): deleting an entity moves it here (a rowgraph snapshot
plus its media), so it can be restored until it expires or is purged.

Stub until the recycle builder implements it.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.models import User, VaultRecycleBin

__all__ = ["trash"]


def trash(
    db: Session,
    *,
    entity_type: str,
    entity_ids: list[str],
    actor: User,
    reason: str | None = None,
    remove_files: bool = False,
    operation_id: uuid.UUID | None = None,
) -> list[VaultRecycleBin]:
    """Move entities (``BIN_ENTITIES``) to the recycle bin: capture their rowgraph, keep their media (moved aside or
    stored as objects; deleted from the library only with ``remove_files``), delete the rows. Returns one bin entry
    per entity. Permission per entity is the caller's and this function's."""
    raise NotImplementedError("recycle builder: trash")
