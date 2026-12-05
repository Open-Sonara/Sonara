"""WP: monitoring profile resolution for Watch (§53.28; decisions "profiles"). Profiles stay ``collection_profiles``
(new keys in ``ProfileSettings``, owned by WP in ``collections/profiles.py``); the official ones stay read-only
(copy to edit, ``POST /collection-profiles/{id}/copy``).

Precedence, highest first: the target's (or follow's) ``overrides`` → the target's / follow's profile → the
collection's profile → the person's default (``preferences.watch.default_profile_id``) → the library defaults → the
server default; administrator limits apply last and are reported in ``Setting.limited``. The output is
``collections.monitoring.Setting(value, source, limited)``; ``source`` names the level (``target``, ``follow``,
``target_profile``, ``follow_profile``, ``collection_profile``, ``default_profile``, ``library``, ``server``).

The per-type ``actions`` map (:data:`~sonara.services.watch.types.DISCOVERY_ACTIONS` per release or version type) is
resolved here; WE, WS and WM apply it with :func:`action_for`.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, CollectionProfile, FollowedArtist, MonitoringTarget, User
from sonara.services.collections.monitoring import Setting
from sonara.services.watch.base import not_built
from sonara.services.watch.types import DiscoveryAction

# Watch's profile keys (added to ProfileSettings by WP); resolve() accepts any ProfileSettings key
WATCH_PROFILE_KEYS = ("actions", "notify", "events", "reminders", "reminder_offsets", "video_policy",
                      "video_kinds", "collaboration_roles", "version_types", "version_confidence", "max_versions",
                      "regions", "refresh_priority", "playlist_behaviour")  # fmt: skip


def resolve(db: Session, user: User, *, follow: FollowedArtist | None = None, target: MonitoringTarget | None = None,
            collection: Collection | None = None, keys: list[str] | None = None) -> dict[str, Setting]:  # fmt: skip
    """The effective settings (all keys, or ``keys``) for one follow, target or collection of the person."""
    not_built("Monitoring profile resolution")


def action_for(settings: dict[str, Setting], discovery_type: str) -> DiscoveryAction:
    """What to do with a discovery of ``discovery_type`` (``album``, ``single``, ``ep``, ``cover``, ``remix``,
    ``video`` …) under resolved settings."""
    not_built("Monitoring profile resolution")


def explain(db: Session, user: User, *, follow_id: uuid.UUID | None = None, target_id: uuid.UUID | None = None,
            collection_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET /collection-profiles/effective``: ``{settings: {key: Setting.out()}, profile_id, chain: [{level,
    profile_id, name}]}``."""
    not_built("Monitoring profile resolution")


def copy(db: Session, user: User, profile_id: uuid.UUID, *, name: str | None = None) -> CollectionProfile:
    """``POST /collection-profiles/{id}/copy``: a personal copy of a profile the person can see (official ones
    included)."""
    not_built("Copying monitoring profiles")


__all__ = ["WATCH_PROFILE_KEYS", "action_for", "copy", "explain", "resolve"]
