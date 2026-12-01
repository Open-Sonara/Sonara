"""Find acquisition sources (e.g. on YouTube) for imported entries that are not in the library.

Typical use: a Spotify export lists tracks you don't own yet. For each one Sonara searches the provider
(YouTube Music songs first), scores every result with the matching engine against the imported title,
artists, album and exact duration, and stores the best candidates with their explanations. Confident
matches (auto threshold) can be acquired automatically; everything else waits for review. Acquisition
is still subject to the administrator's authorized-source policy.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import ImportBatch, ImportEntry, User
from sonara.providers.acquisition import registry
from sonara.providers.acquisition.base import SINGLE_KINDS, AcquisitionError, InvalidSource, MediaInfo
from sonara.providers.acquisition.youtube import guess_artist_title
from sonara.services import acquisition, matching
from sonara.services.imports.service import recount, thresholds
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

SEARCH_LIMIT = 6
FINDABLE = ("unmatched", "review", "pending")


def _candidate(media: MediaInfo) -> matching.Candidate:
    artist: str | None
    if media.track and media.artist:
        artist, title = media.artist.split(",")[0].strip(), media.track
    else:
        artist, title = guess_artist_title(media.title, media.uploader, artist=media.artist)
    return matching.Candidate(
        title=title,
        artists=[artist] if artist else [],
        album=media.album,
        duration_ms=media.duration_s * 1000 if media.duration_s else None,
    )


def search_candidates(
    *,
    title: str,
    artists: list[str],
    album: str | None,
    duration_ms: int | None,
    explicit: bool | None = None,
    provider_id: str = "youtube",
) -> list[dict[str, object]]:
    """Search ``provider_id`` for a track and return scored candidates, best first (no database writes)."""
    provider = registry.get(provider_id)
    query = f"{artists[0] if artists else ''} {title}".strip()
    ref = matching.TrackRef(
        title=title, artists=tuple(artists), album=album, duration_ms=duration_ms, explicit=explicit
    )
    scored: list[dict[str, object]] = []
    for media in provider.search(query, limit=SEARCH_LIMIT):
        if media.is_live or media.availability in (
            "private",
            "needs_auth",
            "subscriber_only",
            "premium_only",
        ):
            continue
        candidate = _candidate(media)
        result = matching.score(ref, candidate)
        scored.append(
            {
                "url": media.ref.canonical_url,
                "title": candidate.title,
                "artist": candidate.artists[0] if candidate.artists else None,
                "channel": media.uploader,
                "duration_s": media.duration_s,
                "score": result.score,
                "factors": result.factors,
            }
        )
    scored.sort(key=lambda c: int(str(c["score"])), reverse=True)
    return scored[:5]


def own_source(entry: ImportEntry) -> dict[str, object] | None:
    """The entry's own source when its service offers the file itself (Jamendo, the Internet Archive, feeds)."""
    if not entry.source_url:
        return None
    try:
        provider, ref = registry.parse(entry.source_url)
    except InvalidSource:
        return None
    if provider.id == "youtube" or ref.kind not in SINGLE_KINDS:
        return None
    return {"url": ref.canonical_url, "title": entry.title, "artist": entry.artists[0] if entry.artists else None,
            "channel": provider.name, "duration_s": entry.duration_ms // 1000 if entry.duration_ms else None,
            "score": 100, "factors": {"own_source": True}}  # fmt: skip


def search_entry(entry: ImportEntry, provider_id: str = "youtube") -> list[dict[str, object]]:
    own = own_source(entry)
    if own is not None:
        return [own]
    return search_candidates(
        title=entry.title, artists=list(entry.artists or []), album=entry.album, duration_ms=entry.duration_ms,
        explicit=entry.explicit, provider_id=provider_id,
    )  # fmt: skip


def request_find(
    db: Session,
    batch: ImportBatch,
    user: User,
    *,
    entry_ids: Sequence[uuid.UUID],
    all_unmatched: bool,
    download: bool,
    auto: bool = False,
) -> int:
    if batch.state in ("queued", "matching"):
        raise Conflict("This import is already being processed.")
    if download and not user.has_permission("acquisition.request"):
        raise Forbidden("You need permission to request downloads.")
    stmt = select(ImportEntry.id).where(ImportEntry.batch_id == batch.id, ImportEntry.status.in_(FINDABLE))
    if not all_unmatched:
        if not entry_ids:
            raise ValidationFailed({"entry_ids": ["choose entries or set all_unmatched"]})
        stmt = stmt.where(in_values(ImportEntry.id, entry_ids))
    ids = [str(i) for i in db.scalars(stmt.order_by(ImportEntry.position))]
    if not ids:
        raise ValidationFailed({"entry_ids": ["there are no unmatched entries to search for"]})
    batch.options = {
        **(batch.options or {}),
        "find": {"entry_ids": ids, "download": download, "requested_by": str(user.id), "total": len(ids),
                 "done": 0, "found": 0, "queued": 0, "not_authorized": 0, "auto": auto},
    }  # fmt: skip
    batch.state, batch.heartbeat_at = "queued", utcnow()
    db.flush()
    dispatch.enqueue_after_commit(db, "imports.find_sources", queue="default", batch_id=str(batch.id))
    return len(ids)


