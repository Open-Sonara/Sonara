"""B1 (identity): recording matching (§51.10). Matches expected recordings (``identity_key``) to owned tracks and
stores them in ``recording_matches`` with state, confidence, method and evidence. Identifier joins first (MusicBrainz
recording id, ISRC, provider ids, fingerprints, checksums), set-based; ``services/matching.py`` scoring with its
version veto for the rest. Title similarity alone never verifies; covers, remixes and other versions never satisfy an
original unless the requirement allows substitution. Ownership, not availability, decides (trap T8). Reviewed matches
(``reviewed_at``) are never changed by automatic matching.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import RecordingMatch, User
from sonara.services.collections.base import not_built


def match_tracks(db: Session, track_ids: list[uuid.UUID]) -> int:
    """Match these tracks against open expected recordings (identifier joins, then scoring); returns the matches
    written. Used by the reconcile pass (B3) for tracks with ``collections_checked_at`` null."""
    not_built("Recording matching")


def match_identities(db: Session, identity_keys: list[str]) -> int:
    """Find owned tracks for these expected recordings (after a rebuild); returns the matches written."""
    not_built("Recording matching")


def review_page(db: Session, user: User, *, state: str = "review", collection_id: uuid.UUID | None = None,
                limit: int = 50, cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /recording-matches``: matches waiting for a decision (``review``, ``possible``, ``conflicting``)."""
    not_built("Match review")


def confirm(db: Session, user: User, match_id: uuid.UUID) -> RecordingMatch:
    """``POST /recording-matches/{id}/confirm``: verified by a person (``origin`` user, ``reviewed_at``)."""
    not_built("Match review")


def reject(db: Session, user: User, match_id: uuid.UUID) -> RecordingMatch:
    """``POST /recording-matches/{id}/reject``: never offered again for this recording; never deletes media."""
    not_built("Match review")


def manual(db: Session, user: User, *, identity_key: str, track_id: uuid.UUID,
           requirement_id: uuid.UUID | None = None) -> RecordingMatch:  # fmt: skip
    """``POST /recording-matches``: a person says this owned track is that expected recording (verified)."""
    not_built("Manual matching")
