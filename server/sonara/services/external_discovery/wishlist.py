"""The discovery wishlist: music someone wants in their library, followed until it arrives.

States: ``interested`` → (``searching`` →) ``source_available`` → ``awaiting_approval`` / ``queued`` →
``processing`` → ``added``; or ``unavailable`` (no authorized source) or ``dismissed``.

Finding a source runs in the background (``searching`` is real: the worker searches, the list polls). It looks
among the acquisition providers (see :mod:`finding`), keeps every close hit as an alternative, and the entry becomes
``source_available`` only when one of them may really be acquired (an administrator's grant covers it and the
service allows the download). Acquiring goes through the acquisition engine, so authorized sources, approvals,
duplicate checks and, for automatic requests, the storage quota apply.

Entries resolve on their own when matching music reaches the library: right away when a download or the inbox
imports a track, after a scan that added tracks, and every ten minutes. Playlist slots that name an external
recording fill in the same way.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import DownloadJob, ExternalRecording, PlaylistEntry, Track, User, WishlistItem

logger = logging.getLogger(__name__)
OPEN = (
    "interested",
    "searching",
    "source_available",
    "awaiting_approval",
    "queued",
    "processing",
    "unavailable",
)
JOB_STATES = {"queued": "queued", "awaiting_approval": "awaiting_approval", "running": "processing",
              "downloading": "processing", "importing": "processing", "retrying": "queued",
              "resolving": "processing", "verifying": "processing"}  # fmt: skip
SEARCH_STALE = timedelta(minutes=15)


def get(db: Session, user: User, item_id: uuid.UUID) -> WishlistItem:
    item = db.get(WishlistItem, item_id)
    if item is None or item.user_id != user.id:
        raise NotFound("Wishlist entry not found.")
    return item


def list_items(db: Session, user: User, status: str | None = None) -> list[WishlistItem]:
    query = select(WishlistItem).where(WishlistItem.user_id == user.id)
    if status:
        query = query.where(WishlistItem.status == status)
    return list(db.scalars(query.order_by(WishlistItem.created_at.desc()).limit(1000)))


def add(db: Session, user: User, *, recording_id: uuid.UUID | None = None, title: str | None = None,
        artists: list[str] | None = None, album: str | None = None, origin: str = "discovery",
        related_track_id: uuid.UUID | None = None, note: str | None = None,
        missing_recording_id: uuid.UUID | None = None, duration_ms: int | None = None,
        isrc: str | None = None) -> WishlistItem:  # fmt: skip
    """Add a recording found by discovery, or something typed in by hand. Phase 35: ``origin="collection"`` entries
    point at the shared missing recording they ask for (``missing_recording_id``)."""
    from sonara.models import DiscoveryCandidate

    if recording_id is not None:
        rec = db.get(ExternalRecording, recording_id)
        if rec is None:
            raise NotFound("Recording not found.")
        existing = db.scalar(
            select(WishlistItem).where(WishlistItem.user_id == user.id, WishlistItem.recording_id == rec.id)
        )
        if existing is not None:
            if existing.status == "dismissed":
                existing.status = "interested"
                db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
                    DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.recording_id == rec.id,
                    DiscoveryCandidate.status == "new").values(status="wishlisted"))  # fmt: skip
            return existing
        item = WishlistItem(user_id=user.id, recording_id=rec.id, title=rec.title, artists=list(rec.artists),
                            album=rec.album, duration_ms=rec.duration_ms, isrc=rec.isrc, origin=origin,
                            related_track_id=related_track_id, note=note)  # fmt: skip
        db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
            DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.recording_id == rec.id).values(status="wishlisted"))  # fmt: skip
    else:
        if not title or not title.strip() or not artists or not any(a.strip() for a in artists):
            raise ValidationFailed({"title": ["a title and an artist"]})
        item = WishlistItem(user_id=user.id, title=title.strip()[:500], artists=[a.strip()[:300] for a in artists if a.strip()][:10],
                            album=(album or None) and album.strip()[:500], origin="manual" if origin == "discovery" else origin,
                            note=note, missing_recording_id=missing_recording_id, duration_ms=duration_ms,
                            isrc=isrc)  # fmt: skip
    db.add(item)
    db.flush()
    resolve(db, item)
    _changed(db, item)
    return item


def update(db: Session, item: WishlistItem, fields: dict[str, Any]) -> WishlistItem:
    from sonara.models import DiscoveryCandidate

    if "note" in fields:
        item.note = (fields["note"] or None) and str(fields["note"])[:2000]
    if fields.get("status") in ("dismissed", "interested"):
        item.status = fields["status"]
        if item.recording_id is not None:
            # Discover's "On your wishlist" follows the entry.
            before, after = ("wishlisted", "new") if item.status == "dismissed" else ("new", "wishlisted")
            db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
                DiscoveryCandidate.user_id == item.user_id, DiscoveryCandidate.recording_id == item.recording_id,
                DiscoveryCandidate.status == before).values(status=after))  # fmt: skip
    db.flush()
    _changed(db, item)
    return item


def remove(db: Session, item: WishlistItem) -> None:
    from sonara.models import DiscoveryCandidate

    if item.recording_id is not None:
        db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
            DiscoveryCandidate.user_id == item.user_id, DiscoveryCandidate.recording_id == item.recording_id,
            DiscoveryCandidate.status == "wishlisted").values(status="new"))  # fmt: skip
    db.delete(item)
    db.flush()
    _changed(db, item)


def _ref(item: WishlistItem) -> Any:
    from sonara.services import matching

    return matching.TrackRef(title=item.title, artists=tuple(item.artists), album=item.album,
                             duration_ms=item.duration_ms, isrc=item.isrc)  # fmt: skip


def resolve(db: Session, item: WishlistItem) -> bool:
    """Mark the entry added when the library has it (ISRC or a confident match)."""
    from sonara.services import matching

    if item.status in ("added", "dismissed"):
        return item.status == "added"
    found = None
    if item.isrc:
        found = db.scalar(select(Track.id).where(Track.isrc == item.isrc, Track.available.is_(True)).limit(1))
    if found is None:
        result = matching.match(db, _ref(item), matching.Thresholds())
        found = result.best[0] if result.decision == "auto" and result.best is not None else None
    if found is None:
        return False
    item.track_id, item.status, item.resolved_at, item.message = found, "added", utcnow(), None
    if item.recording_id is not None:
        rec = db.get(ExternalRecording, item.recording_id)
        if rec is not None:
            rec.local_track_id = found
    _arrived(db, item)
    _collection_arrived(db, item)
    db.flush()
    _changed(db, item)
    return True


# --- finding sources ------------------------------------------------------------------------------------------


def find_source(db: Session, user: User, item: WishlistItem) -> WishlistItem:
    """Start looking for the recording among the acquisition providers (in the background)."""
    from sonara.worker import dispatch

    if item.status in ("added", "dismissed"):
        raise Conflict("This entry is closed.")
    if item.status in ("awaiting_approval", "queued", "processing"):
        raise Conflict("It is already on its way.")
    if item.status != "searching":
        item.status, item.message = "searching", None
        dispatch.enqueue_after_commit(db, "wishlist.find_source", queue="default", item_id=str(item.id))
    db.flush()
    return item


def search_now(db: Session, item: WishlistItem, *, any_source: bool | None = None) -> WishlistItem:
    """Search the providers and record what was found (the worker's half of ``find_source``). ``any_source``
    None: as the entry's owner may (:func:`acquisition.admin_any_source`); False: only authorized sources count."""
    from sonara.services import acquisition
    from sonara.services.external_discovery import finding

    if any_source is None:
        any_source = acquisition.admin_any_source(db, db.get(User, item.user_id))
    try:
        candidates, problems = finding.find(db, title=item.title, artists=list(item.artists), album=item.album,
                                            duration_ms=item.duration_ms, any_source=any_source)  # fmt: skip
    except Exception as exc:  # a provider bug must not leave the entry "searching"
        logger.exception("wishlist source search failed", extra={"item": str(item.id)})
        item.status, item.message, item.searched_at = (
            "unavailable",
            f"Searching failed: {type(exc).__name__}",
            utcnow(),
        )
        db.flush()
        return item
    item.source_candidates, item.searched_at = candidates, utcnow()
    best = finding.best_authorized(candidates)
    if best is not None:
        previous = item.source_url
        item.status, item.source_url = "source_available", str(best["url"])
        item.message = f"{best.get('title')} ({best.get('channel') or best.get('provider_name')}, {best.get('provider_name')})"[
            :500
        ]
        if previous != item.source_url:
            from sonara.services import hooks

            hooks.emit(db, "source.discovered", {
                "wishlist_item_id": str(item.id), "title": item.title, "artists": list(item.artists or []),
                "provider": best.get("provider"), "source_title": best.get("title"), "channel": best.get("channel"),
                "url": item.source_url, "score": best.get("score"),
                "related_track_id": str(item.related_track_id) if item.related_track_id else None,
            }, user_id=item.user_id)  # fmt: skip
    else:
        item.status, item.source_url = "unavailable", None
        if candidates:
            names = ", ".join(dict.fromkeys(str(c["provider_name"]) for c in candidates))
            item.message = (f"Found on {names}, but no authorized source has it. An administrator can authorize "
                            "sources under Settings → Acquisition.")[:500]  # fmt: skip
        elif problems:
            item.message = (
                f"No source was found; some services couldn't be searched ({'; '.join(problems)})."[:500]
            )
        else:
            item.message = "No source was found."
    db.flush()
    return item


def run_find(item_id: uuid.UUID) -> str:
    """Worker: search for one entry that is still waiting for it."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        item = db.get(WishlistItem, item_id)
        if item is None or item.status != "searching":
            return "skipped"
        return search_now(db, item).status


def acquire(
    db: Session,
    user: User,
    item: WishlistItem,
    url: str | None = None,
    *,
    automatic: bool = False,
    strict_sources: bool = False,
    origin: dict[str, Any] | None = None,
    priority: int = 0,
    force_approval: bool = False,
) -> WishlistItem:
    """Request the recording from an authorized source (approvals and limits apply; for automatic requests also the
    storage quota). ``strict_sources``: an automation (Sonara Flow) asks, so the source is searched again among
    authorized sources only and the download never skips them (``acquisition.request(automatic=True)``).
    Phase 35: ``origin`` is kept on the download job (who asked: a collection, a workflow); ``priority`` orders it;
    ``force_approval`` makes it wait for approval (a collection's "request approval" mode). Automatic requests also
    count against Sonara Collections' shared limiter while its automatic acquisition is on."""
    from sonara.services import acquisition
    from sonara.services.external_discovery import finding, quota

    if not user.has_permission("acquisition.request"):
        raise Forbidden(
            "You do not have permission to request downloads.", details={"missing": ["acquisition.request"]}
        )
    if item.status in ("added", "dismissed"):
        raise Conflict("This entry is closed.")
    if automatic:
        problem = quota.problem(db)
        if problem:
            raise Conflict(problem, details={"reason": "quota"})
        from sonara.services.collections import limits as collection_limits

        problem = collection_limits.automatic_problem(db, user.id)
        if problem:
            raise Conflict(problem, details={"reason": "limit"})
    if url is None:
        if (
            strict_sources
            or item.source_url is None
            or finding.best_authorized(item.source_candidates or []) is None
        ):
            search_now(db, item, any_source=False if strict_sources else None)
        url = item.source_url
    if not url:
        raise Conflict(item.message or "No authorized source was found for it.")
    result = acquisition.request(
        db,
        user,
        url,
        title_hint=item.title,
        artist_hint=item.artists[0] if item.artists else None,
        automatic=strict_sources,
        origin=origin,
        priority=priority,
        force_approval=force_approval,
    )
    item.download_job_id, item.source_url = result.job.id, url
    item.automatic = item.automatic or automatic
    follow(db, item)
    return item


def follow(db: Session, item: WishlistItem) -> None:
    """Follow the download job behind an entry."""
    if item.download_job_id is None:
        return
    job = db.get(DownloadJob, item.download_job_id)
    if job is None:
        return
    if job.state in ("completed", "skipped") and job.result_track_id is not None:
        item.track_id, item.status, item.resolved_at, item.message = (
            job.result_track_id,
            "added",
            utcnow(),
            None,
        )
        _arrived(db, item)
        _collection_arrived(db, item)
    elif job.state in ("failed", "cancelled", "rejected"):
        item.status, item.message = (
            "unavailable",
            job.message or f"The download {job.state.replace('_', ' ')}.",
        )
    else:
        item.status = JOB_STATES.get(job.state, item.status)
    db.flush()
    _changed(db, item)


def _arrived(db: Session, item: WishlistItem) -> None:
    """The entry's recording reached the library: link it to the version it is the original of (or the original it
    is a version of), and look at the version's relationships again."""
    if item.related_track_id is None:
        return
    from sonara.services.external_discovery import originals
    from sonara.services.versions.service import request_detection

    originals.arrived(db, item)
    request_detection(db, [item.related_track_id])


def _collection_arrived(db: Session, item: WishlistItem) -> None:
    """Phase 35: an entry that asks for a collection's missing recording arrived: Sonara Collections checks the track
    against what the collection expects (it counts only when verified)."""
    if item.missing_recording_id is None or item.track_id is None:
        return
    from sonara.models import MissingRecording
    from sonara.services.collections import missing

    row = db.get(MissingRecording, item.missing_recording_id)
    if row is not None and row.status != "completed":
        try:
            with db.begin_nested():
                missing.verify_result(db, row, item.track_id, job_id=item.download_job_id)
        except Exception:
            logger.warning(
                "could not check a collection's wishlist entry", extra={"item": str(item.id)}, exc_info=True
            )


def _changed(db: Session, item: WishlistItem) -> None:
    """Follow an entry about a version's original on its missing-original record."""
    if item.related_track_id is not None and item.origin in ("original", "rule"):
        from sonara.services.external_discovery import missing

        missing.touch(db, item.related_track_id)


# --- resolving on import --------------------------------------------------------------------------------------


def _title_key(title: str | None) -> str:
    from sonara.services.versions.detect import title_key

    return title_key(title)


def resolve_references(db: Session, entries: Iterable[PlaylistEntry] | None = None) -> int:
    """Fill playlist slots that name an external recording once the library has it."""
    from sonara.services import playlists as playlist_service
    from sonara.services.external_discovery import engine

    if entries is None:
        entries = db.scalars(select(PlaylistEntry).where(PlaylistEntry.external_recording_id.is_not(None),
                                                         PlaylistEntry.track_id.is_(None)).limit(2000))  # fmt: skip
    filled = 0
    touched: set[uuid.UUID] = set()
    for entry in list(entries):
        rec = db.get(ExternalRecording, entry.external_recording_id) if entry.external_recording_id else None
        if rec is None or entry.track_id is not None:
            continue
        found = engine.match_local(db, rec)
        if found is None:
            continue
        entry.track_id, rec.local_track_id, rec.matched_at = found, found, utcnow()
        touched.add(entry.playlist_id)
        filled += 1
    if touched:
        from sonara.models import Playlist

        for playlist_id in touched:
            playlist = db.get(Playlist, playlist_id)
            if playlist is not None:
                playlist_service._touch(db, playlist)
    db.flush()
    return filled


def on_tracks_added(db: Session, track_ids: list[uuid.UUID]) -> int:
    """Right after tracks were imported: resolve the wishlist entries and playlist slots they could be."""
    tracks = list(db.scalars(select(Track).where(Track.id.in_(track_ids)))) if track_ids else []
    if not tracks:
        return 0
    keys = {k for k in (_title_key(t.title) for t in tracks) if k}
    isrcs = {t.isrc for t in tracks if t.isrc}
    resolved = 0
    for item in db.scalars(select(WishlistItem).where(WishlistItem.status.in_(OPEN)).limit(5000)):
        if (item.isrc and item.isrc in isrcs) or _title_key(item.title) in keys:
            resolved += resolve(db, item)
    candidates = [
        entry
        for entry, rec in db.execute(
            select(PlaylistEntry, ExternalRecording)
            .join(ExternalRecording, ExternalRecording.id == PlaylistEntry.external_recording_id)
            .where(PlaylistEntry.track_id.is_(None))
            .limit(5000)
        ).all()
        if (rec.isrc and rec.isrc in isrcs) or rec.title_key in keys
    ]
    resolve_references(db, candidates)
    return resolved


def on_track_imported(db: Session, track_id: uuid.UUID) -> None:
    """Called where a track is imported (downloads, the inbox). Never fails the import: problems are logged."""
    try:
        with db.begin_nested():
            on_tracks_added(db, [track_id])
    except Exception:
        logger.warning("could not resolve wishlist entries", extra={"track_id": str(track_id)}, exc_info=True)


def reconcile() -> dict[str, int]:
    """Scheduled: follow downloads, resolve entries whose music arrived, fill playlist slots, and search again for
    entries whose search was lost (a worker restarted)."""
    from sonara.db.session import session_scope

    counts = {"added": 0, "references": 0, "searched": 0}
    with session_scope() as db:
        for item in db.scalars(select(WishlistItem).where(WishlistItem.status.in_(OPEN)).limit(2000)):
            before = item.status
            if item.download_job_id is not None:
                follow(db, item)
            if item.status != "added":
                resolve(db, item)
            if item.status == "added" and before != "added":
                counts["added"] += 1
            elif (
                item.status == "searching"
                and item.updated_at < utcnow() - SEARCH_STALE
                and counts["searched"] < 20
            ):
                search_now(db, item)
                counts["searched"] += 1
        counts["references"] = resolve_references(db)
    return counts