def _notify_found(db: Session, batch: ImportBatch, counters: dict[str, int], *, download: bool) -> None:
    """The import's notification when matching was followed by a source search chosen at creation."""
    from sonara.services import notifications

    parts = [f"{batch.matched} in your library"]
    if counters["found"]:
        parts.append(f"sources found for {counters['found']}")
    if download and counters["queued"]:
        parts.append(f"{counters['queued']} downloading")
    if download and counters["not_authorized"]:
        parts.append(f"{counters['not_authorized']} not from an authorized source")
    if batch.review:
        parts.append(f"{batch.review} to review")
    notifications.notify(db, batch.owner_id, "imports", f"Import “{batch.name}” is ready",
                         ", ".join(parts) + ".", data={"import_id": str(batch.id)})  # fmt: skip


def run_find(batch_id: uuid.UUID) -> str:
    session_factory = get_sessionmaker()
    with session_factory() as db:
        claimed = db.execute(
            update(ImportBatch)
            .where(ImportBatch.id == batch_id, ImportBatch.state == "queued")
            .values(state="matching", heartbeat_at=utcnow())
            .returning(ImportBatch.options)
        ).first()
        db.commit()
        if claimed is None:
            return "skipped"
        job = dict((claimed[0] or {}).get("find") or {})
        if not job:
            db.execute(update(ImportBatch).where(ImportBatch.id == batch_id).values(state="ready"))
            db.commit()
            return "skipped"
        limits = thresholds(db)
        user = db.get(User, uuid.UUID(str(job["requested_by"])))
        counters = {"done": 0, "found": 0, "queued": 0, "not_authorized": 0}
        try:
            for raw_id in job.get("entry_ids", []):
                batch = db.get(ImportBatch, batch_id)
                if batch is None or batch.state == "cancelled":
                    return "cancelled"
                entry = db.get(ImportEntry, uuid.UUID(str(raw_id)))
                if entry is None or entry.status not in FINDABLE:
                    counters["done"] += 1
                    continue
                try:
                    candidates = search_entry(entry)
                except AcquisitionError as exc:
                    logger.info("source search failed", extra={"entry": str(entry.id), "reason": str(exc)})
                    candidates = []
                best = candidates[0] if candidates else None
                best_score = int(str(best["score"])) if best else None
                entry.found_candidates = candidates
                entry.found_score = best_score
                entry.found_url = (
                    str(best["url"])
                    if best and best_score is not None and best_score >= limits.review
                    else None
                )
                entry.found_at = utcnow()
                if entry.found_url:
                    counters["found"] += 1
                if (
                    job.get("download")
                    and user is not None
                    and best_score is not None
                    and best_score >= limits.auto
                ):
                    try:
                        acquisition.request(
                            db,
                            user,
                            entry.found_url or "",
                            import_entry_id=entry.id,
                            title_hint=entry.title,
                            artist_hint=entry.artists[0] if entry.artists else None,
                        )
                        counters["queued"] += 1
                    except (Forbidden, ValidationFailed):
                        counters["not_authorized"] += 1
                counters["done"] += 1
                batch.options = {**(batch.options or {}), "find": {**job, **counters}}
                batch.heartbeat_at = utcnow()
                db.commit()
            batch = db.get(ImportBatch, batch_id)
            assert batch is not None
            recount(db, batch)
            batch.state = "applied" if batch.playlist_id else "ready"
            batch.options = {**(batch.options or {}), "find": {**job, **counters, "finished": True}}
            if job.get("auto"):
                _notify_found(db, batch, counters, download=bool(job.get("download")))
            db.commit()
            return batch.state
        except Exception as exc:
            db.rollback()
            db.execute(
                update(ImportBatch)
                .where(ImportBatch.id == batch_id)
                .values(state="failed", error=f"Searching for sources failed: {type(exc).__name__}"[:2000])
            )
            db.commit()
            raise
