"""QU: the review queue (``/quality/reviews``): candidates in state ``review`` — low-confidence or conflicting
matches, unknown or different masterings, ask-before-fallback decisions and profiles that require manual approval —
and the decisions on them. Approving calls QL's ``upgrade.start``; "keep both" attaches the asset without replacing
(QL ``upgrade.start`` with ``strategy="keep_both"``); "use for collection" re-points a collection's requirement
(QC's ``collections.repoint``).

Who decides what: rejecting once needs only ``quality.use``; rejecting for good, approving and keeping both change
what happens to a shared recording and need ``quality.manage`` (plus ``acquisition.request`` when the candidate is
downloaded). "Keep both" for a better copy that is another track (a duplicate group) changes nothing: both tracks
stay, and merging remains a decision in Duplicates. "Use this one for my collection" works for candidates that are
another track (``related_track_id``) and needs edit access to the collection: the collection's requirement points at
that track instead, nothing is merged or replaced, and the candidate stays open for everyone else (it's a decision
about one collection, not about the shared recording).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.services.quality.base import QualityConflict

if TYPE_CHECKING:
    from sonara.models import QualityJob, QualityUpgradeCandidate, User

DECISIONS = ("approve", "reject", "reject_permanently", "keep_both", "use_for_collection")


def queue(db: Session, user: User, *, reason: str | None = None, before: tuple[datetime, uuid.UUID] | None = None,
          limit: int = 50) -> list[QualityUpgradeCandidate]:  # fmt: skip
    """Candidates waiting for a person, oldest first.

    ``reason`` filters by ``improvement.review_reason`` (``low_confidence``, ``version``, ``mastering_different``,
    ``mastering_unknown``, ``profile``, ``ask_before_fallback``, ``inbox``). The cursor continues after the last row
    (keyset on ``(created_at, id)``, ascending). Content restrictions apply (the join reads ``tracks``)."""
    from sonara.models import QualityUpgradeCandidate, Track

    del user  # recordings are shared: everyone with quality.use sees the queue
    query = (select(QualityUpgradeCandidate).join(Track, Track.id == QualityUpgradeCandidate.track_id)
             .where(QualityUpgradeCandidate.state == "review"))  # fmt: skip
    if reason is not None:
        query = query.where(QualityUpgradeCandidate.improvement["review_reason"].astext == reason)
    if before is not None:
        created, ident = before
        query = query.where((QualityUpgradeCandidate.created_at > created)
                            | ((QualityUpgradeCandidate.created_at == created)
                               & (QualityUpgradeCandidate.id > ident)))  # fmt: skip
    return list(db.scalars(query.order_by(QualityUpgradeCandidate.created_at.asc(),
                                          QualityUpgradeCandidate.id.asc()).limit(limit)))  # fmt: skip


def _manager(user: User, what: str) -> None:
    if not user.has_permission("quality.manage"):
        raise Forbidden(
            f"{what} needs permission to manage Quality.", details={"missing": ["quality.manage"]}
        )


def _close(db: Session, user: User, candidate: QualityUpgradeCandidate, reason: str, decision: str,
           note: str | None, **extra: object) -> None:  # fmt: skip
    """End a candidate without an upgrade (a duplicate-group copy kept as its own track)."""
    from sonara.services.quality import candidates, history

    candidate.state, candidate.reason = "rejected", reason
    candidate.decided_by_id, candidate.decided_at = user.id, utcnow()
    db.flush()
    candidates.refresh_flag(db, candidate.track_id)
    history.record(db, "upgrade_rejected", track=candidate.track_id, actor=user,
                   details={"candidate_id": candidate.id, "decision": decision, "note": note,
                            "permanently": False, **extra})  # fmt: skip


def decide(db: Session, user: User, candidate: QualityUpgradeCandidate, decision: str, *,
           collection_id: uuid.UUID | None = None, note: str | None = None) -> QualityJob | None:  # fmt: skip
    """Apply a decision of :data:`DECISIONS`; returns the upgrade job when one started. Emits ``quality.review_changed``."""
    from sonara.services.quality import candidates, history, upgrade

    if decision not in DECISIONS:
        raise ValidationFailed({"decision": [f"one of {', '.join(DECISIONS)}"]})
    note = (note or "").strip()[:1000] or None
    if decision == "approve":
        return candidates.approve(db, user, candidate)
    if decision in ("reject", "reject_permanently"):
        candidates.reject(db, user, candidate, permanently=decision == "reject_permanently", reason=note)
        return None
    if candidate.rejected_permanently:
        raise QualityConflict(
            "This candidate was rejected for good.", details={"reason": "rejected_permanently"}
        )
    if (candidate.match or {}).get("verdict") == "different":
        raise QualityConflict("It isn't this recording.", details={"reason": "different_recording"})
    was_review = candidate.state == "review"
    if decision == "keep_both":
        _manager(user, "Keeping both files of a shared recording")
        if candidate.source == "duplicate":
            _close(db, user, candidate, "Kept both: the two tracks stay as they are.", decision, note)
            job = None
        else:
            if candidate.source in ("provider", "module") and not user.has_permission("acquisition.request"):
                raise Forbidden("This file is downloaded: keeping it needs permission to request acquisitions.",
                                details={"missing": ["acquisition.request"]})  # fmt: skip
            job = upgrade.start(db, candidate, user=user, strategy="keep_both")
            candidate.decided_by_id, candidate.decided_at = user.id, utcnow()
            history.record(db, "upgrade_approved", track=candidate.track_id, actor=user,
                           details={"candidate_id": candidate.id, "quality_job_id": job.id,
                                    "strategy": "keep_both", "note": note})  # fmt: skip
    else:  # use_for_collection
        if collection_id is None:
            raise ValidationFailed({"collection_id": ["choose the collection"]})
        if candidate.related_track_id is None:
            raise QualityConflict("Only a candidate that is already another track in the library can stand in for "
                                  "this one in a collection.", details={"reason": "not_a_track"})  # fmt: skip
        from sonara.services.quality import collections

        # Only that collection changes (its history records the re-pointing): the candidate stays as it is for
        # everyone else, so it isn't closed.
        collections.repoint(db, user, collection_id, candidate.track_id, candidate.related_track_id)
        db.flush()
        return None
    db.flush()
    if was_review:
        candidates.review_changed(db)
    candidates.candidates_changed(db, [candidate.track_id])
    return job


__all__ = ["DECISIONS", "decide", "queue"]
