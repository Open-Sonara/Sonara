"""QU: upgrade candidates (``quality_upgrade_candidates``, §52.15). Sources: ``provider`` (the existing
``external_discovery`` finding), ``library`` (another file of the track), ``duplicate`` (an open ``quality_variant``
duplicate group), ``inbox`` (a file quarantined as the same recording in better quality, decisions 6) and ``module``.
One row per ``(track_id, source_key)``; a permanent rejection stays and is never offered again. ``claimed`` holds
normalized claims (:mod:`.claims`, labelled claimed), ``match`` a :class:`~.types.MatchResult`, ``measured`` the
staged file's facts after download (QL), ``improvement`` an :class:`~.types.Improvement`.

The life of a candidate (its "upgrade" for the API): found → (review) → approved → requested (a download job) →
staged → verified → promoting → promoted; or excluded/rejected/failed/expired. ``/quality/upgrades/{id}`` is the
candidate id throughout. Job kind registered here: ``search`` (``job.track_id``; one recording's provider search
within Quality's own budget).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built
from sonara.services.quality.types import EffectiveProfile, Evaluation

if TYPE_CHECKING:
    from sonara.models import QualityJob, QualityUpgradeCandidate, QualityWatch, User


def record(db: Session, track_id: uuid.UUID, *, source: str, source_key: str, provider: str | None = None,
           url: str | None = None, title: str | None = None, claimed: dict[str, Any] | None = None,
           watch_id: uuid.UUID | None = None, audio_file_id: uuid.UUID | None = None,
           related_track_id: uuid.UUID | None = None, inbox_item_id: uuid.UUID | None = None,
           expires_at: datetime | None = None) -> tuple[QualityUpgradeCandidate | None, bool]:  # fmt: skip
    """Add or refresh a candidate; (None, False) when it was rejected permanently. Returns (row, created). Emits
    ``quality.candidates_changed`` (batched by the caller's run) and, for an eligible new one,
    ``quality.upgrade_available`` (``quality.fallback_available`` when the best new one is only acceptable or
    temporary and none is preferred); history ``upgrade_discovered``."""
    not_built("Quality upgrade candidates")


def search(
    db: Session, watch: QualityWatch, *, job: QualityJob | None = None
) -> list[QualityUpgradeCandidate]:
    """One recording's provider search (budgeted, backoff on empty results and provider errors), plus local
    candidates (:func:`local`). Provider failures keep the last state."""
    not_built("Quality upgrade searches")


def local(db: Session, track_id: uuid.UUID) -> list[QualityUpgradeCandidate]:
    """Candidates already on the server: other present files of the track, open ``quality_variant`` duplicate groups
    and quarantined Inbox files of the same recording."""
    not_built("Quality upgrade candidates")


def request_search(db: Session, user: User | None, track_id: uuid.UUID, *,
                   origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Queue a ``search`` job for a recording (deduplicated by ``quality:search:<track id>``)."""
    not_built("Quality upgrade searches")


def rank_found(
    found: Sequence[dict[str, Any]], profile: EffectiveProfile
) -> list[tuple[dict[str, Any], Evaluation]]:
    """Profile-aware acquisition selection: rank provider results (``external_discovery`` candidates with their
    normalized claims under ``"claims"``) through QP's evaluator on claimed facts; strict profiles drop results
    below the minimum. Used for upgrades and for Collections' missing recordings when QC passes the profile."""
    not_built("profile-aware acquisition selection")


def get(db: Session, user: User, candidate_id: uuid.UUID) -> QualityUpgradeCandidate:
    """A candidate the user may see (``quality.use``); 404 otherwise."""
    not_built("Quality upgrade candidates")


def approve(db: Session, user: User, candidate: QualityUpgradeCandidate) -> QualityJob:
    """Approve a candidate (``quality.manage`` plus the acquisition permissions when it changes a shared asset):
    ``upgrade.start(db, candidate, user=user)``; history ``upgrade_approved``."""
    not_built("Quality upgrade approval")


def reject(db: Session, user: User | None, candidate: QualityUpgradeCandidate, *, permanently: bool = False,
           reason: str | None = None) -> QualityUpgradeCandidate:  # fmt: skip
    """Reject a candidate once or for good (``rejected_permanently``); history ``upgrade_rejected``."""
    not_built("Quality upgrade candidates")


def list_candidates(db: Session, user: User, *, state: str | None = None, track_id: uuid.UUID | None = None,
                    source: str | None = None, open_only: bool = True,
                    before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50) -> list[QualityUpgradeCandidate]:  # fmt: skip
    """Candidates the user may see, newest first (keyset on ``(updated_at, id)``)."""
    not_built("Quality upgrade candidates")


__all__ = [
    "approve",
    "get",
    "list_candidates",
    "local",
    "rank_found",
    "record",
    "reject",
    "request_search",
    "search",
]
