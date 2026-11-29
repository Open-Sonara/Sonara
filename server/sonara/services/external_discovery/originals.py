"""Original-recording discovery (§48.14) and reverse discovery of alternative versions.

For a cover, remix, nightcore edit or other alternative version whose original isn't in the library, Sonara
searches the enabled providers for the original (the composition's title and original artist), keeps only
candidates that are the same song by the original artist and carry no version markers themselves, and offers
them on the track page. What happens next follows each person's preference, globally or per version type:

* ``disabled`` — nothing; ``suggest`` — shown on the track page; ``ask`` — a notification asks;
* ``wishlist`` — added to the wishlist; ``auto`` — acquired from an authorized source when the match is
  confident enough, within the daily limit (and only with permission to request downloads).

Originals never replace versions in playlists. Recordings acquired this way never start another search
(no chains). Reverse discovery finds versions (nightcore, covers, remixes…) of originals someone loves; it
suggests by default and acquires only for people who allow automatic acquisition, within limits.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    DiscoveryCandidate,
    ExternalRecording,
    Notification,
    Playlist,
    PlaylistEntry,
    RecordingVersionAssignment,
    RecordingVersionType,
    Track,
    User,
    UserTrackStatistics,
    WishlistItem,
)
from sonara.services.external_discovery import engine, sources, wishlist
from sonara.services.library.text import fold
from sonara.services.versions import detect

logger = logging.getLogger(__name__)
MODES = ("disabled", "suggest", "ask", "wishlist", "auto")
KEYWORDS = {"nightcore": "nightcore", "daycore": "daycore", "sped_up": "sped up", "slowed": "slowed",
            "slowed_reverb": "slowed reverb", "cover": "cover", "remix": "remix", "acoustic": "acoustic",
            "instrumental": "instrumental", "orchestral": "orchestral", "piano": "piano", "live": "live",
            "lofi": "lofi", "chiptune": "8 bit", "karaoke": "karaoke", "8d_audio": "8d audio"}  # fmt: skip
_PLAIN = {"original", "remastered", "explicit", "clean", "radio_edit"}


def effective_mode(prefs: Any, slugs: list[str] | set[str]) -> str:
    overrides = prefs.original_overrides or {}
    main = detect.main_type(set(slugs))
    if main and overrides.get(main) in MODES:
        return str(overrides[main])
    return prefs.original_mode if prefs.original_mode in MODES else "suggest"


def _sources(db: Session) -> list[sources.Source]:
    return [s for s in sources.available(db) if s.provider is not None]


def original_info(db: Session, track: Track) -> dict[str, Any]:
    from sonara.services.versions import views

    v = views.track_versions(db, track)
    slugs = {a.version_slug for a in v.types if a.status != "rejected"}
    is_version = bool(slugs - _PLAIN)
    return {"is_version": is_version, "missing": v.original_missing, "original": v.original, "slugs": slugs,
            "title": v.original_title or detect.parse(track.title).base_title, "artist": v.original_artist}  # fmt: skip


def search(db: Session, track: Track) -> list[DiscoveryCandidate]:
    """Find candidates for the original of an alternative version (library-wide, kept for everyone)."""
    info = original_info(db, track)
    if not info["is_version"] or not info["missing"]:
        return []
    title, artist = info["title"], info["artist"]
    key = detect.title_key(title)
    found: dict[uuid.UUID, DiscoveryCandidate] = {}
    for source in _sources(db):
        for ext in source.search(f"{artist or ''} {title}".strip(), limit=10):
            if (
                detect.title_key(ext.title) != key
                or detect.parse(ext.title).slugs - _PLAIN
                or not ext.artists
            ):
                continue
            same_artist = artist is not None and fold(ext.artists[0]) == fold(artist)
            if artist is not None and not same_artist:
                continue
            confidence = 0.9 if same_artist else 0.6
            row = engine.upsert_recording(db, ext)
            local = engine.match_local(db, row)
            if local is not None and local != track.id:
                # The original is in the library after all: let version detection link them.
                from sonara.services.versions.service import request_detection

                request_detection(db, [track.id])
                return []
            current = found.get(row.id)
            if current is None:
                current = DiscoveryCandidate(user_id=None, recording_id=row.id, section="original_recordings",
                                             related_track_id=track.id, score=confidence, confidence=confidence,
                                             providers=[ext.provider],
                                             reasons=[{"code": "original", "text": f"The original of “{track.title}”."}])  # fmt: skip
                found[row.id] = current
            elif ext.provider not in current.providers:
                current.providers = [*current.providers, ext.provider]
                current.confidence = min(0.98, (current.confidence or 0) + 0.04)
                current.score = current.confidence
    db.execute(delete(DiscoveryCandidate).where(DiscoveryCandidate.user_id.is_(None), DiscoveryCandidate.related_track_id == track.id,
                                                DiscoveryCandidate.section == "original_recordings"))  # fmt: skip
    for candidate in found.values():
        db.add(candidate)
    db.flush()
    _remember_search(track.id)
    return sorted(found.values(), key=lambda c: -(c.confidence or 0))


def _remember_search(track_id: uuid.UUID) -> None:
    try:
        from sonara.core.redis import get_redis

        get_redis().set(f"discovery:originals:{track_id}", "1", ex=7 * 86400)
    except Exception:
        logger.debug("could not remember the search", exc_info=True)


def _searched(track_id: uuid.UUID) -> bool:
    try:
        from sonara.core.redis import get_redis

        return bool(get_redis().exists(f"discovery:originals:{track_id}"))
    except Exception:
        return False


def candidates(db: Session, track: Track) -> list[DiscoveryCandidate]:
    return list(db.scalars(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id.is_(None),
                                                            DiscoveryCandidate.related_track_id == track.id,
                                                            DiscoveryCandidate.section == "original_recordings")
                           .order_by(DiscoveryCandidate.confidence.desc())))  # fmt: skip


def _today_auto(db: Session, user: User) -> int:
    return db.scalar(select(func.count()).where(WishlistItem.user_id == user.id, WishlistItem.origin.in_(("original", "reverse")),
                                                WishlistItem.download_job_id.is_not(None),
                                                WishlistItem.created_at >= utcnow() - timedelta(days=1))) or 0  # fmt: skip


def apply(db: Session, user: User, track: Track, found: list[DiscoveryCandidate]) -> str:
    """Do what this person wants with the best candidate for an original."""
    if not found:
        return "none"
    prefs = engine.preferences(db, user)
    slugs = {a.version_slug for a in db.scalars(select(RecordingVersionAssignment).where(
        RecordingVersionAssignment.track_id == track.id, RecordingVersionAssignment.status != "rejected"))}  # fmt: skip
    mode = effective_mode(prefs, slugs)
    best = found[0]
    if mode in ("disabled", "suggest"):
        return mode
    if db.scalar(
        select(WishlistItem.id).where(
            WishlistItem.user_id == user.id, WishlistItem.recording_id == best.recording_id
        )
    ):
        return "known"
    rec = db.get(ExternalRecording, best.recording_id)
    assert rec is not None
    if mode == "ask":
        asked = db.scalar(select(Notification.id).where(Notification.user_id == user.id,
                                                        Notification.data["kind"].astext == "original",
                                                        Notification.data["recording_id"].astext == str(rec.id)))  # fmt: skip
        if asked is None:
            from sonara.services import notifications

            notifications.notify(db, user.id, "imports", f"The original of “{track.title}” isn't in your library",
                                 f"“{rec.title}” by {', '.join(rec.artists)}. Add it to your wishlist or get it from the track page.",
                                 data={"kind": "original", "track_id": str(track.id), "recording_id": str(rec.id)})  # fmt: skip
        return "asked"
    item = wishlist.add(db, user, recording_id=rec.id, origin="original", related_track_id=track.id)
    if mode == "auto" and (best.confidence or 0) >= prefs.min_confidence and user.has_permission("acquisition.request") \
            and _today_auto(db, user) < prefs.auto_per_day and item.status != "added":  # fmt: skip
        try:
            wishlist.acquire(db, user, item, automatic=True)
            return "acquiring"
        except Exception as exc:
            item.message = str(exc)[:500]
    return "wishlisted"


def _users_tracks(db: Session, user: User) -> set[uuid.UUID]:
    """Tracks someone cares about: played, liked, rated, or in their playlists."""
    from sonara.models import Favorite

    played = set(db.scalars(select(UserTrackStatistics.track_id).where(UserTrackStatistics.user_id == user.id,
                                                                       UserTrackStatistics.play_count > 0)))  # fmt: skip
    liked = set(
        db.scalars(
            select(Favorite.entity_id).where(Favorite.user_id == user.id, Favorite.entity_type == "track")
        )
    )
    listed = set(db.scalars(select(PlaylistEntry.track_id).join(Playlist, Playlist.id == PlaylistEntry.playlist_id)
                            .where(Playlist.owner_id == user.id, PlaylistEntry.track_id.is_not(None))))  # fmt: skip
    return {t for t in played | liked | listed if t is not None}


def _from_auto(db: Session, origins: tuple[str, ...]) -> set[uuid.UUID]:
    return {t for t in db.scalars(select(WishlistItem.track_id).where(WishlistItem.origin.in_(origins),
                                                                     WishlistItem.track_id.is_not(None))) if t}  # fmt: skip


def run(*, limit: int = 100) -> dict[str, int]:
    """Scheduled: search originals for versions that need one, then apply people's preferences."""
    from sonara.db.session import session_scope

    counts = {"searched": 0, "found": 0, "applied": 0}
    with session_scope() as db:
        cfg = engine.config(db)
        if not cfg.enabled or not cfg.originals_enabled:
            return {"disabled": 1}
        derivative = select(RecordingVersionType.slug).where(
            RecordingVersionType.category.notin_(("original", "release"))
        )
        version_ids = list(dict.fromkeys(db.scalars(
            select(RecordingVersionAssignment.track_id).where(RecordingVersionAssignment.version_slug.in_(derivative),
                                                              RecordingVersionAssignment.status != "rejected")
            .order_by(RecordingVersionAssignment.created_at.desc()).limit(limit * 5))))  # fmt: skip
        skip = _from_auto(db, ("reverse",))  # versions Sonara fetched itself never start a search
        todo = [t for t in version_ids if t not in skip and not _searched(t)][:limit]
    for track_id in todo:
        with session_scope() as db:
            track = db.get(Track, track_id)
            if track is None:
                continue
            try:
                found = search(db, track)
            except Exception:
                logger.exception("original search failed", extra={"track_id": str(track_id)})
                _remember_search(track_id)
                continue
            counts["searched"] += 1
            counts["found"] += bool(found)
    with session_scope() as db:
        users = list(db.scalars(select(User).where(User.is_active.is_(True), User.kind == "person")))
        for user in users:
            prefs = engine.preferences(db, user)
            if prefs.original_mode in ("disabled", "suggest") and not any(
                v in ("ask", "wishlist", "auto") for v in (prefs.original_overrides or {}).values()
            ):
                continue
            mine = _users_tracks(db, user)
            rows = list(db.scalars(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id.is_(None),
                                                                    DiscoveryCandidate.section == "original_recordings",
                                                                    DiscoveryCandidate.related_track_id.in_(mine))
                                   .order_by(DiscoveryCandidate.confidence.desc()))) if mine else []  # fmt: skip
            by_track: dict[uuid.UUID, list[DiscoveryCandidate]] = {}
            for row in rows:
                if row.related_track_id is not None:
                    by_track.setdefault(row.related_track_id, []).append(row)
            for track_id, found in by_track.items():
                track = db.get(Track, track_id)
                if track is not None and apply(db, user, track, found) not in (
                    "none",
                    "suggest",
                    "disabled",
                    "known",
                ):
                    counts["applied"] += 1
    return counts


