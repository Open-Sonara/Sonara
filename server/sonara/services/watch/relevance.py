"""WD: relevance with reasons (§53.27). A scorer over the factors in ``preferences.RELEVANCE_FACTORS`` with the
person's ``relevance_weights`` over :data:`DEFAULT_WEIGHTS` (the ``CollectionPriorityWeights`` shape). There is no
popularity input: explicitly monitored artists never lose to popularity. With ``preferences.watch.personalization``
off, listening-based factors (``LISTENING_FACTORS``) are ignored and no reason cites listening. Reasons are shown only
to their owner (WX37).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import not_built
from sonara.services.watch.types import InboxItem, InboxReason

DEFAULT_WEIGHTS: dict[str, float] = {
    "artist_affinity": 1.0, "listening_frequency": 1.0, "favourites": 1.0, "genres": 0.5,
    "version_preferences": 0.5, "recency": 1.0, "monitoring_priority": 2.0, "match_confidence": 1.0,
    "collection_requirements": 1.0, "source_reliability": 0.5, "audio_quality": 0.5, "storage_availability": 0.25,
}  # fmt: skip


def weights(db: Session, user: User) -> dict[str, float]:
    """The person's effective weights (listening factors 0 while personalization is off)."""
    not_built("Relevance")


def score(db: Session, user: User, items: list[InboxItem]) -> list[tuple[float, list[InboxReason]]]:
    """A score and reasons for each item, in order (batched: one query per factor, not per item)."""
    not_built("Relevance")


__all__ = ["DEFAULT_WEIGHTS", "score", "weights"]
