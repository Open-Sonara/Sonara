"""QU: the upgrade watchlist (``quality_watchlist``, §52.13, §52.16), the one queue of recordings Sonara looks for a
better asset of. One active or paused entry per track (partial unique). Requests come from the track page, temporary
fallbacks, Collections (QC calls :func:`request`) and Flow (QC). Without ``acquisition.request`` a request stays a
request (``request_only`` true: listed, never downloaded, decisions 8). Stopping conditions (52.13): the target tier
reached (``satisfied``), attempt caps (``exhausted``), a person stopping it or accepting the fallback (``stopped``,
``stopped_reason``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import QualityWatch, RecordingQualityStatus, User


def request(db: Session, user: User | None, track_id: uuid.UUID, *, reason: str = "requested",
            collection_id: uuid.UUID | None = None, profile_id: uuid.UUID | None = None,
            target_tier_rank: int | None = None, origin: dict[str, Any] | None = None) -> QualityWatch:  # fmt: skip
    """Put a recording on the watchlist (or return its active entry, updating the reason or target when stronger).
    ``user`` None: Sonara itself (a temporary fallback, a Flow step's service context). History ``upgrade_requested``.
    Raises ``QualityConflict`` (reason ``accepted_permanently``) when the fallback was accepted permanently."""
    not_built("the Quality watchlist")


def enable_monitoring(db: Session, user: User, track_id: uuid.UUID, *, mode: str = "manual") -> QualityWatch:
    """Monitoring on for a recording (``recording_quality_status.monitoring`` = ``mode``, an active entry); history
    ``monitoring_changed``."""
    not_built("the Quality watchlist")


def disable_monitoring(db: Session, user: User, track_id: uuid.UUID) -> None:
    """Monitoring off (status ``monitoring`` "off"; the entry stopped with reason ``disabled``)."""
    not_built("the Quality watchlist")


def stop(db: Session, watch: QualityWatch, reason: str, *, status: str = "stopped") -> None:
    """End an entry (``status`` of ``WATCH_STATUSES`` other than active/paused, ``stopped_reason``)."""
    not_built("the Quality watchlist")


def list_entries(db: Session, user: User, *, status: str | None = None, reason: str | None = None,
                 collection_id: uuid.UUID | None = None, before: tuple[datetime, uuid.UUID] | None = None,
                 limit: int = 50) -> list[QualityWatch]:  # fmt: skip
    """Watchlist entries, newest first (keyset on ``(created_at, id)``)."""
    not_built("the Quality watchlist")


def fallbacks(db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None,
              limit: int = 50) -> dict[str, Any]:  # fmt: skip
    """``GET /quality/fallbacks`` (Temporary Fallbacks): recordings whose status is temporary, with their tier,
    desired tier and monitoring state, ``{items, next_cursor}``."""
    not_built("the Quality watchlist")


def pin_mastering(
    db: Session, user: User, track_id: uuid.UUID, mastering: str | None
) -> RecordingQualityStatus:
    """Pin the mastering upgrades must match (``recording_quality_status.pinned_mastering``: a mastering key such as
    the current asset's fingerprint family or a release edition; None unpins); history ``mastering_pinned``."""
    not_built("the Quality watchlist")


def active_for(db: Session, track_id: uuid.UUID) -> QualityWatch | None:
    """The recording's active or paused entry (implemented)."""
    from sonara.models import QualityWatch
    from sonara.models.quality import WATCH_ACTIVE

    return db.scalar(select(QualityWatch).where(QualityWatch.track_id == track_id,
                                                QualityWatch.status.in_(WATCH_ACTIVE)))  # fmt: skip


__all__ = ["active_for", "disable_monitoring", "enable_monitoring", "fallbacks", "list_entries", "pin_mastering",
           "request", "stop"]  # fmt: skip
