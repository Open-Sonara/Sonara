"""Revisions of configuration-like entities (owner: revisions builder, decisions §13): playlists, smart playlists,
Flow workflows, settings groups, profiles… captured before each change, browsable and restorable.

Stub until the revisions builder implements it.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.models import VaultRevision

__all__ = ["capture"]


def capture(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    owner_id: uuid.UUID | None,
    actor_id: uuid.UUID | None,
    source: str,
    significant: bool = False,
    summary: str | None = None,
) -> VaultRevision | None:
    """Capture the current state of an entity (``REVISION_ENTITIES``) before it changes; ``source`` is one of
    ``REVISION_SOURCES``. Edits within the revision window are folded into the newest revision unless
    ``significant``. Returns ``None`` when nothing changed since the newest revision."""
    raise NotImplementedError("revisions builder: capture")
