"""B5 (experience): lifecycle and safe removal (§51.49). Archiving and deleting stop monitoring and cancel the
collection's pending jobs (download jobs shared with other requesters keep going); recordings, playlists, history and
favorites are always kept. Media cleanup is a separate, previewed action: a ``cleanup_preview`` job lists recordings
referenced by other collections, playlists, storage policies, verified replicas or backups, and the unreferenced ones
that could go; ``cleanup`` (explicit confirmation) moves those to quarantine (restorable), never deletes, and never
touches read-only libraries. Owns job kinds ``cleanup_preview``, ``cleanup`` and ``report``.

The quarantine is the duplicates backup folder (``library/duplicates.py``): each file moves there with a
``duplicate_backups`` row, listed under Duplicate review → Backed-up files, where a person can put it back (the
library is rescanned and the recording returns). The library notices the files are gone at the next scan of their
library (requested at once) and removes the recordings after the usual grace period. Only people with
``library.manage`` can confirm a cleanup, because the media belongs to the whole library.

:func:`on_archived` and :func:`on_deleting` are called by the core inside its transaction.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import timedelta
from typing import Any

from sqlalchemy import Select, func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    AudioFile,
    Collection,
    CollectionJob,
    CollectionRequirement,
    DownloadJob,
    Favorite,
    LibraryRoot,
    MediaAssetLocation,
    MissingRecording,
    PlaylistEntry,
    Track,
    TrackArtist,
    User,
    WishlistItem,
)
from sonara.models.collections import JOB_ACTIVE
from sonara.services.collections import events, history, jobs

# Pending download states a collection may cancel: nothing was fetched yet.
PENDING_DOWNLOADS = ("queued", "awaiting_approval")
REASONS = ("other_collections", "playlists", "favorites", "storage_policy", "replica", "backup", "read_only",
           "no_files")  # fmt: skip
REASON_LABELS = {
    "other_collections": "Wanted by another collection",
    "playlists": "In a playlist",
    "favorites": "Someone liked it",
    "storage_policy": "Required by a storage policy",
    "replica": "Has a verified copy on another storage location",
    "backup": "Protected by a backup",
    "read_only": "In a read-only library",
    "no_files": "No file to move",
}
MAX_ITEMS = 10_000
INLINE_CLEANUP = 200
_CHUNK = 1000


# --- archive and delete -------------------------------------------------------------------------------------------


def _shared_download(db: Session, job: DownloadJob, collection: Collection) -> bool:
    """Whether a pending download someone or something else also waits for (a wishlist entry, another collection's
    requirement, a target playlist, another collection's request)."""
    origin = job.origin or {}
    if str(origin.get("collection_id")) != str(collection.id) or job.target_playlist_id is not None:
        return True
    if db.scalar(select(WishlistItem.id).where(WishlistItem.download_job_id == job.id).limit(1)) is not None:
        return True
    missing_ids = select(MissingRecording.id).where(MissingRecording.download_job_id == job.id)
    wanted_elsewhere = (
        select(CollectionRequirement.id)
        .join(Collection, Collection.id == CollectionRequirement.collection_id)
        .where(CollectionRequirement.missing_recording_id.in_(missing_ids),
               CollectionRequirement.collection_id != collection.id, CollectionRequirement.state == "eligible",
               Collection.state != "archived")
        .limit(1)
    )  # fmt: skip
    return db.scalar(wanted_elsewhere) is not None


def _stop(db: Session, collection: Collection, reason: str) -> dict[str, int]:
    """Cancel the collection's active jobs and its pending downloads nobody else waits for."""
    now = utcnow()
    cancelled = db.execute(update(CollectionJob).where(CollectionJob.collection_id == collection.id,
                                                       CollectionJob.state.in_(JOB_ACTIVE))
                           .values(state="cancelled", error=reason, finished_at=now)
                           .returning(CollectionJob.id)).all()  # fmt: skip
    downloads = 0
    from sonara.services import acquisition

    pending = db.scalars(select(DownloadJob).where(DownloadJob.state.in_(PENDING_DOWNLOADS),
                                                   DownloadJob.origin["collection_id"].astext == str(collection.id)))  # fmt: skip
    for job in pending:
        if _shared_download(db, job, collection):
            continue
        acquisition.cancel(db, job)
        job.message = reason
        downloads += 1
    db.flush()
    return {"jobs_cancelled": len(cancelled), "downloads_cancelled": downloads}


def on_archived(db: Session, collection: Collection) -> None:
    """After a collection is archived (inside that transaction): cancel its pending jobs (and pending downloads only
    it asked for). Recordings, playlists, favorites and history stay."""
    _stop(db, collection, "The collection was archived.")


def on_deleting(db: Session, collection: Collection) -> None:
    """Before a collection is deleted (inside that transaction). Its ``collection_jobs`` go with it (cascade), so a
    running one is cancelled first; pending downloads only it asked for are cancelled; other download jobs stay."""
    _stop(db, collection, "The collection was deleted.")


def on_transferred(db: Session, collection: Collection) -> None:
    """Before a collection gets another owner (inside that transaction): what was being fetched for it was requested
    in the old owner's name, so it stops. Its requirements are checked again for the new one."""
    _stop(db, collection, "The collection has a new owner.")


# --- what references a recording ---------------------------------------------------------------------------------


def _chunks(ids: list[uuid.UUID]) -> list[list[uuid.UUID]]:
    return [ids[i : i + _CHUNK] for i in range(0, len(ids), _CHUNK)]


def _ids(db: Session, stmt: Select[Any]) -> set[uuid.UUID]:
    return {row for row in db.scalars(stmt) if row is not None}


def collection_tracks(db: Session, collection: Collection) -> list[uuid.UUID]:
    """The owned recordings a collection points at (satisfied or chosen), in requirement order."""
    rows = db.execute(select(CollectionRequirement.satisfied_track_id, CollectionRequirement.track_id)
                      .where(CollectionRequirement.collection_id == collection.id)
                      .order_by(CollectionRequirement.sort_key, CollectionRequirement.id)).all()  # fmt: skip
    return list(dict.fromkeys(t for pair in rows for t in pair if t is not None))


def _storage_policies(db: Session, files: list[AudioFile]) -> set[uuid.UUID]:
    """Files an enabled routing rule (place, replicate, migrate) matches: storage policies want them where they are."""
    from sonara.models import StorageRoutingRule
    from sonara.models.storage import RULE_ACTIONS
    from sonara.services.storage import routing

    if (
        not files
        or db.scalar(select(StorageRoutingRule.id).where(StorageRoutingRule.enabled.is_(True)).limit(1))
        is None
    ):
        return set()
    contexts = routing.contexts_for(db, files)
    wanted: set[uuid.UUID] = set()
    for action in RULE_ACTIONS:
        for audio in files:
            ctx = contexts[audio.id]
            for rule in routing.rules(db, action, routing.content_types_for(ctx)):
                if routing.matches(db, rule.conditions, ctx):
                    wanted.add(audio.id)
                    break
    return wanted


def analyze(db: Session, collection: Collection, track_ids: list[uuid.UUID]) -> list[dict[str, Any]]:
    """For each recording: why it must stay (``reasons``, see :data:`REASONS`) or that nothing references it. Reads
    in batches of 1,000 (set-based queries, no per-track loops over the library)."""
    by_track: dict[uuid.UUID, set[str]] = defaultdict(set)
    files: dict[uuid.UUID, list[AudioFile]] = defaultdict(list)
    for part in _chunks(track_ids):
        for col in (CollectionRequirement.satisfied_track_id, CollectionRequirement.track_id):
            for tid in _ids(db, select(col).where(in_values(col, part),
                                                  CollectionRequirement.collection_id != collection.id).distinct()):  # fmt: skip
                by_track[tid].add("other_collections")
        for tid in _ids(
            db, select(PlaylistEntry.track_id).where(in_values(PlaylistEntry.track_id, part)).distinct()
        ):
            by_track[tid].add("playlists")
        for tid in _ids(db, select(Favorite.entity_id).where(Favorite.entity_type == "track",
                                                              in_values(Favorite.entity_id, part)).distinct()):  # fmt: skip
            by_track[tid].add("favorites")
        for audio in db.scalars(
            select(AudioFile).where(in_values(AudioFile.track_id, part), AudioFile.status == "present")
        ):
            assert audio.track_id is not None
            files[audio.track_id].append(audio)
    all_files = [a for group in files.values() for a in group]
    file_track = {a.id: a.track_id for a in all_files}
    for part in _chunks(list(file_track)):
        for asset_id, role, verify_ok in db.execute(select(MediaAssetLocation.asset_id, MediaAssetLocation.role,
                                                           MediaAssetLocation.verify_ok).where(
            MediaAssetLocation.asset_type == "audio", in_values(MediaAssetLocation.asset_id, part),
            MediaAssetLocation.state.in_(("present", "archived", "restoring")))).all():  # fmt: skip
            copy_of = file_track.get(asset_id)
            if copy_of is None:
                continue
            if role in ("backup", "archive"):
                by_track[copy_of].add("backup")
            elif verify_ok:
                by_track[copy_of].add("replica")
    for audio_id in _storage_policies(db, all_files):
        wanted_by = file_track.get(audio_id)
        if wanted_by is not None:
            by_track[wanted_by].add("storage_policy")
    read_only = set(db.scalars(select(LibraryRoot.id).where(LibraryRoot.read_only.is_(True))))
    for tid in track_ids:
        present = files.get(tid, [])
        if not present:
            by_track[tid].add("no_files")
        elif all(a.library_root_id in read_only for a in present):
            by_track[tid].add("read_only")
    titles: dict[uuid.UUID, str] = {}
    artists: dict[uuid.UUID, str] = {}
    for part in _chunks(track_ids):
        titles.update(dict(db.execute(select(Track.id, Track.title).where(in_values(Track.id, part))).all()))
        for tid, name in db.execute(select(TrackArtist.track_id, Artist.name).join(Artist, Artist.id == TrackArtist.artist_id)
                                    .where(in_values(TrackArtist.track_id, part), TrackArtist.role == "primary")
                                    .order_by(TrackArtist.track_id, TrackArtist.position)).all():  # fmt: skip
            artists.setdefault(tid, name)
    out = []
    for tid in track_ids:
        if tid not in titles:
            continue  # gone meanwhile
        reasons = sorted(by_track.get(tid, set()), key=REASONS.index)
        size = sum(a.size_bytes or 0 for a in files.get(tid, []))
        out.append({"track_id": str(tid), "title": titles[tid], "artist": artists.get(tid), "reasons": reasons,
                    "removable": not reasons, "size_bytes": size})  # fmt: skip
    return out


def _summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {reason: sum(1 for i in items if reason in i["reasons"]) for reason in REASONS}
    removable = [i for i in items if i["removable"]]
    return {"total": len(items), "removable": len(removable), "protected": len(items) - len(removable),
            "removable_bytes": sum(i["size_bytes"] for i in removable), "counts": counts,
            "labels": REASON_LABELS}  # fmt: skip


# --- preview ------------------------------------------------------------------------------------------------------


def cleanup_preview(db: Session, user: User, collection: Collection) -> CollectionJob:
    """``POST /collections/{id}/cleanup-preview``: a ``cleanup_preview`` job."""
    job, _ = jobs.create(db, "cleanup_preview", collection=collection, user=user,
                         job_key=f"cleanup_preview:{collection.id}")  # fmt: skip
    return job


@jobs.handler("cleanup_preview")
def _run_preview(db: Session, job: CollectionJob) -> dict[str, Any]:
    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    if collection is None:
        raise NotFound("Collection not found.")
    track_ids = collection_tracks(db, collection)
    items = analyze(db, collection, track_ids)
    job.state = "ready"  # waits for a person to confirm (or expires after jobs.PREVIEW_TTL)
    job.expires_at = utcnow() + jobs.PREVIEW_TTL
    return {**_summary(items), "items": items[:MAX_ITEMS], "truncated": len(items) > MAX_ITEMS,
            "notice": "Nothing has been removed. Confirming moves only the removable recordings' files to the "
                      "backup folder, where they can be put back."}  # fmt: skip


# --- confirmed cleanup -------------------------------------------------------------------------------------------


def _preview_job(db: Session, collection: Collection, preview_job_id: uuid.UUID) -> CollectionJob:
    job = db.get(CollectionJob, preview_job_id)
    if job is None or job.collection_id != collection.id or job.kind != "cleanup_preview":
        raise NotFound("Cleanup preview not found.")
    if job.state != "ready" or (job.expires_at is not None and job.expires_at < utcnow()):
        raise Conflict("This preview is no longer valid; make a new one.", details={"state": job.state})
    return job


def cleanup(db: Session, user: User, collection: Collection, *, preview_job_id: uuid.UUID,
            track_ids: list[uuid.UUID]) -> dict[str, Any]:  # fmt: skip
    """``POST /collections/{id}/cleanup``: move the confirmed unreferenced recordings to quarantine (the duplicates
    backup folder, restorable). Only recordings the preview listed as removable and that are still unreferenced now
    move; the rest are reported as skipped. Large cleanups run as a ``cleanup`` job (``{"job": …}``)."""
    from sonara.services import demo

    demo.refuse(user, "shared_changes")
    if not user.has_permission("library.manage"):
        raise Forbidden("Removing recordings from the library needs library.manage.",
                        details={"missing": ["library.manage"]})  # fmt: skip
    preview = _preview_job(db, collection, preview_job_id)
    allowed = {
        uuid.UUID(i["track_id"]) for i in (preview.result or {}).get("items", []) if i.get("removable")
    }
    asked = list(dict.fromkeys(track_ids))
    unknown = [t for t in asked if t not in allowed]
    if unknown:
        raise ValidationFailed({"track_ids": [f"{len(unknown)} of these weren't removable in the preview"]})
    preview.state, preview.finished_at = "completed", utcnow()
    db.flush()
    if len(asked) > INLINE_CLEANUP:
        job, _ = jobs.create(db, "cleanup", collection=collection, user=user,
                             params={"track_ids": [str(t) for t in asked], "preview_job_id": str(preview.id)})  # fmt: skip
        from sonara.schemas.collections import JobOut

        return {"job": JobOut.model_validate(job).model_dump(mode="json")}
    return _move(db, user, collection, asked)


@jobs.handler("cleanup")
def _run_cleanup(db: Session, job: CollectionJob) -> dict[str, Any]:
    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    user = db.get(User, job.created_by_id) if job.created_by_id else None
    if collection is None or user is None:
        raise NotFound("Collection not found.")
    if not user.has_permission("library.manage"):
        raise Forbidden("Removing recordings from the library needs library.manage.")
    ids = [uuid.UUID(t) for t in (job.params or {}).get("track_ids", [])]
    return _move(db, user, collection, ids, job=job)


def _move(db: Session, user: User, collection: Collection, track_ids: list[uuid.UUID], *,
          job: CollectionJob | None = None) -> dict[str, Any]:  # fmt: skip
    """Re-check every recording now, then move the files of those still unreferenced to the backup folder."""
    from sonara.services import audit
    from sonara.services.library import duplicates, scanner

    fresh = {uuid.UUID(i["track_id"]): i for i in analyze(db, collection, track_ids)}
    from sonara.services.vault import protection

    removable = [tid for tid in track_ids if (fresh.get(tid) or {}).get("removable")]
    candidates = list(db.scalars(select(AudioFile).join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
                  .where(AudioFile.track_id.in_(removable), AudioFile.status == "present",
                         LibraryRoot.read_only.is_(False)))) if removable else []  # fmt: skip
    operation = protection.guard(db, "collections.cleanup", actor_id=user.id, origin=protection.current_origin(),
                                 media=[protection.audio_media(db, audio) for audio in candidates],
                                 summary=f"Cleaning up “{collection.name}” ({len(removable)} recordings)")  # fmt: skip
    base = duplicates.backup_base(duplicates.settings(db))
    moved: list[str] = []
    skipped: list[dict[str, Any]] = []
    files = 0
    size = 0
    roots: set[uuid.UUID] = set()
    for n, tid in enumerate(track_ids):
        item = fresh.get(tid)
        if item is None:
            skipped.append({"track_id": str(tid), "reasons": ["gone"]})
            continue
        if not item["removable"]:
            skipped.append({"track_id": str(tid), "reasons": item["reasons"]})
            continue
        track = db.get(Track, tid)
        assert track is not None
        try:
            with db.begin_nested():
                for audio in db.scalars(
                    select(AudioFile).where(AudioFile.track_id == tid, AudioFile.status == "present")
                ):
                    root = db.get(LibraryRoot, audio.library_root_id)
                    if root is None or root.read_only:
                        continue
                    duplicates._back_up(db, audio, root, base, group=None, kept=track, user=user,
                                        reason="collection_cleanup")  # fmt: skip
                    files += 1
                    size += audio.size_bytes or 0
                    roots.add(root.id)
                db.flush()
        except (OSError, Conflict) as exc:
            skipped.append({"track_id": str(tid), "reasons": ["move_failed"], "message": str(exc)[:200]})
            continue
        moved.append(str(tid))
        if job is not None and n % 25 == 0 and not jobs.heartbeat(db, job):
            break
    for root_id in roots:
        scanner.request_scan(db, root_id=root_id, kind="incremental", trigger="manual", requested_by=user)
    details = {"moved": len(moved), "files": files, "bytes": size, "skipped": len(skipped)}
    history.record(db, collection, "cleanup", actor_id=user.id, details=details)
    audit.record(db, "collections.cleanup", actor=user, target_type="collection", target_id=collection.id,
                 details={"name": collection.name, **details})  # fmt: skip
    events.publish(db, collection, "collection.updated", {"change": "cleanup", "changed": ["media"]})
    protection.finish(db, operation.id, status="completed")
    return {"moved": len(moved), "files": files, "bytes": size, "skipped": skipped, "track_ids": moved,
            "where": "Duplicate review → Backed-up files", "restorable": True}  # fmt: skip


# --- report -------------------------------------------------------------------------------------------------------


@jobs.handler("report")
def _run_report(db: Session, job: CollectionJob) -> dict[str, Any]:
    """A collection's report (Flow's weekly collection report, B4): its statistics and what happened in the last
    ``params.days`` days (default 7), from stored data only."""
    from sonara.services.collections import service

    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    if collection is None:
        raise NotFound("Collection not found.")
    days = max(1, min(366, int((job.params or {}).get("days") or 7)))
    since = utcnow() - timedelta(days=days)
    from sonara.models import CollectionHistory

    rows = db.execute(select(CollectionHistory.action, func.sum(CollectionHistory.count))
                      .where(CollectionHistory.collection_id == collection.id, CollectionHistory.updated_at >= since)
                      .group_by(CollectionHistory.action)).all()  # fmt: skip
    return {"collection_id": str(collection.id), "name": collection.name, "days": days,
            "statistics": service.stats_out(collection), "activity": {a: int(n or 0) for a, n in rows}}  # fmt: skip
