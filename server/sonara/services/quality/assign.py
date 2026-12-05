"""QP: profile assignments (``quality_profile_assignments``): a profile assigned to the server (``target_id`` null),
a library root, a genre, an artist, an album, a track or a collection, with a ``priority`` (genres: higher first, then
genre name, QD22). One assignment per target. Shared assignments need ``quality.manage``. ``target_id`` has no foreign
key (it points into several tables): merges re-key it (:mod:`.merges`) and :func:`prune_dangling` (implemented, run
by ``quality.reconcile``) removes the ones whose target was deleted.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import QualityProfileAssignment, User

# target kind → its table (``server`` has no target)
TARGET_TABLES = {"library_root": "library_roots", "genre": "genres", "artist": "artists", "album": "albums",
                 "track": "tracks", "collection": "collections"}  # fmt: skip
_PRUNE = (
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'library_root'"
    " AND NOT EXISTS (SELECT 1 FROM library_roots t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'genre'"
    " AND NOT EXISTS (SELECT 1 FROM genres t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'artist'"
    " AND NOT EXISTS (SELECT 1 FROM artists t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'album'"
    " AND NOT EXISTS (SELECT 1 FROM albums t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'track'"
    " AND NOT EXISTS (SELECT 1 FROM tracks t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'collection'"
    " AND NOT EXISTS (SELECT 1 FROM collections t WHERE t.id = a.target_id)",
)


def assign(db: Session, user: User, profile_id: uuid.UUID | None, target_kind: str, target_id: uuid.UUID | None, *,
           priority: int = 0) -> QualityProfileAssignment | None:  # fmt: skip
    """Assign (or re-assign) a profile to a target (``profile_id`` None removes the target's assignment; returns
    None then); the governed recordings are marked dirty; history ``profile_assigned``. Shared levels need
    ``quality.manage``; a profile that needs review can't be assigned (409)."""
    not_built("Quality profile assignments")


def unassign(db: Session, user: User, assignment_id: uuid.UUID) -> None:
    """Remove an assignment (governed recordings dirty)."""
    not_built("Quality profile assignments")


def list_assignments(db: Session, *, target_kind: str | None = None, target_id: uuid.UUID | None = None,
                     profile_id: uuid.UUID | None = None) -> list[QualityProfileAssignment]:  # fmt: skip
    """Assignments, filtered."""
    not_built("Quality profile assignments")


def prune_dangling(db: Session) -> int:
    """Delete assignments whose target row no longer exists; returns how many went (implemented)."""
    removed = 0
    for statement in _PRUNE:
        result = db.execute(text(statement))
        removed += int(result.rowcount or 0)  # type: ignore[attr-defined]
    return removed


__all__ = ["TARGET_TABLES", "assign", "list_assignments", "prune_dangling", "unassign"]
