"""Followed artists (for new releases) and administrators' automatic acquisition rules.

Rules acquire, within a weekly limit, for people who turned on automatic acquisition and may request downloads:
recommendations, new releases of followed artists, suggestions in genres, missing originals. A **creator catalog**
rule follows authorized catalogs (a Jamendo artist, an Internet Archive item, a SoundCloud user an administrator
granted) and acquires their tracks for the administrator who made the rule. Every request goes through the
acquisition engine (authorized sources, approvals, duplicate checks) and counts toward the storage quota for
automatic acquisitions; a rule stops when the quota is full.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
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
RULE_KINDS = ("recommendations", "followed_releases", "genres", "originals", "creator_catalogs")
RULE_SECTIONS = {"recommendations": ("new_for_you", "discovery_mix", "hidden_gems", "similar_songs"),
                 "followed_releases": ("new_releases", "this_week"), "genres": ("trending_genres",)}  # fmt: skip
# Creator catalogs a rule may follow: a Jamendo artist, an Internet Archive item, a SoundCloud user.
CATALOG_PROVIDERS = {"jamendo": "a Jamendo artist", "internet_archive": "an Internet Archive item",
                     "soundcloud": "a SoundCloud user"}  # fmt: skip
CATALOG_ENTRIES = 50


def following(db: Session, user: User) -> list[FollowedArtist]:
    return list(
        db.scalars(
            select(FollowedArtist).where(FollowedArtist.user_id == user.id).order_by(FollowedArtist.name)
        )
    )


def follow(db: Session, user: User, *, name: str | None = None, artist_id: uuid.UUID | None = None,
           provider: str | None = None, external_id: str | None = None, artwork_url: str | None = None) -> FollowedArtist:  # fmt: skip
    """Follow an artist (``MAX_FOLLOWED`` per person). Following is monitoring with the mode ``disabled`` until the
    person monitors it (``services/collections/monitoring.py``). A library artist's MusicBrainz id is remembered, so
    two artists with the same name don't collide."""
    mbid = None
    if artist_id is not None:
        artist = db.get(Artist, artist_id)
        if artist is None:
            raise NotFound("Artist not found.")
        name, mbid = artist.name, artist.musicbrainz_id
    if not name or not name.strip():
        raise ValidationFailed({"name": ["enter an artist"]})
    key = fold(name)[:300]
    if mbid is not None:
        same = db.scalar(select(FollowedArtist).where(FollowedArtist.user_id == user.id,
                                                      FollowedArtist.musicbrainz_artist_id == mbid))  # fmt: skip
        if same is not None:
            return same
    existing = db.scalar(
        select(FollowedArtist).where(FollowedArtist.user_id == user.id, FollowedArtist.name_key == key)
    )
    if existing is not None:
        if (
            mbid is not None
            and existing.musicbrainz_artist_id is None
            and existing.artist_id in (None, artist_id)
        ):
            existing.artist_id, existing.musicbrainz_artist_id = artist_id, mbid
            db.flush()
        return existing
    if (db.scalar(select(func.count()).where(FollowedArtist.user_id == user.id)) or 0) >= MAX_FOLLOWED:
        raise Conflict(f"You can follow at most {MAX_FOLLOWED} artists.")
    if artist_id is None:
        artist_id = db.scalar(select(Artist.id).where(Artist.name_normalized == key).limit(1))
    row = FollowedArtist(user_id=user.id, name=name.strip()[:300], name_key=key, artist_id=artist_id,
                         provider=provider, external_id=(external_id or None) and external_id[:200],
                         artwork_url=artwork_url if artwork_url and artwork_url.startswith("https://") else None,
                         musicbrainz_artist_id=mbid)  # fmt: skip
    db.add(row)
    db.flush()
    _library_changed(db, user)
    from sonara.services import hooks

    hooks.emit(db, "artist.followed", {"artist_id": str(artist_id) if artist_id else None, "name": row.name,
                                       "provider": provider}, user_id=user.id)  # fmt: skip
    return row


