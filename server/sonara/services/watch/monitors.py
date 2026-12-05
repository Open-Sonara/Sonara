"""WE: following and monitoring by catalog identity (§53.4; decisions 1, 2, 16). Following and monitoring are
independent on the same ``followed_artists`` row: ``followed`` (Discover, following lists, ``artist.followed``) and
``monitoring`` (the Collections mode; ``disabled`` = not monitored). A row exists while either is on; unfollowing
never stops monitoring and stopping monitoring never unfollows. An artist needs no library row: the identity is the
MusicBrainz artist (or provider + external id), ``artist_id`` is optional (WC5, WC6, WC29).

Personal following needs ``library.stream``; monitoring needs ``collections.use`` (checked here, not only in routes).
Caps: ``watch.max_followed_artists_per_user`` for follows, ``collections.max_monitored_artists_per_user`` /
``max_monitored_releases_per_user`` for monitoring (:func:`usage.check_cap`). Nothing here deletes music.

History (``watch/history.record``): ``followed``, ``unfollowed``, ``monitoring_paused``, ``monitoring_resumed`` (plus
Collections' ``artist_monitored``/``artist_unmonitored``). Events: ``artist.followed`` (user),
``artist.monitoring_enabled``/``_disabled`` (user), ``watch.monitoring_paused``/``_resumed`` (user). Real-time
``watch.monitoring_changed`` to the person.

The existing routes keep working on top of this: ``/me/following`` (Discover), ``/artists/{id}/monitor*``,
``/albums/{id}/monitor*``, ``/me/monitored-*``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from sonara.models import Collection, CollectionJob, User
from sonara.services.watch.base import Page, not_built

MonitoringState = Literal["off", "active", "paused"]


@dataclass(slots=True)
class ArtistIdentity:
    """Who to follow or monitor: a library artist, a MusicBrainz artist, or a provider's artist (at least one).
    ``name`` is required when there is no library artist."""

    artist_id: uuid.UUID | None = None
    musicbrainz_artist_id: uuid.UUID | None = None
    provider: str | None = None
    external_id: str | None = None
    name: str | None = None


@dataclass(slots=True)
class FollowView:
    """A person's ``followed_artists`` row as Watch shows it (``id`` is the row's id, the follow id in routes)."""

    id: uuid.UUID
    name: str
    artist_id: uuid.UUID | None
    musicbrainz_artist_id: uuid.UUID | None
    provider: str | None
    external_id: str | None
    artwork_url: str | None
    in_library: bool
    followed: bool
    followed_at: datetime | None
    notify: bool
    monitoring: str  # the Collections mode; "disabled" = not monitored
    monitoring_state: MonitoringState
    monitoring_paused_reason: str | None  # person, cap
    monitoring_started_at: datetime | None
    profile_id: uuid.UUID | None
    collection_id: uuid.UUID | None
    acquisition_mode: str
    last_checked_at: datetime | None  # the artist reference's checked_at (last successful check)
    next_check_at: datetime | None


def list_follows(db: Session, user: User, *, followed: bool | None = None, monitored: bool | None = None,
                 paused: bool | None = None, q: str | None = None, limit: int = 50,
                 cursor: str | None = None) -> Page[FollowView]:  # fmt: skip
    """The person's follows and monitored artists (filters combine), by name. Only their own rows."""
    not_built("Watch artist lists")


def get_follow(db: Session, user: User, follow_id: uuid.UUID) -> FollowView:
    """One of the person's rows (NotFound for anyone else's)."""
    not_built("Watch artist lists")


def follow(db: Session, user: User, identity: ArtistIdentity, *, monitor: bool = False,
           settings: dict[str, Any] | None = None) -> FollowView:  # fmt: skip
    """Follow an artist (``followed`` true, ``followed_at`` now); with ``monitor`` also start monitoring with
    ``settings`` (the ``MonitorIn`` keys; needs ``collections.use``). Idempotent per identity. Emits
    ``artist.followed``; records ``followed``; asks WN for reminders of upcoming releases
    (``reminders.ensure_for_follow``, NotSupported tolerated)."""
    not_built("Following by catalog identity")


