"""``recording_quality_status``: one row per recording (track) with its assessed asset, effective profile, tier,
compliance, dimensions and the per-recording flags (accepted permanently, pinned mastering, monitoring,
upgrade available). QP keeps it current (:func:`refresh`, a batched ``classify`` job and ``dirty`` marking); other
areas read it and set their own flags through :func:`ensure`:

* QU sets ``monitoring`` ("off"/"manual"/"auto"), ``pinned_mastering`` and ``upgrade_available``;
* QP sets everything else.

The foundation implements :func:`ensure`, :func:`get`, :func:`mark_dirty` and :func:`mark_all_dirty`. Rows exist only
for recordings Quality has looked at: :func:`mark_dirty` touches existing rows; QP's refresher also assesses
recordings without a row when a profile applies to them.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.models import RecordingQualityStatus
from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import User


def get(db: Session, track_id: uuid.UUID) -> RecordingQualityStatus | None:
    """The recording's status row, if any."""
    return db.get(RecordingQualityStatus, track_id)


def ensure(db: Session, track_id: uuid.UUID) -> RecordingQualityStatus:
    """The recording's status row, created (dirty, ``not_assessable``) when missing. Safe under concurrency."""
    db.execute(
        insert(RecordingQualityStatus).values(track_id=track_id, dimensions={}).on_conflict_do_nothing()
    )
    row = db.get(RecordingQualityStatus, track_id)
    assert row is not None
    return row


def mark_dirty(db: Session, track_ids: Iterable[uuid.UUID]) -> int:
    """Mark recordings for re-assessment (their files, analysis, integrity or flags changed). Existing rows only;
    returns how many were marked."""
    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return 0
    result = db.execute(update(RecordingQualityStatus).where(RecordingQualityStatus.track_id.in_(ids),
                                                             RecordingQualityStatus.dirty.is_(False))
                        .values(dirty=True))  # fmt: skip
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def mark_all_dirty(db: Session, *, profile_id: uuid.UUID | None = None) -> int:
    """Mark every row (or every row assessed with ``profile_id``) dirty: a profile, an assignment or the server
    default changed."""
    stmt = update(RecordingQualityStatus).where(RecordingQualityStatus.dirty.is_(False))
    if profile_id is not None:
        stmt = stmt.where(RecordingQualityStatus.profile_id == profile_id)
    return int(db.execute(stmt.values(dirty=True)).rowcount or 0)  # type: ignore[attr-defined]


def view(db: Session, user: User, track_id: uuid.UUID) -> dict[str, Any]:
    """``GET /tracks/{id}/quality``: the status row (assessed asset, tier, desired tier, compliance, dimensions with
    reasons and provenance, flags) and the effective profile with its source, for display (the person's own profile
    when they have one)."""
    not_built("Quality status")


def refresh(db: Session, track_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """Re-assess recordings now (effective profile, best present asset, ``tiers.evaluate``), clear ``dirty`` and
    return the ids whose tier or compliance changed (emitting ``quality.status_changed`` once, history
    ``classified``, and ``quality.profile_violation`` when compliance becomes ``below_minimum`` /
    ``quality.target_achieved`` when the desired tier is reached; ``quality.fallback_available`` is QU's, from
    candidates)."""
    not_built("Quality status")


def refresh_dirty(db: Session, *, limit: int = 500) -> int:
    """Re-assess up to ``limit`` dirty recordings (the ``classify`` job and ``quality.reconcile`` call it)."""
    not_built("Quality status")


def accept_permanently(
    db: Session, user: User, track_id: uuid.UUID, *, accepted: bool = True
) -> RecordingQualityStatus:
    """Accept the current (fallback) asset permanently: no more monitoring for a better one; history
    ``fallback_accepted``; ``quality.fallback_accepted``. ``accepted`` false undoes it."""
    not_built("Quality status")


def approve_temporary(db: Session, user: User, track_id: uuid.UUID) -> RecordingQualityStatus:
    """Approve a temporary fallback (ask-before-fallback mode): it stays temporary and monitored; history
    ``fallback_approved``."""
    not_built("Quality status")


__all__ = ["accept_permanently", "approve_temporary", "ensure", "get", "mark_all_dirty", "mark_dirty", "refresh",
           "refresh_dirty", "view"]  # fmt: skip
