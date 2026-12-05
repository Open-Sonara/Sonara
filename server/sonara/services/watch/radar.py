"""WD: Release Radar (§53.24). A smart playlist per person with ``generator = 'release_radar'`` and
``generated_for_id`` the person, built from the existing engines (no new recommendation system): newly released owned
recordings from followed and monitored artists, favourite genres, compositions and preferred versions, with the
person's ``preferences.watch.radar`` settings (server defaults ``watch.radar_*``). Unavailable suggestions are shown
beside it, never as entries (WX21). Weekly snapshots (off by default) are ``playlists.kind = 'snapshot'`` copies kept
``snapshot_weeks`` (``watch.snapshot_keep_weeks``); :func:`cleanup_snapshots` is called by ``watch.cleanup``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import not_built
from sonara.services.watch.types import InboxReason


@dataclass(slots=True)
class RadarView:
    """``GET /watch/radar``."""

    enabled: bool
    playlist_id: uuid.UUID | None  # the smart playlist (open it in the player)
    refreshed_at: datetime | None
    next_refresh_at: datetime | None
    entries: list[dict[str, Any]] = field(default_factory=list)  # [{track_id, title, artist, reasons}]
    suggestions: list[dict[str, Any]] = field(
        default_factory=list
    )  # not playable: [{release_group_id, title, …}]
    settings: dict[str, Any] = field(default_factory=dict)  # effective (person's over server defaults)
    reasons: list[InboxReason] = field(default_factory=list)


def get(db: Session, user: User) -> RadarView:
    """The person's Radar (``enabled`` false and no playlist until they turn it on)."""
    not_built("Release Radar")


def refresh(db: Session, user: User) -> RadarView:
    """``POST /watch/radar/refresh``: rebuild now (rate limited)."""
    not_built("Release Radar")


def run_due(db: Session) -> dict[str, int]:
    """``watch.radar``: refresh generated playlists whose ``refresh_hours`` passed, take weekly snapshots."""
    not_built("Release Radar")


def snapshots(db: Session, user: User) -> list[dict[str, Any]]:
    """``GET /watch/radar/snapshots``: ``[{playlist_id, week, entries}]``, newest first."""
    not_built("Radar snapshots")


def cleanup_snapshots(db: Session, *, keep_weeks: int) -> int:
    """Delete snapshot playlists older than each person's ``snapshot_weeks`` (default ``keep_weeks``). Returns the
    playlists deleted. Never touches other playlists."""
    not_built("Radar snapshots")


__all__ = ["RadarView", "cleanup_snapshots", "get", "refresh", "run_due", "snapshots"]
