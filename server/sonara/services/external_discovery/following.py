"""Followed artists (for new releases) and administrators' automatic acquisition rules."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    DiscoveryAcquisitionRule,
    DiscoveryCandidate,
    FollowedArtist,
    User,
    WishlistItem,
)
from sonara.services.library.text import fold

logger = logging.getLogger(__name__)
MAX_FOLLOWED = 500
RULE_KINDS = ("recommendations", "followed_releases", "genres", "originals")
RULE_SECTIONS = {"recommendations": ("new_for_you", "discovery_mix", "hidden_gems"),
                 "followed_releases": ("new_releases", "this_week"), "genres": ("trending_genres",)}  # fmt: skip


def following(db: Session, user: User) -> list[FollowedArtist]:
    return list(
        db.scalars(
            select(FollowedArtist).where(FollowedArtist.user_id == user.id).order_by(FollowedArtist.name)
        )
    )


def follow(db: Session, user: User, *, name: str | None = None, artist_id: uuid.UUID | None = None,
           provider: str | None = None, external_id: str | None = None, artwork_url: str | None = None) -> FollowedArtist:  # fmt: skip
    if artist_id is not None:
        artist = db.get(Artist, artist_id)
        if artist is None:
            raise NotFound("Artist not found.")
        name = artist.name
    if not name or not name.strip():
        raise ValidationFailed({"name": ["enter an artist"]})
    key = fold(name)[:300]
    existing = db.scalar(
        select(FollowedArtist).where(FollowedArtist.user_id == user.id, FollowedArtist.name_key == key)
    )
    if existing is not None:
        return existing
    if (db.scalar(select(func.count()).where(FollowedArtist.user_id == user.id)) or 0) >= MAX_FOLLOWED:
        raise Conflict(f"You can follow at most {MAX_FOLLOWED} artists.")
    if artist_id is None:
        artist_id = db.scalar(select(Artist.id).where(Artist.name_normalized == key).limit(1))
    row = FollowedArtist(user_id=user.id, name=name.strip()[:300], name_key=key, artist_id=artist_id,
                         provider=provider, external_id=(external_id or None) and external_id[:200],
                         artwork_url=artwork_url if artwork_url and artwork_url.startswith("https://") else None)  # fmt: skip
    db.add(row)
    db.flush()
    _library_changed(db, user)
    return row


def _library_changed(db: Session, user: User) -> None:
    """Followed artists are listed in Your Library: refresh it on the user's devices."""
    from sonara.services import events

    events.after_commit(db, [user.id], "workspace.updated", {"what": "library"})


def unfollow(db: Session, user: User, followed_id: uuid.UUID) -> None:
    row = db.get(FollowedArtist, followed_id)
    if row is None or row.user_id != user.id:
        raise NotFound("You don't follow this artist.")
    db.delete(row)
    db.flush()
    _library_changed(db, user)


# --- automatic acquisition rules ------------------------------------------------------------------------------


def rules(db: Session) -> list[DiscoveryAcquisitionRule]:
    return list(db.scalars(select(DiscoveryAcquisitionRule).order_by(DiscoveryAcquisitionRule.created_at)))


def _config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    limit = config.get("limit_per_week", 10)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValidationFailed({"config.limit_per_week": ["1-100"]})
    out: dict[str, Any] = {"limit_per_week": limit}
    if kind == "genres":
        genres = [g.strip()[:100] for g in config.get("genres") or [] if isinstance(g, str) and g.strip()]
        if not genres:
            raise ValidationFailed({"config.genres": ["choose at least one genre"]})
        out["genres"] = genres[:20]
    min_score = config.get("min_score", 0.0)
    if isinstance(min_score, int | float) and not isinstance(min_score, bool):
        out["min_score"] = float(min_score)
    return out


