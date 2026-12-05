"""QU: recording and mastering verification (§52.18), identity first. Phase 33 version vetoes (live, remix,
cover, nightcore …), Phase 35 recording matching and ``missing.verify``, fingerprints and duration through
``inbox.find_duplicate``/``other_version``, mastering through ``mastering_difference`` (None = unknown → review, QD23;
remasters sharing ISRCs, QD26). A pinned mastering (``recording_quality_status.pinned_mastering``) is respected.
Cross-mastering is never automatic (decisions 4): a different mastering offers "keep both" and "use this one for my
collection" (QC's ``collections.repoint``).
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built
from sonara.services.quality.types import AnalysisOutcome, MatchResult

if TYPE_CHECKING:
    from sonara.models import QualityUpgradeCandidate


def identity(db: Session, track_id: uuid.UUID, candidate: QualityUpgradeCandidate) -> MatchResult:
    """Before a download, on the candidate's title, claims and provider metadata."""
    not_built("Quality recording verification")


def staged(db: Session, track_id: uuid.UUID, path: Path, outcome: AnalysisOutcome | None, *,
           candidate: QualityUpgradeCandidate | None = None) -> MatchResult:  # fmt: skip
    """QL's pipeline, after download: the measured staged file (fingerprint, duration, QA's analysis ``outcome`` for
    the mastering comparison) against the recording's current asset. "review" or mastering "different"/"unknown"
    stops the pipeline for approval."""
    not_built("Quality recording verification")


__all__ = ["identity", "staged"]
