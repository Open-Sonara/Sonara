"""WS: credit-role targets, collaborations and artist activity (§53.17, §53.18). Roles are opt-in per target or
profile (:data:`ROLES`); MusicBrainz browses with strict page caps. Compilation appearances and uploader channels are
kept apart from real involvement (never attribute an uploader's activity to a performer). A monitored artist on
someone else's release becomes a change event of type ``collaboration`` + ``watch.collaboration_discovered``;
collaborators are proposed in the Discovery Inbox (kind ``artist_proposal``), never monitored automatically.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import ExternalCatalogReference, MonitoringTarget, User
from sonara.services.watch.base import not_built
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import InboxItem, ReleaseSummary, RequestBudget

ROLES = ("featured", "remixer", "producer", "composer", "lyricist", "writer", "performer", "vocalist",
         "instrumentalist", "arranger", "conductor", "mixer", "engineer")  # fmt: skip


@dataclass(slots=True)
class ArtistActivity:
    """What WX's artist panel shows about an artist's activity (§53.18), for one person."""

    releases: list[ReleaseSummary] = field(default_factory=list)  # their own, newest first
    appearances: list[dict[str, Any]] = field(default_factory=list)  # [{release_group_id, title, role, date}]
    compilations: list[dict[str, Any]] = field(default_factory=list)  # kept apart from involvement
    collaborators: list[dict[str, Any]] = field(
        default_factory=list
    )  # [{musicbrainz_artist_id, name, count}]
    roles_watched: list[str] = field(default_factory=list)  # the person's credit-role target's roles
    checked_at: datetime | None = None


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"musicbrainz_artist_id"}`` or ``{"artist_id"}``; ``filters``: ``{"roles": [ROLES]}`` (at
    least one)."""
    not_built("Credit monitoring")


def check(
    db: Session, ref: ExternalCatalogReference, targets: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Browse the artist's relationships for the watched roles; record collaborations; returns new matches."""
    not_built("Credit monitoring")


def activity(db: Session, user: User, *, artist_id: uuid.UUID | None = None,
             musicbrainz_artist_id: uuid.UUID | None = None) -> ArtistActivity:  # fmt: skip
    """``GET /watch/artist-activity``: an artist's activity from stored data only (no provider request)."""
    not_built("Artist activity")


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``collaborations``: the person's monitored artists on other releases (kind
    ``collaboration``) and proposed collaborators (kind ``artist_proposal``, key ``artist:<mbid>``)."""
    not_built("Collaborations in the Discovery Inbox")


__all__ = ["ROLES", "ArtistActivity", "activity", "check", "inbox_items", "prepare"]
