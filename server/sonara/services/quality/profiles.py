"""QP: quality profiles (§52.10, §52.14) and the effective profile of a recording (decisions 2, 3).

``quality_profiles.settings`` is validated here (:func:`validate_settings`): ordered ``tiers`` with per-codec rules
(codec families, bitrate floors compared only within a codec, sample rate and bit depth ranges, lossless or verified
lossless, channels; each tier has ``key``, ``label``, ``kind`` of ``TIER_KINDS``), ``fallback`` (``mode`` of
:data:`FALLBACK_MODES`), ``monitoring``, ``improvement``, ``mastering``, ``integrity_min``, ``authenticity_min``,
``replacement`` (one of ``QualityReplacement``) and ``retention`` (a backup retention policy reference). The top-level
keys are :data:`SETTINGS_KEYS`. ``version`` bumps on every change. Personal profiles (``scope`` "personal",
``owner_id``) need ``quality.use``; system ones ``quality.manage``. Officials (:data:`OFFICIAL_KEYS`, ``official_key``
set, ``origin`` "official") are read-only and editable as copies. Imported and template profiles carry
``needs_review`` until a person reviews them, and aren't used for decisions meanwhile.

Resolution (:func:`effective`): track → album → artist (primary) → genre (assignment priority, then genre name) →
library root → server default, whole profile, ``{profile, source, limited}`` like ``collections/monitoring.py``.
Only shared levels (``EffectiveProfile.shared``) drive shared replacement; a person's own profile and collection
profiles drive compliance display and upgrade requests only.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built
from sonara.services.quality.types import EffectiveProfile

if TYPE_CHECKING:
    from sonara.models import QualityProfile, User

OFFICIAL_KEYS = (
    "strict_audiophile",
    "flexible_audiophile",
    "balanced_listener",
    "storage_efficient",
    "original_preservation",
    "archival",
    "hybrid_cloud",
    "data_saver",
)
SETTINGS_KEYS = ("tiers", "fallback", "monitoring", "improvement", "mastering", "integrity_min", "authenticity_min",
                 "replacement", "retention")  # fmt: skip
# §52.12's fallback behaviours, as ``settings.fallback.mode``.
FALLBACK_MODES = ("strict", "acceptable", "temporary", "ask", "best_available", "existing_only")
# Collections' official profiles reference these quality officials (decisions 13).
COLLECTION_OFFICIALS = {"audiophile": "flexible_audiophile", "minimal_storage": "storage_efficient",
                        "cloud_streaming": "hybrid_cloud"}  # fmt: skip


def validate_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """The normalized settings document; ``ValidationFailed`` with field paths (``settings.tiers.0.codecs`` …)."""
    not_built("Quality profiles")


def default_settings(db: Session) -> dict[str, Any]:
    """A new profile's settings, its codec order seeded from ``audio.preferred_formats`` (QM29)."""
    not_built("Quality profiles")


def ensure_official(db: Session) -> None:
    """Create or update the eight official profiles (idempotent; called at startup and before listing)."""
    not_built("Quality profiles")


def visible(db: Session, user: User) -> list[QualityProfile]:
    """Officials, system profiles and the user's own personal ones."""
    not_built("Quality profiles")


def get(db: Session, user: User, profile_id: uuid.UUID) -> QualityProfile:
    """A profile the user may see; 404 otherwise."""
    not_built("Quality profiles")


def create(db: Session, user: User, *, name: str, settings: dict[str, Any], scope: str = "personal",
           description: str | None = None) -> QualityProfile:  # fmt: skip
    """A new profile (``scope`` "system" needs ``quality.manage``); history ``profile_created``."""
    not_built("Quality profiles")


def update(db: Session, user: User, profile: QualityProfile, *, name: str | None = None,
           description: str | None = None, settings: dict[str, Any] | None = None) -> QualityProfile:  # fmt: skip
    """Change a profile (officials are read-only: 409), bump ``version``, mark the recordings it governs dirty
    (``status.mark_all_dirty(db, profile_id=…)``); history ``profile_changed``."""
    not_built("Quality profiles")


def delete(db: Session, user: User, profile: QualityProfile) -> None:
    """Delete a non-official profile (its assignments go; affected status rows dirty); history ``profile_deleted``."""
    not_built("Quality profiles")


def copy(db: Session, user: User, profile: QualityProfile, *, name: str | None = None,
         scope: str = "personal") -> QualityProfile:  # fmt: skip
    """An editable copy (of an official, typically)."""
    not_built("Quality profiles")


def review(db: Session, user: User, profile: QualityProfile) -> QualityProfile:
    """Mark an imported or template profile reviewed (``needs_review`` false, ``reviewed_at``)."""
    not_built("Quality profiles")


def export_portable(profile: QualityProfile) -> dict[str, Any]:
    """The portable form (template kind ``quality_profile``'s ``content``): ``{"format": "sonara.quality_profile",
    "version": 1, "name", "description", "settings"}``, ids stripped."""
    not_built("Quality profiles")


def parse_portable(content: dict[str, Any]) -> dict[str, Any]:
    """Check a portable profile (``templates.validate`` for kind ``quality_profile``); 422 when this server can't read
    it. Returns the validated settings."""
    not_built("Quality profiles")


def import_portable(db: Session, user: User, content: dict[str, Any], *, origin: str = "import",
                    name: str | None = None) -> tuple[QualityProfile, dict[str, Any]]:  # fmt: skip
    """Create a personal profile from a portable one, ``needs_review`` true; returns (profile, review) like
    ``collections.profiles.import_portable`` (the review says what was stripped or turned off, with
    ``needs_review``; ``templates.apply`` calls it with origin "template")."""
    not_built("Quality profiles")


def preview(db: Session, user: User, settings: dict[str, Any], *, sample: int = 2000) -> dict[str, Any]:
    """How the library would classify under ``settings`` (``POST /quality/profiles/preview``): counts per tier and
    compliance over up to ``sample`` recordings, ``{"counts", "not_assessable", "sampled", "total"}`` (honest
    counts: not assessable is its own number)."""
    not_built("Quality profiles")


def effective(db: Session, track_ids: list[uuid.UUID], *, user: User | None = None,
              collection_id: uuid.UUID | None = None) -> dict[uuid.UUID, EffectiveProfile]:  # fmt: skip
    """The effective profile per track (every id present; ``EffectiveProfile.none()`` when nothing applies). With
    ``user``, the person's own personal profile wins for display (``shared`` false); with ``collection_id``, the
    collection's quality profile (``shared`` only for a system collection). Batched: a few queries for any number of
    tracks."""
    not_built("Quality profiles")


__all__ = [
    "COLLECTION_OFFICIALS",
    "FALLBACK_MODES",
    "OFFICIAL_KEYS",
    "SETTINGS_KEYS",
    "copy",
    "create",
    "default_settings",
    "delete",
    "effective",
    "ensure_official",
    "export_portable",
    "get",
    "import_portable",
    "parse_portable",
    "preview",
    "review",
    "update",
    "validate_settings",
    "visible",
]