def reverse(db: Session, user: User, *, originals: int = 15) -> int:
    """Find versions of the originals someone loves, in the version types they chose (suggestions)."""
    prefs = engine.preferences(db, user)
    if not prefs.reverse_enabled or not prefs.reverse_types:
        return 0
    loved = list(db.scalars(select(UserTrackStatistics.track_id).where(UserTrackStatistics.user_id == user.id)
                            .order_by(UserTrackStatistics.play_count.desc()).limit(originals * 3)))  # fmt: skip
    skip = _from_auto(db, ("original",))
    from sonara.services.versions.service import active_types

    kinds = active_types(db, loved)
    picked = [t for t in loved if t not in skip and not (set(kinds.get(t, [])) - _PLAIN)][:originals]
    db.execute(
        delete(DiscoveryCandidate).where(
            DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.section == "alternative_versions"
        )
    )
    made = 0
    srcs = _sources(db)
    for track_id in picked:
        track = db.get(Track, track_id)
        if track is None:
            continue
        key = detect.title_key(track.title)
        per_composition = 0
        for slug in prefs.reverse_types:
            keyword = KEYWORDS.get(slug)
            if keyword is None or per_composition >= prefs.reverse_max_per_composition:
                continue
            for source in srcs:
                for ext in source.search(f"{detect.parse(track.title).base_title} {keyword}", limit=8):
                    if per_composition >= prefs.reverse_max_per_composition:
                        break
                    if detect.title_key(ext.title) != key or slug not in detect.parse(ext.title).slugs:
                        continue
                    row = engine.upsert_recording(db, ext)
                    if engine.match_local(db, row) is not None:
                        continue
                    exists = db.scalar(select(DiscoveryCandidate.id).where(DiscoveryCandidate.user_id == user.id,
                                                                           DiscoveryCandidate.section == "alternative_versions",
                                                                           DiscoveryCandidate.recording_id == row.id))  # fmt: skip
                    if exists:
                        continue
                    db.add(DiscoveryCandidate(user_id=user.id, recording_id=row.id, section="alternative_versions",
                                              related_track_id=track.id, score=0.7, confidence=0.7, providers=[ext.provider],
                                              reasons=[{"code": "version", "text": f"A {detect.NAMES.get(slug, slug).lower()} version of “{track.title}”, which you play often."}]))  # fmt: skip
                    per_composition += 1
                    made += 1
    db.flush()
    return made