def create_rule(
    db: Session, user: User, *, name: str, kind: str, config: dict[str, Any], enabled: bool
) -> DiscoveryAcquisitionRule:
    if kind not in RULE_KINDS:
        raise ValidationFailed({"kind": [f"one of {', '.join(RULE_KINDS)}"]})
    row = DiscoveryAcquisitionRule(name=(name.strip() or kind)[:100], kind=kind, config=_config(kind, config),
                                   enabled=enabled, created_by_id=user.id)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def update_rule(
    db: Session, rule: DiscoveryAcquisitionRule, fields: dict[str, Any]
) -> DiscoveryAcquisitionRule:
    if fields.get("name"):
        rule.name = str(fields["name"]).strip()[:100]
    if fields.get("config") is not None:
        rule.config = _config(rule.kind, fields["config"])
    if fields.get("enabled") is not None:
        rule.enabled = bool(fields["enabled"])
    db.flush()
    return rule


def get_rule(db: Session, rule_id: uuid.UUID) -> DiscoveryAcquisitionRule:
    row = db.get(DiscoveryAcquisitionRule, rule_id)
    if row is None:
        raise NotFound("Rule not found.")
    return row


def run_rule(db: Session, rule: DiscoveryAcquisitionRule) -> dict[str, int]:
    """Acquire eligible discoveries for people who allow automatic acquisition (within the weekly limit,
    authorized sources only, never what they already own or dismissed)."""
    from sonara.services.external_discovery import engine, originals, wishlist

    result = {"people": 0, "requested": 0, "skipped": 0}
    week = utcnow() - timedelta(days=7)
    for user in db.scalars(select(User).where(User.is_active.is_(True), User.kind == "person")):
        prefs = engine.preferences(db, user)
        if not prefs.auto_acquire or not user.has_permission("acquisition.request"):
            continue
        result["people"] += 1
        done = db.scalar(select(func.count()).where(WishlistItem.user_id == user.id, WishlistItem.origin == "rule",
                                                    WishlistItem.note == f"rule:{rule.id}", WishlistItem.created_at >= week)) or 0  # fmt: skip
        room = rule.config.get("limit_per_week", 10) - done
        if room <= 0:
            continue
        if rule.kind == "originals":
            rows = list(db.scalars(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id.is_(None),
                                                                    DiscoveryCandidate.section == "original_recordings",
                                                                    DiscoveryCandidate.related_track_id.in_(originals._users_tracks(db, user)))
                                   .order_by(DiscoveryCandidate.confidence.desc())))  # fmt: skip
        else:
            query = select(DiscoveryCandidate).where(DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.status == "new",
                                                     DiscoveryCandidate.section.in_(RULE_SECTIONS[rule.kind]),
                                                     DiscoveryCandidate.score >= rule.config.get("min_score", 0.0))  # fmt: skip
            if rule.kind == "genres":
                query = query.where(
                    func.lower(DiscoveryCandidate.seed).in_(
                        [g.lower() for g in rule.config.get("genres", [])]
                    )
                )
            rows = list(db.scalars(query.order_by(DiscoveryCandidate.score.desc())))
        for row in rows:
            if room <= 0:
                break
            if db.scalar(
                select(WishlistItem.id).where(
                    WishlistItem.user_id == user.id, WishlistItem.recording_id == row.recording_id
                )
            ):
                result["skipped"] += 1
                continue
            item = wishlist.add(db, user, recording_id=row.recording_id, origin="rule", related_track_id=row.related_track_id,
                                note=f"rule:{rule.id}")  # fmt: skip
            if item.status == "added":
                continue
            try:
                wishlist.acquire(db, user, item)
                result["requested"] += 1
            except Exception as exc:
                item.message = str(exc)[:500]
                result["skipped"] += 1
            room -= 1
    rule.last_run_at, rule.last_result = utcnow(), result
    db.flush()
    return result


def run_rules() -> dict[str, int]:
    from sonara.db.session import session_scope

    total = {"rules": 0, "requested": 0}
    with session_scope() as db:
        for rule in [r for r in rules(db) if r.enabled]:
            outcome = run_rule(db, rule)
            total["rules"] += 1
            total["requested"] += outcome["requested"]
    return total
