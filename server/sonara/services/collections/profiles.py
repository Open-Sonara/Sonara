"""B2 (monitoring): reusable collection profiles (§51.22). ``collection_profiles.settings`` is validated here and
never holds credentials, storage secrets or server-specific ids (storage location ids are stripped on export).
Personal profiles belong to their owner; system profiles (``owner_id`` null, ``collections.manage``) are shared
server-wide; the official examples (Casual Listener, Album Collector, Audiophile, Nightcore Enthusiast,
Completionist, Cloud Streaming Collection, Minimal Storage) have an ``official_key`` and are read-only. Imported and
template profiles arrive with automatic acquisition off and ``needs_review`` (portable like Flow's workflows).
:func:`get_visible` is shared (the core uses it) and implemented.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.models import CollectionProfile, User
from sonara.services.collections.base import not_built


def get_visible(db: Session, user: User, profile_id: uuid.UUID) -> CollectionProfile:
    """A profile the user may apply: their own, or a system profile. 404 otherwise."""
    profile = db.get(CollectionProfile, profile_id)
    if profile is None or (profile.scope != "system" and profile.owner_id != user.id):
        raise NotFound("Profile not found.")
    return profile


def list_profiles(db: Session, user: User) -> list[dict[str, Any]]:
    """``GET /collection-profiles``: system profiles (official first) and the user's own."""
    not_built("Collection profiles")


def get(db: Session, user: User, profile_id: uuid.UUID) -> dict[str, Any]:
    """``GET /collection-profiles/{id}``."""
    not_built("Collection profiles")


def create(db: Session, user: User, values: dict[str, Any]) -> CollectionProfile:
    """``POST /collection-profiles``: ``{name, description, scope (personal | system), settings}``."""
    not_built("Collection profiles")


def update(db: Session, user: User, profile_id: uuid.UUID, values: dict[str, Any]) -> CollectionProfile:
    """``PATCH /collection-profiles/{id}`` (official profiles are read-only)."""
    not_built("Collection profiles")


def delete(db: Session, user: User, profile_id: uuid.UUID) -> None:
    """``DELETE /collection-profiles/{id}``: collections and follows using it keep their settings (profile unset)."""
    not_built("Collection profiles")


def apply(db: Session, user: User, profile_id: uuid.UUID, targets: dict[str, Any]) -> dict[str, Any]:
    """``POST /collection-profiles/{id}/apply``: apply to artists, releases, collections or the library
    (``{artist_ids, album_ids, collection_ids, library}``)."""
    not_built("Applying profiles")


def export_portable(db: Session, user: User, profile_id: uuid.UUID) -> dict[str, Any]:
    """``GET /collection-profiles/{id}/export``: a portable profile (no ids, no secrets)."""
    not_built("Exporting profiles")


def parse_portable(content: Any) -> dict[str, Any]:
    """Check a portable profile (template kind ``collection_profile``); 422 when this server can't read it."""
    not_built("Collection profile templates")


def import_portable(db: Session, user: User, content: Any, *, origin: str = "import",
                    name: str | None = None) -> tuple[CollectionProfile, dict[str, Any]]:  # fmt: skip
    """``POST /collection-profiles/import`` and templates: a new personal profile, automatic acquisition off,
    ``needs_review``; returns it and the review (what was turned off or stripped)."""
    not_built("Importing profiles")


def ensure_official(db: Session) -> int:
    """Create or update the read-only official example profiles; returns how many changed."""
    not_built("Official profiles")