def _library_changed(db: Session, user: User) -> None:
    """Followed artists are listed in Your Library: refresh it on the user's devices."""
    from sonara.services import events

    events.after_commit(db, [user.id], "workspace.updated", {"what": "library"})


def unfollow(db: Session, user: User, followed_id: uuid.UUID) -> None:
    """Stop following. A monitored artist stops being monitored first (``artist.monitoring_disabled``; its
    collection is archived). Nothing acquired is ever removed."""
    row = db.get(FollowedArtist, followed_id)
    if row is None or row.user_id != user.id:
        raise NotFound("You don't follow this artist.")
    from sonara.services.collections import monitoring
    from sonara.services.collections.base import settings as collection_settings

    if row.monitoring != "disabled":
        monitoring.stop(db, user, row, actor_id=user.id, reason="unfollowed")
    elif collection_settings(db).enrollment_enabled:  # automatic monitoring never picks it again
        monitoring.decline(db, user.id, row.artist_id)
    db.delete(row)
    db.flush()
    _library_changed(db, user)


# --- automatic acquisition rules ------------------------------------------------------------------------------


def rules(db: Session) -> list[DiscoveryAcquisitionRule]:
    return list(db.scalars(select(DiscoveryAcquisitionRule).order_by(DiscoveryAcquisitionRule.created_at)))


def _catalog_ref(db: Session, url: str) -> Any:
    """The authorized creator catalog behind ``url`` (ValidationFailed otherwise)."""
    from sonara.providers.acquisition import registry
    from sonara.providers.acquisition.base import InvalidSource
    from sonara.services import acquisition

    try:
        provider, ref = registry.parse(url)
    except InvalidSource as exc:
        raise ValidationFailed({"config.catalogs": [f"{url[:100]}: {exc}"]}) from exc
    if provider.id not in CATALOG_PROVIDERS or ref.kind != "channel":
        raise ValidationFailed(
            {"config.catalogs": [f"{url[:100]}: link {', '.join(CATALOG_PROVIDERS.values())}"]}
        )
    if acquisition.authorization(db, ref, channel_id=ref.id) is None:
        raise ValidationFailed(
            {
                "config.catalogs": [
                    f"{url[:100]}: not authorized; authorize it under Settings → Acquisition first"
                ]
            }
        )
    return provider, ref


def _config(db: Session, kind: str, config: dict[str, Any]) -> dict[str, Any]:
    limit = config.get("limit_per_week", 10)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValidationFailed({"config.limit_per_week": ["1-100"]})
    out: dict[str, Any] = {"limit_per_week": limit}
    if kind == "genres":
        genres = [g.strip()[:100] for g in config.get("genres") or [] if isinstance(g, str) and g.strip()]
        if not genres:
            raise ValidationFailed({"config.genres": ["choose at least one genre"]})
        out["genres"] = genres[:20]
    if kind == "creator_catalogs":
        urls = [u.strip() for u in config.get("catalogs") or [] if isinstance(u, str) and u.strip()]
        if not urls or len(urls) > 20:
            raise ValidationFailed({"config.catalogs": ["add one to 20 authorized catalogs"]})
        out["catalogs"] = list(dict.fromkeys(_catalog_ref(db, u)[1].canonical_url for u in urls))
    min_score = config.get("min_score", 0.0)
    if isinstance(min_score, int | float) and not isinstance(min_score, bool):
        out["min_score"] = float(min_score)
    return out