def monitor(db: Session, user: User, identity: ArtistIdentity, settings: dict[str, Any]) -> FollowView:
    """Monitor an artist without following (a new row has ``followed`` false; an existing follow stays followed).
    Needs ``collections.use``; within the monitoring cap."""
    not_built("Monitoring by catalog identity")


def update(db: Session, user: User, follow_id: uuid.UUID, changes: dict[str, Any]) -> FollowView:
    """Change ``followed``, ``notify``, ``profile_id`` or the monitoring settings (``MonitorPatch`` keys). Turning
    both following and monitoring off deletes the row (returns the last state)."""
    not_built("Watch artist settings")


def unfollow(db: Session, user: User, follow_id: uuid.UUID) -> FollowView | None:
    """Stop following; monitoring continues. None when the row went away (it wasn't monitored)."""
    not_built("Unfollowing without stopping monitoring")


def stop_monitoring(db: Session, user: User, follow_id: uuid.UUID) -> FollowView | None:
    """Stop monitoring; the follow stays. None when the row went away (it wasn't followed)."""
    not_built("Stopping monitoring without unfollowing")


def pause(db: Session, user: User, follow_id: uuid.UUID) -> FollowView:
    """Pause monitoring (``monitoring_paused_reason`` person): no refreshes, no notifications, nothing removed.
    Emits ``watch.monitoring_paused``."""
    not_built("Pausing monitoring")


def resume(db: Session, user: User, follow_id: uuid.UUID) -> FollowView:
    """Resume monitoring the person paused (a cap pause resumes only when there's room). Emits
    ``watch.monitoring_resumed``."""
    not_built("Resuming monitoring")


def remove(db: Session, user: User, follow_id: uuid.UUID) -> None:
    """Stop following and monitoring (the row goes; nothing acquired is removed)."""
    not_built("Removing a follow")


def refresh(db: Session, user: User, follow_id: uuid.UUID) -> CollectionJob | dict[str, Any]:
    """Refresh this artist's catalog soon (rate limited like ``/artists/{id}/refresh-discography``): a ``refresh``
    collection job (``params.follow_id``), or ``{"refreshed_at": …}`` when it was just refreshed. Answers 202."""
    not_built("Refreshing a followed artist")


def monitor_release(db: Session, user: User, release_group_id: uuid.UUID,
                    settings: dict[str, Any]) -> Collection:  # fmt: skip
    """Monitor any release group (owned or not): its ``release_group`` collection (``ReleaseMonitorIn`` keys).
    Needs ``collections.use``; within ``max_monitored_releases_per_user``."""
    not_built("Monitoring a release")


def unmonitor_release(db: Session, user: User, release_group_id: uuid.UUID) -> None:
    """Stop monitoring a release group (the collection is archived; nothing acquired is removed)."""
    not_built("Monitoring a release")


def pause_release(db: Session, user: User, release_group_id: uuid.UUID) -> Collection:
    """Pause a monitored release (its collection's state ``paused``)."""
    not_built("Pausing a release")


def resume_release(db: Session, user: User, release_group_id: uuid.UUID) -> Collection:
    """Resume a paused monitored release."""
    not_built("Pausing a release")


def refresh_release(db: Session, user: User, release_group_id: uuid.UUID) -> CollectionJob | dict[str, Any]:
    """Refresh one release group's catalog references soon (202 + a ``refresh`` job of its collection, or
    ``{"refreshed_at": …}``). Needs ``collections.use``."""
    not_built("Refreshing a release")


def enrollment_candidates(db: Session, user: User, *, rules: dict[str, Any] | None = None,
                          limit: int = 50) -> list[dict[str, Any]]:  # fmt: skip
    """Preview automatic enrollment for the person (``collections/enroll.candidates``, extended rules: listening
    duration, statistics favourite, artist followed, recommendation approved, Flow): ``[{artist_id,
    musicbrainz_artist_id, name, rule, reason, action: enroll|propose|over_limit}]``. Nothing is enrolled."""
    not_built("Enrollment previews")


__all__ = [
    "ArtistIdentity",
    "FollowView",
    "enrollment_candidates",
    "follow",
    "get_follow",
    "list_follows",
    "monitor",
    "monitor_release",
    "pause",
    "pause_release",
    "refresh",
    "refresh_release",
    "remove",
    "resume",
    "resume_release",
    "stop_monitoring",
    "unfollow",
    "unmonitor_release",
    "update",
]
