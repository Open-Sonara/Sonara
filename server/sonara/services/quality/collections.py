"""QC: Sonara Collections integration (§52.29, decisions 10). Compliance over **owned** recordings through QP's
evaluator (Collections' ``_best_files``/``meets_quality`` delegate, assessing the preferred present asset only, QD3);
"not_applicable" without a quality profile; acceptable and temporary coverage reported separately; an owned recording
never becomes missing because of quality. ``collection_requirements.quality_state`` holds
``REQUIREMENT_QUALITY_STATES``; the matrix state "below the quality wanted" is ``below_quality`` and "Upgrade
available" is shown only when QU has a real candidate. Upgrade requests are delegated to QU's ``watch.request``.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built
from sonara.services.quality.types import EffectiveProfile

if TYPE_CHECKING:
    from sonara.models import Collection, QualityWatch, User


def effective(db: Session, collection: Collection) -> EffectiveProfile:
    """The collection's quality profile (its collection profile's ``quality.profile_id``, legacy keys readable as a
    fallback), or ``EffectiveProfile.none()``."""
    not_built("Collections quality")


def quality_state(db: Session, collection: Collection, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """``REQUIREMENT_QUALITY_STATES`` per owned recording under the collection's profile."""
    not_built("Collections quality")


def request_upgrade(
    db: Session, user: User | None, collection: Collection, track_id: uuid.UUID
) -> QualityWatch:
    """A collection asks for a better asset: ``watch.request(…, reason="collection", collection_id=…)``."""
    not_built("Collections quality")


def repoint(db: Session, user: User, collection_id: uuid.UUID, from_track_id: uuid.UUID,
            to_track_id: uuid.UUID) -> int:  # fmt: skip
    """ "Use this one for my collection" (QU's review, decisions 4): re-point the collection's requirement matches
    from one mastering to another without merging tracks. Returns how many requirements changed."""
    not_built("Collections quality")


def recompute_silently(db: Session) -> int:
    """One recompute of every collection's quality states without threshold events (QD9), when Quality lands."""
    not_built("Collections quality")


__all__ = ["effective", "quality_state", "recompute_silently", "repoint", "request_upgrade"]
