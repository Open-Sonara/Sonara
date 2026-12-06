"""Recording identity (builder MI; decisions §7, spec §54.13, §54.14): resolve normalized track records to Sonara's
recordings through mappings, paths, checksums, identifiers and Collections' set-based matcher, with the §48 version
veto on every path. Used by every category that refers to recordings (ML, MH, MS through their records, MP).

Contract of :func:`resolve` (batches of at most 3,000; same order as given; nothing silently truncated): (1) an
existing mapping with a person's decision wins; (2) exact: ``paths.map`` → ``audio_files``, or checksum; (3)
identifiers in bulk (MusicBrainz recording id, ISRC, ``track_external_ids`` of global providers); (4) scored
candidates; (5) the version veto, including on identifier hits (a derivative's assignment beats an original's ISRC:
``conflicting``). Never original↔cover/remix/nightcore/live by title. Writes mappings (scoped by source and source
user) unless ``write_mappings`` is false; global ids go to ``track_external_ids`` only for exact/verified matches.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, MigrationSource, MigrationSourceMapping, User
from sonara.services.migrate.base import not_built
from sonara.services.migrate.records import TrackRecord


@dataclass(slots=True)
class Resolution:
    """What a track record is in Sonara. ``state`` is a mapping state (``exact``, ``verified``, ``high``,
    ``possible``, ``conflicting``, ``unmatched``, ``review``, ``skipped``, ``rejected``); ``track_id`` is set for
    matches a writer may use (``exact``, ``verified``, ``high``, and decided ``confirmed``), ``external_recording_id``
    for reference-only recordings (unmatched kept as references)."""

    source_key: str
    state: str
    track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    confidence: float | None = None
    method: str | None = None
    mapping_id: uuid.UUID | None = None
    reason: str | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)

    def usable(self) -> bool:
        return self.track_id is not None and self.state in ("exact", "verified", "high")


def resolve(db: Session, source: MigrationSource, records: Sequence[TrackRecord], *, source_user_id: str = "",
            job: MigrationJob | None = None, write_mappings: bool = True) -> list[Resolution]:  # fmt: skip
    """Resolve a batch of track records (see the module docstring); one :class:`Resolution` per record, in order."""
    not_built("Recording matching for migrations")


def estimate(db: Session, source: MigrationSource, records: Sequence[TrackRecord], *,
             budget_s: float = 10.0) -> dict[str, int]:  # fmt: skip
    """Expected counts per state for a preview, without writing anything (MX44): ``{exact, verified, candidate,
    unmatched, conflicting, sampled}``."""
    not_built("Recording matching for migrations")


def correct(db: Session, mapping: MigrationSourceMapping, *, dest_type: str, dest_id: uuid.UUID,
            by: User) -> MigrationSourceMapping:  # fmt: skip
    """A person's correction (§54.14): re-point the mapping (sticky) and, where safe, what the job created from it."""
    not_built("Correcting migration matches")


__all__ = ["Resolution", "correct", "estimate", "resolve"]
