"""WM: external playlist monitoring (§53.21) over ``source_subscriptions``. Sync runs record additions, removals,
reorders, newly available recordings, metadata changes and replaced recordings (``source_sync_runs`` counters and
``subscription_entries`` fields from migration 0069); ``notify_changes`` sends ``watch.playlist_changed`` (user
scope). Behaviours (:data:`BEHAVIOURS`): notify, import new entries, wishlist eligible ones (acquisition mode
``wishlist``), authorized acquisition through the shared limiter, sync into an existing playlist, keep a separate
discovery playlist (``discovery_playlist_id``). Removals never delete owned media; destructive sync only with the
existing ``removal_policy``. Spotify stays per owner (own and collaborative playlists only).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import SourceSubscription, SourceSyncRun, User
from sonara.services.watch.base import Page, not_built
from sonara.services.watch.types import InboxItem

BEHAVIOURS = ("notify", "import", "wishlist", "acquire", "sync", "discovery_playlist")
CHANGE_KINDS = ("added", "removed", "reordered", "newly_available", "metadata_changed", "replaced")


@dataclass(slots=True)
class WatchedPlaylist:
    """A person's external playlist subscription as Watch shows it."""

    subscription_id: uuid.UUID
    name: str
    provider: str
    entries: int
    notify_changes: bool
    acquisition_mode: str
    playlist_id: uuid.UUID | None
    discovery_playlist_id: uuid.UUID | None
    last_synced_at: datetime | None
    last_changes: dict[str, int] = field(default_factory=dict)  # CHANGE_KINDS -> count, the last sync
    limits: str | None = None  # plain words about what the provider allows (Spotify: own playlists only)


@dataclass(slots=True)
class PlaylistChange:
    """One sync run's changes."""

    run_id: uuid.UUID
    at: datetime
    counts: dict[str, int]
    items: list[dict[str, Any]] = field(default_factory=list)  # [{kind, title, artist, position, entry_id}]


def list_watched(
    db: Session, user: User, *, limit: int = 50, cursor: str | None = None
) -> Page[WatchedPlaylist]:
    """``GET /watch/playlists/external``: the person's playlist subscriptions."""
    not_built("External playlist monitoring")


def update(db: Session, user: User, subscription_id: uuid.UUID, changes: dict[str, Any]) -> WatchedPlaylist:
    """``PATCH /watch/playlists/external/{id}``: ``notify_changes``, ``acquisition_mode``, ``discovery_playlist``
    (bool: create or stop the separate playlist), ``playlist_id``."""
    not_built("External playlist monitoring")


def changes(db: Session, user: User, subscription_id: uuid.UUID, *, limit: int = 20,
            cursor: str | None = None) -> Page[PlaylistChange]:  # fmt: skip
    """``GET /watch/playlists/external/{id}/changes``: change history, newest first."""
    not_built("External playlist monitoring")


def after_sync(db: Session, subscription: SourceSubscription, run: SourceSyncRun) -> None:
    """Called by ``services/subscriptions.py`` after each sync run (WM wires it): classify, notify, apply
    behaviours."""
    not_built("External playlist monitoring")


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``playlists`` (kind ``playlist_change``, key ``entry:<id>``)."""
    not_built("Playlist changes in the Discovery Inbox")


__all__ = ["BEHAVIOURS", "CHANGE_KINDS", "PlaylistChange", "WatchedPlaylist", "after_sync", "changes", "inbox_items",
           "list_watched", "update"]  # fmt: skip
