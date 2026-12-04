"""B1 (identity): completeness (§51.6, §51.13, §51.36). Independent measures (ownership, playback availability,
quality compliance, originals, alternatives, videos, cloud replication) over eligible requirements; excluded ones
leave the denominator; no eligible requirement means "not applicable", never 100 %. Owned-but-unavailable recordings
stay owned (storage outages never make anything missing). Writes the cached counts on ``collections`` and the
library-wide ``release_edition_stats``; emits ``collection.completed`` / ``collection.incomplete`` and
``album.completed`` / ``album.incomplete`` on transitions only. Restricted people get counts computed for them
(stored aggregates bypass content restrictions, trap T9).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, User
from sonara.services.collections.base import not_built


def statistics(db: Session, user: User, collection: Collection) -> dict[str, Any]:
    """``GET /collections/{id}/statistics``: ``{ownership, playable, quality, originals, alternatives, videos,
    replication}``, each ``{eligible, satisfied, percent (null: not applicable)}``, plus ``provisional``,
    ``estimated_bytes`` (labelled estimated) and ``computed_at``."""
    not_built("Collection statistics")


def recompute(db: Session, collection: Collection) -> dict[str, Any]:
    """Recount a collection's requirements into its cached statistics and emit transition events."""
    not_built("Completeness")


def album_completeness(db: Session, user: User, album_id: uuid.UUID) -> dict[str, Any]:
    """``GET /albums/{id}/completeness``: the owned album against its edition's tracklist: ``{edition, expected,
    owned, missing, completion, provisional, issues: [missing_track, missing_disc, missing_bonus, wrong_number,
    wrong_disc, duplicate, wrong_version, wrong_release, unavailable, unverified, quality]}``."""
    not_built("Album completeness")


def album_missing(db: Session, user: User, album_id: uuid.UUID) -> list[dict[str, Any]]:
    """``GET /albums/{id}/missing``: the positions of the album's edition that no owned recording satisfies."""
    not_built("Missing album tracks")


def refresh_edition_stats(db: Session, *, limit: int = 500) -> int:
    """Recompute dirty ``release_edition_stats`` rows (``dirty``), at most ``limit``; returns how many."""
    not_built("Edition statistics")
