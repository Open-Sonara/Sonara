"""Re-keying Sonara Migration's references when tracks, albums or artists are merged (the ``quality/merges.py``
pattern). Called from the duplicate merge (``library.duplicates.merge_track_into``) and the metadata editor's album
and artist merges before the source row is deleted, so source mappings keep pointing at the surviving row (a later
sync recognizes the item instead of importing it again) and imported play counts follow the recording ("150 plays
stay 150 plays").

The journal is deliberately **not** re-keyed: it records what a job wrote, and a rollback treats a merged-away row as
gone (it is not the job's to restore). Raw SQL on purpose, like the other merge helpers.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

# a rating mapping's destination is the rated track; a favorite mapping's is the favorited track, album or artist
# (``details.kind`` says which), so both follow the surviving row too
_FAVORITE = (
    "UPDATE migration_source_mappings SET dest_id = :t, updated_at = now() "
    "WHERE dest_type = 'favorite' AND dest_id = :s AND details->>'kind' = :k"
)
_TRACK = (
    "UPDATE migration_source_mappings SET dest_id = :t, updated_at = now() WHERE dest_type = 'track' AND dest_id = :s",
    "UPDATE migration_source_mappings SET dest_id = :t, updated_at = now() WHERE dest_type = 'rating' AND dest_id = :s",
    _FAVORITE,
    "UPDATE imported_play_statistics SET track_id = :t, updated_at = now() WHERE track_id = :s",
)
_ENTITY = (
    "UPDATE migration_source_mappings SET dest_id = :t, updated_at = now() WHERE dest_type = :k AND dest_id = :s",
    _FAVORITE,
)


def _run(db: Session, statements: tuple[str, ...], source_id: uuid.UUID, target_id: uuid.UUID,
         kind: str = "track") -> None:  # fmt: skip
    params = {"s": source_id, "t": target_id, "k": kind}
    for statement in statements:
        db.execute(text(statement), params)


def on_track_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Track ``source`` is about to be merged into ``target`` and deleted."""
    _run(db, _TRACK, source_id, target_id)


def on_album_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Album ``source`` is about to be merged into ``target`` and deleted."""
    _run(db, _ENTITY, source_id, target_id, "album")


def on_artist_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Artist ``source`` is about to be merged into ``target`` and deleted."""
    _run(db, _ENTITY, source_id, target_id, "artist")


__all__ = ["on_album_merge", "on_artist_merge", "on_track_merge"]
