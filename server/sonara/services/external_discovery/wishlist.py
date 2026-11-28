"""The discovery wishlist: music someone wants in their library, followed until it arrives.

States: ``interested`` → (``searching`` →) ``source_available`` → ``awaiting_approval`` / ``queued`` →
``processing`` → ``added``; or ``unavailable`` (no authorized source) or ``dismissed``. Sources are found among
authorized providers only (YouTube through the acquisition provider, matched like imports) and acquiring goes
through the acquisition engine, so authorized sources, approvals, quotas and duplicate checks apply. Entries resolve
on their own when matching music reaches the library, however it arrives.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import DownloadJob, ExternalRecording, Track, User, WishlistItem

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
              "downloading": "processing", "importing": "processing", "retrying": "queued"}  # fmt: skip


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
        related_track_id: uuid.UUID | None = None, note: str | None = None) -> WishlistItem:  # fmt: skip
    """Add a recording found by discovery, or something typed in by hand."""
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
                            album=(album or None) and album.strip()[:500], origin="manual", note=note)  # fmt: skip
    db.add(item)
    db.flush()
    resolve(db, item)
    return item


def update(db: Session, item: WishlistItem, fields: dict[str, Any]) -> WishlistItem:
    if "note" in fields:
        item.note = (fields["note"] or None) and str(fields["note"])[:2000]
    if fields.get("status") in ("dismissed", "interested"):
        item.status = fields["status"]
    db.flush()
    return item


def remove(db: Session, item: WishlistItem) -> None:
    db.delete(item)
    db.flush()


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
    if item.related_track_id is not None:
        from sonara.services.versions.service import request_detection

        request_detection(db, [item.related_track_id])  # link the version to its newly arrived original
    db.flush()
    return True


def find_source(db: Session, user: User, item: WishlistItem) -> WishlistItem:
    """Look for the recording among authorized sources (YouTube through the acquisition provider)."""
    from sonara.services.imports.find import search_candidates

    if item.status in ("added", "dismissed"):
        raise Conflict("This entry is closed.")
    item.status = "searching"
    db.flush()
    try:
        found = [c for c in search_candidates(title=item.title, artists=list(item.artists), album=item.album,
                                              duration_ms=item.duration_ms) if int(str(c["score"])) >= 80]  # fmt: skip
    except Exception as exc:
        item.status, item.message = "unavailable", f"Searching failed: {exc}"[:500]
        db.flush()
        return item
    if not found:
        item.status, item.message = "unavailable", "No authorized source was found."
    else:
        item.status, item.source_url = "source_available", str(found[0]["url"])
        item.message = f"{found[0].get('title')} ({found[0].get('channel') or 'unknown channel'})"[:500]
    db.flush()
    return item


def acquire(db: Session, user: User, item: WishlistItem, url: str | None = None) -> WishlistItem:
    """Request the recording from an authorized source (approvals and limits apply)."""
    from sonara.services import acquisition

    if not user.has_permission("acquisition.request"):
        raise Forbidden(
            "You do not have permission to request downloads.", details={"missing": ["acquisition.request"]}
        )
    if item.status in ("added", "dismissed"):
        raise Conflict("This entry is closed.")
    if url is None:
        if item.source_url is None:
            find_source(db, user, item)
        url = item.source_url
    if not url:
        raise Conflict("No authorized source was found for it.")
    result = acquisition.request(
        db, user, url, title_hint=item.title, artist_hint=item.artists[0] if item.artists else None
    )
    item.download_job_id, item.source_url = result.job.id, url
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
        if item.related_track_id is not None:
            from sonara.services.versions.service import request_detection

            request_detection(db, [item.related_track_id])
    elif job.state in ("failed", "cancelled", "rejected"):
        item.status, item.message = (
            "unavailable",
            job.message or f"The download {job.state.replace('_', ' ')}.",
        )
    else:
        item.status = JOB_STATES.get(job.state, item.status)
    db.flush()


def reconcile() -> dict[str, int]:
    """Scheduled: follow downloads and resolve entries whose music arrived."""
    from sonara.db.session import session_scope

    counts = {"added": 0}
    with session_scope() as db:
        for item in db.scalars(select(WishlistItem).where(WishlistItem.status.in_(OPEN)).limit(2000)):
            before = item.status
            if item.download_job_id is not None:
                follow(db, item)
            if item.status != "added":
                resolve(db, item)
            if item.status == "added" and before != "added":
                counts["added"] += 1
    return counts
