"""WD: generated playlists (§53.25): the person's smart playlists Watch keeps (``smart_playlists.generator`` =
``preferences.GENERATED_PLAYLISTS`` key, ``generated_for_id`` the person, ``refresh_hours``). They're ordinary smart
playlists the person can customize; turning one off keeps or deletes it as the person chooses. New Music Videos
links to the videos view (videos aren't tracks).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import not_built


@dataclass(slots=True)
class GeneratedPlaylist:
    key: str  # GENERATED_PLAYLISTS
    label: str
    description: str
    enabled: bool
    playlist_id: uuid.UUID | None
    refresh_hours: int | None
    refreshed_at: datetime | None
    available: bool = True
    reason: str | None = None  # why it can't be generated (a rule field missing …)


def list_generated(db: Session, user: User) -> list[GeneratedPlaylist]:
    """``GET /watch/playlists/generated``: every generated playlist with the person's state."""
    not_built("Generated playlists")


def set_enabled(db: Session, user: User, key: str, enabled: bool, *, keep: bool = True,
                refresh_hours: int | None = None) -> GeneratedPlaylist:  # fmt: skip
    """``PUT /watch/playlists/generated/{key}``: turn one on (create the smart playlist) or off (``keep`` it as an
    ordinary smart playlist, or delete it)."""
    not_built("Generated playlists")


def refresh(db: Session, user: User, key: str) -> GeneratedPlaylist:
    """``POST /watch/playlists/generated/{key}/refresh``."""
    not_built("Generated playlists")


__all__ = ["GeneratedPlaylist", "list_generated", "refresh", "set_enabled"]
