"""B2 (monitoring): monitoring modes and their inheritance (§51.11, §51.23, §51.24). Following an artist *is*
monitoring with a mode: ``followed_artists`` carries ``monitoring`` (``disabled`` keeps today's follow), the profile,
release types, existing/future/alternatives/videos flags and the acquisition mode; monitored releases are collections
of kind ``release_group`` with a preferred edition. Effective settings resolve server default (settings group
``collections``) → library default → profile → artist or release override, and report where each value came from.
Monitoring is off unless ``collections.monitoring_enabled``; limits ``max_monitored_artists_per_user`` /
``max_monitored_releases_per_user`` apply. Unmonitoring never deletes music.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, User
from sonara.services.collections.base import not_built


def check_collection_mode(db: Session, user: User, collection: Collection, mode: str) -> None:
    """Called by the core before a collection's ``monitoring`` changes to ``mode`` (not ``disabled``): refuse when
    monitoring is off on the server, the mode doesn't fit the kind, or a limit is reached."""
    not_built("Collection monitoring")


def artist_monitoring(db: Session, user: User, artist_id: uuid.UUID) -> dict[str, Any]:
    """``GET /artists/{id}/monitoring``: the user's follow and monitoring of a library artist, the effective settings
    and the source of each (``server``, ``library``, ``profile``, ``artist``)."""
    not_built("Artist monitoring")


def monitor_artist(db: Session, user: User, artist_id: uuid.UUID, settings: dict[str, Any]) -> dict[str, Any]:
    """``POST /artists/{id}/monitor``: follow (if needed) and monitor with ``settings`` (``mode``, ``profile_id``,
    ``release_types``, ``existing``, ``future``, ``alternatives``, ``videos``, ``acquisition_mode``). Emits
    ``artist.monitoring_enabled``."""
    not_built("Artist monitoring")


def update_artist(db: Session, user: User, artist_id: uuid.UUID, settings: dict[str, Any]) -> dict[str, Any]:
    """``PATCH /artists/{id}/monitoring``: change some monitoring settings."""
    not_built("Artist monitoring")


def unmonitor_artist(db: Session, user: User, artist_id: uuid.UUID) -> None:
    """``DELETE /artists/{id}/monitor``: monitoring back to ``disabled`` (the follow stays). Emits
    ``artist.monitoring_disabled``; nothing acquired is removed."""
    not_built("Artist monitoring")


def monitored_artists(db: Session, user: User, *, limit: int = 50,
                      cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /me/monitored-artists``: the user's monitored artists with their effective mode and last refresh."""
    not_built("Artist monitoring")


def monitor_release(db: Session, user: User, album_id: uuid.UUID, settings: dict[str, Any]) -> Collection:
    """``POST /albums/{id}/monitor``: a ``release_group`` collection for the album's release group, with the
    preferred edition (``settings``: ``preferred_edition_id``, ``mode``, ``acquisition_mode``, ``profile_id``)."""
    not_built("Release monitoring")


def unmonitor_release(db: Session, user: User, album_id: uuid.UUID) -> None:
    """``DELETE /albums/{id}/monitor``: stop monitoring the album's release group (the collection is archived)."""
    not_built("Release monitoring")


def upcoming(db: Session, user: User, *, limit: int = 50,
             cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /releases/upcoming``: announced releases of the user's monitored artists (placeholders, never
    available recordings)."""
    not_built("Upcoming releases")


def preferences(db: Session, user: User) -> dict[str, Any]:
    """``GET /me/collection-preferences``: the user's digest frequency, enrollment rules and default profile."""
    not_built("Collection preferences")


def set_preferences(db: Session, user: User, values: dict[str, Any]) -> dict[str, Any]:
    """``PUT /me/collection-preferences``."""
    not_built("Collection preferences")
