"""Duplicate prevention (builder MI; decisions §7, spec §54.15): one reusable check every category writer calls before
it creates something, and the "duplicate imports prevented" counter.

Contract: :func:`check` answers whether an item already exists through mappings (imported before), checksums,
identifiers, verified fingerprints, existing storage references, equivalent release tracks, existing favorites,
existing events (``listening_event_sources``) and, only when the plan asks, playlist entries. Intentional duplicate
playlist entries are kept; covers, remixes and masterings are never merged; cloud replicas aren't duplicates.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from sonara.services.migrate.base import not_built


@dataclass(slots=True)
class DuplicateCheck:
    duplicate: bool
    reason: str | None = (
        None  # mapping, checksum, identifier, fingerprint, storage, favorite, event, playlist_entry
    )
    existing_id: uuid.UUID | None = None


def check(db: Session, *, kind: str, source_id: uuid.UUID, source_entity_id: str, user_id: uuid.UUID | None = None,
          track_id: uuid.UUID | None = None, checksum: str | None = None) -> DuplicateCheck:  # fmt: skip
    """Whether creating this ``kind`` (``track``, ``file``, ``favorite``, ``rating``, ``follow``, ``listen``,
    ``playlist``, ``playlist_entry``) would duplicate something Sonara has."""
    not_built("Duplicate checks for migrations")


__all__ = ["DuplicateCheck", "check"]
