"""QU: what a recording's shared quality profile (QP, ``profiles.effective``) says about upgrade monitoring
(``settings.monitoring``) and masterings (``settings.mastering.preference``).

- ``monitoring.enabled``: the monitoring pass puts the recordings the profile governs that are below their desired
  tier (``tiers.desired_tier``: ``monitoring.target_tier``, else the first preferred tier) on the watchlist (reason
  ``below_target``, ``requested_profile_id`` the profile). Turning it off stops those entries again; entries people
  asked for stay. Only shared profiles do this: a personal profile never creates shared entries (decisions 3).
- ``monitoring.policy``: ``until_preferred`` (search until the desired tier), ``stop_on_acceptable`` (until an
  acceptable or preferred tier), ``preferred_mastering`` (until the desired tier *and* the pinned or preferred
  mastering), ``significant_only`` (offer only significant improvements: :func:`significant`), ``never`` (Sonara
  doesn't watch these recordings on its own: no profile or fallback entries; a person can still ask for one).
- ``monitoring.max_attempts``: the per-recording search cap (None: ``quality.max_search_attempts``).
- ``mastering.preference``: what counts as the wanted mastering (:func:`.verify.mastering_preference`).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from sonara.services.quality.types import EffectiveProfile

POLICIES = ("until_preferred", "stop_on_acceptable", "preferred_mastering", "significant_only", "never")
PREFERENCES = ("keep_current", "original", "remastered", "any")
# QP's improvement codes (``improve.compare``) that make a candidate significant under ``significant_only``: at least
# ``improvement.min_tier_steps`` tiers better, nothing playable owned (or the owned file can't be placed) and a
# candidate at the desired tier, or a damaged or suspected file replaced by a verified one. Same-tier conveniences
# (a format that plays directly, a higher bitrate in the same codec) aren't significant.
SIGNIFICANT_CODES = ("better_tier", "no_current_asset", "current_not_assessable", "integrity_fixed",
                     "verified_replaces_suspected")  # fmt: skip


@dataclass(frozen=True, slots=True)
class Monitoring:
    """A recording's monitoring and mastering settings from its shared profile (the defaults without one)."""

    profile_id: uuid.UUID | None = None
    enabled: bool = False
    policy: str = "until_preferred"
    max_attempts: int | None = None
    preference: str = "keep_current"
    min_tier_steps: int = 1

    @property
    def watches(self) -> bool:
        """Whether the profile puts its recordings on the watchlist."""
        return self.profile_id is not None and self.enabled and self.policy != "never"


DEFAULT = Monitoring()


def _section(settings: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = settings.get(key)
    return value if isinstance(value, Mapping) else {}


def of_settings(profile_id: uuid.UUID | None, settings: Mapping[str, Any] | None) -> Monitoring:
    """The monitoring settings of one profile's validated settings document."""
    if profile_id is None or not settings:
        return DEFAULT
    monitoring, mastering = _section(settings, "monitoring"), _section(settings, "mastering")
    policy = str(monitoring.get("policy") or "until_preferred")
    preference = str(mastering.get("preference") or "keep_current")
    attempts = monitoring.get("max_attempts")
    steps = _section(settings, "improvement").get("min_tier_steps")
    return Monitoring(profile_id=profile_id, enabled=bool(monitoring.get("enabled")),
                      policy=policy if policy in POLICIES else "until_preferred",
                      max_attempts=int(attempts) if isinstance(attempts, int) and attempts > 0 else None,
                      preference=preference if preference in PREFERENCES else "keep_current",
                      min_tier_steps=int(steps) if isinstance(steps, int) and steps > 0 else 1)  # fmt: skip


def of(profile: EffectiveProfile) -> Monitoring:
    """A recording's settings from its effective profile. Only a shared profile counts (a personal or personal
    collection profile drives display and requests, never shared monitoring)."""
    if not profile.shared:
        return DEFAULT
    return of_settings(profile.profile_id, profile.settings)


def for_tracks(db: Session, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Monitoring]:
    """Each recording's settings from its shared effective profile (batched; the defaults without one)."""
    from sonara.services.quality import profiles
    from sonara.services.quality.base import NotSupported

    ids = list(dict.fromkeys(track_ids))
    try:
        found = profiles.effective(db, ids)
    except NotSupported:
        return dict.fromkeys(ids, DEFAULT)
    return {i: of(found[i]) if i in found else DEFAULT for i in ids}


def for_track(db: Session, track_id: uuid.UUID) -> Monitoring:
    return for_tracks(db, [track_id])[track_id]


def attempt_cap(monitoring: Monitoring, server_default: int) -> int:
    """The per-recording search cap: the profile's ``max_attempts``, else the server's."""
    return monitoring.max_attempts or server_default


def significant(improvement: Mapping[str, Any] | None) -> bool:
    """Whether QP's verdict (``Improvement.to_json``) is a significant improvement (:data:`SIGNIFICANT_CODES`)."""
    if not improvement or not improvement.get("eligible"):
        return False
    return any(code in SIGNIFICANT_CODES for code in improvement.get("codes") or ())


__all__ = ["DEFAULT", "POLICIES", "PREFERENCES", "SIGNIFICANT_CODES", "Monitoring", "attempt_cap", "for_track",
           "for_tracks", "of", "of_settings", "significant"]  # fmt: skip