def create_rule(
    db: Session, user: User, *, name: str, kind: str, config: dict[str, Any], enabled: bool
) -> DiscoveryAcquisitionRule:
    if kind not in RULE_KINDS:
        raise ValidationFailed({"kind": [f"one of {', '.join(RULE_KINDS)}"]})
    row = DiscoveryAcquisitionRule(name=(name.strip() or kind)[:100], kind=kind, config=_config(db, kind, config),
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
        rule.config = _config(db, rule.kind, fields["config"])
    if fields.get("enabled") is not None:
        rule.enabled = bool(fields["enabled"])
    db.flush()
    return rule


def get_rule(db: Session, rule_id: uuid.UUID) -> DiscoveryAcquisitionRule:
    row = db.get(DiscoveryAcquisitionRule, rule_id)
    if row is None:
        raise NotFound("Rule not found.")
    return row


def _done_this_week(db: Session, rule: DiscoveryAcquisitionRule, user: User | None) -> int:
    query = select(func.count()).where(WishlistItem.origin == "rule", WishlistItem.note == f"rule:{rule.id}",
                                       WishlistItem.created_at >= utcnow() - timedelta(days=7))  # fmt: skip
    if user is not None:
        query = query.where(WishlistItem.user_id == user.id)
    return db.scalar(query) or 0


def _duplicate(db: Session, user: User, media: Any) -> str | None:
    """Why a catalog track must not be requested: already in the library, on its way, or on the wishlist."""
    from sonara.models import DownloadJob
    from sonara.models.acquisition import ACTIVE_JOB_STATES
    from sonara.services import acquisition, matching

    ref = media.ref
    if acquisition.existing_audio(db, f"{ref.provider}:{ref.kind}:{ref.id}") is not None:
        return "in the library"
    if db.scalar(select(DownloadJob.id).where(DownloadJob.job_key == f"acquire:{ref.key}",
                                              DownloadJob.state.in_(ACTIVE_JOB_STATES)).limit(1)):  # fmt: skip
        return "already requested"
    if db.scalar(select(WishlistItem.id).where(WishlistItem.user_id == user.id,
                                               WishlistItem.source_url == ref.canonical_url).limit(1)):  # fmt: skip
        return "on the wishlist"
    artist = media.artist or media.uploader
    wanted = matching.TrackRef(title=media.track or media.title, artists=(artist,) if artist else (), album=media.album,
                               duration_ms=media.duration_s * 1000 if media.duration_s else None)  # fmt: skip
    # Automatic requests are careful: a likely match (review or better) counts as already in the library.
    decision = matching.match(db, wanted, matching.Thresholds()).decision
    return "in the library" if decision in ("auto", "review") else None


def _run_catalogs(db: Session, rule: DiscoveryAcquisitionRule, result: dict[str, int]) -> None:
    """Acquire tracks of the rule's authorized creator catalogs for the administrator who made it."""
    from sonara.providers.acquisition.base import AcquisitionError, InvalidSource
    from sonara.services.external_discovery import quota, wishlist

    user = db.get(User, rule.created_by_id) if rule.created_by_id else None
    if user is None or not user.is_active or not user.has_permission("acquisition.request"):
        result["skipped"] += 1
        return
    result["people"] = 1
    room = rule.config.get("limit_per_week", 10) - _done_this_week(db, rule, None)
    for url in rule.config.get("catalogs") or []:
        if room <= 0 or result.get("quota_full"):
            break
        try:
            provider, ref = _catalog_ref(db, url)
            entries = provider.enumerate(ref, limit=CATALOG_ENTRIES).entries
        except ValidationFailed:
            result["not_authorized"] = result.get("not_authorized", 0) + 1  # the grant was revoked since
            continue
        except (AcquisitionError, InvalidSource) as exc:
            logger.info("catalog unavailable", extra={"rule": str(rule.id), "reason": str(exc)})
            result["skipped"] += 1
            continue
        for media in sorted(entries, key=lambda m: -(m.release_year or 0)):  # newest first
            if room <= 0:
                break
            if quota.problem(db):
                result["quota_full"] = 1
                break
            if _duplicate(db, user, media):
                result["skipped"] += 1
                continue
            artist = media.artist or media.uploader or ""
            item = WishlistItem(user_id=user.id, title=(media.track or media.title or "")[:500] or "Untitled",
                                artists=[artist[:300]] if artist else [], album=(media.album or None) and media.album[:500],
                                duration_ms=media.duration_s * 1000 if media.duration_s else None, origin="rule",
                                note=f"rule:{rule.id}", source_url=media.ref.canonical_url, automatic=True)  # fmt: skip
            db.add(item)
            db.flush()
            try:
                wishlist.acquire(db, user, item, media.ref.canonical_url, automatic=True)
                result["requested"] += 1
            except (Conflict, ValidationFailed, Forbidden) as exc:
                item.status, item.message = "unavailable", str(exc)[:500]
                result["skipped"] += 1
            room -= 1


def _original_rows(db: Session, user: User, result: dict[str, int]) -> list[DiscoveryCandidate]:
    """The originals this person's preferences let a rule acquire: the best candidate (not rejected for everyone
    or dismissed by them) of each missing original of a version they care about, when their mode for that version
    type is ``auto``, the original is established and the match reaches their minimum confidence (never below the
    administrator's floor), and neither the version nor the candidate is of a type they excluded."""
    from sonara.models import ExternalRecording, MissingOriginalRecord, Track
    from sonara.services.external_discovery import originals
    from sonara.services.external_discovery.policy import automatic_tracks, policy
    from sonara.services.versions import detect
    from sonara.services.versions.service import active_types

    p = policy(db, user)
    mine = originals._users_tracks(db, user) - automatic_tracks(db)
    records = list(db.scalars(select(MissingOriginalRecord).where(
        MissingOriginalRecord.track_id.in_(mine), MissingOriginalRecord.status.in_(("candidate", "wishlisted"))))) if mine else []  # fmt: skip
    kinds = active_types(db, [r.track_id for r in records])
    rows: list[DiscoveryCandidate] = []
    for record in records:
        track = db.get(Track, record.track_id)
        found = originals.candidates(db, track, user=user) if track is not None else []
        if not found:
            continue
        best = found[0]
        rec = db.get(ExternalRecording, best.recording_id)
        confirmed = record.confirmed_by_id is not None and record.candidate_recording_id == best.recording_id
        confidence = 1.0 if confirmed else float(best.confidence or 0)
        mode = p.automatic_mode(kinds.get(record.track_id, []), detect.parse(rec.title).slugs if rec else ())
        if (
            mode != "auto"
            or (not confirmed and record.identity_source in (None, "none"))
            or confidence < p.min_confidence
        ):
            result["not_allowed"] = result.get("not_allowed", 0) + 1
            continue
        rows.append(best)
    return sorted(rows, key=lambda c: -(c.confidence or 0))


def run_rule(db: Session, rule: DiscoveryAcquisitionRule) -> dict[str, int]:
    """Acquire eligible discoveries for people who allow automatic acquisition (within the weekly limit and the
    storage quota, authorized sources only, never what they already own, wishlisted or dismissed). Originals also
    follow each person's original preferences and their daily and weekly limits for automatic originals."""
    from sonara.services.external_discovery import engine, quota, wishlist
    from sonara.services.external_discovery.policy import policy
    from sonara.services.external_discovery.policy import room as auto_room

    result = {"people": 0, "requested": 0, "skipped": 0}
    if quota.problem(db):
        result["quota_full"] = 1
    elif rule.kind == "creator_catalogs":
        _run_catalogs(db, rule, result)
    else:
        for user in db.scalars(select(User).where(User.is_active.is_(True), User.kind == "person")):
            prefs = engine.preferences(db, user)
            if not prefs.auto_acquire or not user.has_permission("acquisition.request"):
                continue
            result["people"] += 1
            room = rule.config.get("limit_per_week", 10) - _done_this_week(db, rule, user)
            if rule.kind == "originals":
                room = min(room, auto_room(db, user, policy(db, user)))
            if room <= 0:
                continue
            if rule.kind == "originals":
                rows = _original_rows(db, user, result)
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
                if quota.problem(db):
                    result["quota_full"] = 1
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
                    wishlist.acquire(db, user, item, automatic=True)
                    result["requested"] += 1
                except Exception as exc:
                    item.message = str(exc)[:500]
                    result["skipped"] += 1
                room -= 1
            if result.get("quota_full"):
                break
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
