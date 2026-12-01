"""What one person allows Sonara to do on its own with originals and other versions (§48.10, §48.11, §48.14).

A person's original modes (globally and per version type) come from their discovery preferences once they chose
them, and from the administrator's defaults (settings group ``discovery``) until then. Automatic actions need at
least the person's ``min_confidence`` and never less than the administrator's floor. Automatic acquisitions of
originals and other versions (automatic originals, the originals rule, reverse discovery) count toward a daily
and a weekly limit, each the smaller of the person's and the administrator's. Versions of types the person
excluded in their version preferences are never acted on automatically.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import DownloadJob, User, WishlistItem

MODES = ("disabled", "suggest", "ask", "wishlist", "auto")
# Wishlist origins of acquisitions about recording relationships (an original, another version, a rule's original).
RELATED_ORIGINS = ("original", "reverse", "rule")


@dataclass(slots=True)
class Policy:
    mode: str = "suggest"
    overrides: dict[str, str] = field(default_factory=dict)
    from_server: bool = True  # the person never chose: the administrator's defaults apply
    min_confidence: float = 0.8
    per_day: int = 5
    per_week: int = 20
    excluded: set[str] = field(default_factory=set)
    can_acquire: bool = False
    auto_acquire: bool = False  # administrators' rules may acquire for them
    reverse_enabled: bool = False
    reverse_types: list[str] = field(default_factory=list)
    reverse_max_per_composition: int = 3
    reverse_acquire: bool = False

    def mode_for(self, slugs: Iterable[str]) -> str:
        """The mode for a version with these types (its main type's override, else the global mode)."""
        from sonara.services.versions import detect

        main = detect.main_type(set(slugs))
        if main and self.overrides.get(main) in MODES:
            return str(self.overrides[main])
        return self.mode if self.mode in MODES else "suggest"

    def automatic_mode(self, version_slugs: Iterable[str], candidate_slugs: Iterable[str] = ()) -> str:
        """The mode automatic actions follow: a version (or candidate) of a type the person excluded is never
        acted on by itself (at most suggested)."""
        mode = self.mode_for(version_slugs)
        if (set(version_slugs) | set(candidate_slugs)) & self.excluded and mode not in (
            "disabled",
            "suggest",
        ):
            return "suggest"
        return mode

    @property
    def any_automatic(self) -> bool:
        return self.mode in ("ask", "wishlist", "auto") or any(
            v in ("ask", "wishlist", "auto") for v in self.overrides.values()
        )


def policy(db: Session, user: User) -> Policy:
    from sonara.services.external_discovery import engine
    from sonara.services.versions import prefs as version_prefs

    cfg = engine.config(db)
    prefs = engine.preferences(db, user)
    chosen = bool(getattr(prefs, "original_chosen", False))
    mode = prefs.original_mode if chosen else cfg.default_original_mode
    overrides = dict(prefs.original_overrides or {}) if chosen else dict(cfg.default_original_overrides or {})
    per_week = prefs.auto_per_week if getattr(prefs, "auto_per_week", None) is not None else 20
    return Policy(mode=mode, overrides=overrides, from_server=not chosen,
                  min_confidence=max(float(prefs.min_confidence or 0.8), cfg.min_confidence_floor),
                  per_day=min(int(prefs.auto_per_day), cfg.max_auto_per_day),
                  per_week=min(int(per_week), cfg.max_auto_per_week),
                  excluded=set(version_prefs.load(db, user).excluded_types),
                  can_acquire=user.has_permission("acquisition.request"), auto_acquire=bool(prefs.auto_acquire),
                  reverse_enabled=bool(prefs.reverse_enabled), reverse_types=list(prefs.reverse_types or []),
                  reverse_max_per_composition=int(prefs.reverse_max_per_composition or 3),
                  reverse_acquire=bool(getattr(prefs, "reverse_acquire", False)))  # fmt: skip


def automatic_count(db: Session, user: User | uuid.UUID, days: int) -> int:
    """Automatic acquisitions of originals and other versions requested for this person in the last ``days``
    days, counted when they were requested (the download job), not when the wishlist entry was made."""
    user_id = user if isinstance(user, uuid.UUID) else user.id
    return int(db.scalar(
        select(func.count()).select_from(WishlistItem)
        .join(DownloadJob, DownloadJob.id == WishlistItem.download_job_id)
        .where(WishlistItem.user_id == user_id, WishlistItem.automatic.is_(True),
               WishlistItem.related_track_id.is_not(None), WishlistItem.origin.in_(RELATED_ORIGINS),
               DownloadJob.created_at >= utcnow() - timedelta(days=days))
    ) or 0)  # fmt: skip


def room(db: Session, user: User, p: Policy) -> int:
    """How many more automatic acquisitions of originals and other versions this person has today."""
    return max(0, min(p.per_day - automatic_count(db, user, 1), p.per_week - automatic_count(db, user, 7)))


def automatic_tracks(db: Session) -> set[uuid.UUID]:
    """Recordings Sonara acquired by itself (any automatic request) or as other versions: they never start an
    original search or seed reverse discovery, so one acquisition can't set off another (no chains)."""
    return {t for t in db.scalars(select(WishlistItem.track_id).where(
        WishlistItem.track_id.is_not(None),
        or_(WishlistItem.automatic.is_(True), WishlistItem.origin == "reverse"))) if t}  # fmt: skip
