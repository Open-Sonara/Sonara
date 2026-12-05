"""Replication: extra copies of files on other locations (contract §9, spec §50.11).

A copy is copied and verified like a migration's, then recorded as a ``media_asset_locations`` row with the job's
role (``secondary``, ``backup`` or ``replica``). Nothing switches: the file's primary copy, its track and its id stay
as they are, so a replica never shows up as another song. Readers fail over to copies when the primary can't be
read (``media.copies``); ``preferred_for_streaming`` puts one copy first.

Triggers: a person (``POST /storage/replications``), ``replicate`` rules with ``schedule=on_import`` (files that just
entered the library are added to one open on-import job per rule: :func:`add_on_import`), scheduled rules
(``jobs.tiering``) and Flow.

Replication is not a backup strategy on its own: keep database backups and versioned or protected copies too.

Phase 34: selections may include music videos (copied from the videos folder or their storage location, recorded as
``asset_type='video'`` copies of the video file) and stored streaming variants (``asset_type='variant'``, copied
from a present copy of the variant). A copy that failed its integrity check is replaced (the new copy is verified
before the old object goes); audio whose content is on the destination already (``content_hash``: a primary there
or a verified copy of another file) isn't copied again. Files found by library scans follow ``on_import`` rules
too (``routing.after_import_many``, batched per scan checkpoint).
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Literal, cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    AudioFile,
    LibraryRoot,
    MediaAssetLocation,
    StorageJobItem,
    StorageLocation,
    StorageReplicationJob,
    StorageRoutingRule,
    User,
    VideoFile,
)
from sonara.services import audit
from sonara.services.storage import media, objects, registry, usage
from sonara.services.storage.base import ObjectNotFound, ProviderUnavailable, ReadOnlyLocation, StorageError
from sonara.services.storage.jobs import common, migration
from sonara.services.storage.jobs import selection as selections
from sonara.services.storage.jobs.common import REPLICATION, ItemSkipped, PauseJob

logger = logging.getLogger("sonara.storage.replication")

Role = Literal["secondary", "backup", "replica"]
ON_IMPORT_WINDOW = timedelta(seconds=60)  # imports within a minute are copied by one job


def create(
    db: Session,
    *,
    selection: dict[str, Any],
    destination: StorageLocation,
    actor: User | None,
    role: Role = "replica",
    name: str | None = None,
    verify: Literal["checksum", "size"] = "checksum",
    schedule_at: datetime | None = None,
    trigger: Literal["manual", "rule", "flow", "on_import"] = "manual",
    rule: StorageRoutingRule | None = None,
    audio_ids: list[uuid.UUID] | None = None,
    ip: str | None = None,
    origin: dict[str, Any] | None = None,
    candidates: migration.Candidates | None = None,
) -> StorageReplicationJob:
    """A replication job, estimated in the background like a migration (``audio_ids``: estimated right away). Jobs
    not made by a person start by themselves once estimated."""
    destination = migration._destination(db, destination.id)
    if role not in ("secondary", "backup", "replica"):
        raise ValidationFailed({"role": ["must be secondary, backup or replica"]})
    if verify not in ("checksum", "size"):
        raise ValidationFailed({"verify": ["must be checksum or size"]})
    if audio_ids is not None and candidates is None:
        candidates = migration.Candidates(audio=audio_ids)
    normalized = selection if candidates is not None else selections.normalize(selection)
    job = StorageReplicationJob(name=(name or f"Copy to {destination.name}")[:200], state="estimating",
                                selection=normalized, destination_location_id=destination.id, verify=verify,
                                schedule_at=schedule_at, rule_id=rule.id if rule else None, trigger=trigger, role=role,
                                created_by_id=actor.id if actor else None, origin=origin)  # fmt: skip
    db.add(job)
    db.flush()
    common._audit(db, job, "create", actor, ip, destination=destination.name, role=role, trigger=trigger)
    if candidates is not None:
        migration.plan(db, job, candidates.audio, video_ids=candidates.video, variant_ids=candidates.variant,
                       more=candidates.more)  # fmt: skip
    else:
        common.enqueue_estimate(db, job)
    return job


def estimate(job_id: uuid.UUID) -> str:
    """``storage.job_estimate`` for a replication."""
    with session_scope() as db:
        job = db.scalar(
            select(StorageReplicationJob).where(StorageReplicationJob.id == job_id).with_for_update()
        )
        if job is None or job.state != "estimating":
            return "skipped"
        destination = (
            db.get(StorageLocation, job.destination_location_id) if job.destination_location_id else None
        )
        found = migration.candidates_for(db, job, destination)
        migration.plan(
            db, job, found.audio, video_ids=found.video, variant_ids=found.variant, more=found.more
        )
        return str(job.state)


def run(job_id: uuid.UUID, worker_id: str | None = None) -> str:
    """``storage.replication_run``."""
    return common.run(REPLICATION, job_id, process_item, worker_id=worker_id)


def _existing(db: Session, asset_type: str, asset_id: uuid.UUID, destination: StorageLocation) -> str | None:
    """Raises :class:`ItemSkipped` when the asset has a copy on the destination that hasn't failed a check. Returns
    the key of a present copy that failed its integrity check (``verify_ok`` false), which the new copy replaces."""
    existing = common.copy_row(db, asset_type, asset_id, destination.id)
    if common.is_backup_copy(existing) or common.protection_holds(existing):
        # Phase 36: a backup (or another protected copy) is never replaced or reused by replication
        raise ItemSkipped(f"It has a protected backup copy on “{destination.name}”.")
    if existing is None or existing.state not in ("present", "archived", "restoring"):
        return None
    if existing.verify_ok is not False:
        raise ItemSkipped(f"It has a copy on “{destination.name}” already.")
    return existing.object_key if existing.state == "present" else None


def _replace_failed(db: Session, old_key: str | None, destination: StorageLocation, new_key: str) -> None:
    """After a verified copy replaced one that failed its integrity check under another key, delete the old object
    (a copy Sonara made; never a primary: ``objects.delete`` refuses those)."""
    if not old_key or old_key == new_key:
        return
    with common.suppress_storage_errors("replace failed copy", key=old_key):
        with contextlib.suppress(ObjectNotFound):
            objects.delete(db, destination, old_key, actor=None,
                           reason="Replaced a copy that failed its integrity check", size=None)  # fmt: skip
        db.commit()


def process_item(db: Session, job: StorageReplicationJob, item: StorageJobItem) -> int:
    """Copy one file from its best readable copy, verify it and record it. Returns its size."""
    if item.asset_type == "video":
        return _replicate_video(db, job, item)
    if item.asset_type == "variant":
        return _replicate_variant(db, job, item)
    audio = db.get(AudioFile, item.asset_id)
    if audio is None:
        raise ItemSkipped("The file was removed from the library.")
    try:
        destination = common.check_destination(db, job)
    except Conflict as exc:
        raise PauseJob(exc.message) from None
    primary_location = db.scalar(
        select(LibraryRoot.storage_location_id).where(LibraryRoot.id == audio.library_root_id)
    )
    if primary_location == destination.id:
        raise ItemSkipped(f"Its primary copy is on “{destination.name}” already.")
    failed = _existing(db, "audio", audio.id, destination)
    if audio.content_hash is not None and migration.has_identical(
        db, destination, audio.content_hash, exclude=audio.id
    ):
        raise ItemSkipped(f"A file with the same content is on “{destination.name}” already (verified).")
    sources = [c for c in media.copies(db, audio, purpose="read")
               if c.readable and c.role != "cache" and c.location.id != destination.id]  # fmt: skip
    if not sources:
        raise ProviderUnavailable(
            "No copy of this file can be read right now.", location_id=item.source_location_id
        )
    source = sources[0]
    adapter = registry.adapter_for(db, destination)
    key = common.free_key(adapter, audio.relative_path)
    item.dest_key = key
    item.source_location_id, item.source_key = source.location.id, source.key
    db.commit()
    result = objects.copy(db, source.location, source.key, destination, key, verify_mode=cast(Literal["checksum", "size"], job.verify),
                          if_none_match=True)  # fmt: skip
    size = int(result.info.size)
    usage.count(destination.id, replication=size)
    now = utcnow()
    common.upsert_copy(db, "audio", audio.id, destination.id, object_key=key, role=job.role, state="present",
                       preferred_for_streaming=False, size_bytes=size, checksum_sha256=result.sha256,
                       etag=result.info.etag, object_version=result.info.version,
                       storage_class=result.info.storage_class or destination.storage_class, verified_at=now,
                       verify_ok=True, last_seen_at=now, job_item_id=item.id, restore_requested_at=None,
                       restore_expires_at=None)  # fmt: skip
    item.checksum_sha256 = result.sha256
    db.commit()
    _replace_failed(db, failed, destination, key)
    return size


def _record(db: Session, job: StorageReplicationJob, item: StorageJobItem, asset_type: str, asset_id: uuid.UUID,
            destination: StorageLocation, key: str, result: objects.CopyResult) -> int:  # fmt: skip
    size = int(result.info.size)
    usage.count(destination.id, replication=size)
    now = utcnow()
    common.upsert_copy(db, asset_type, asset_id, destination.id, object_key=key, role=job.role, state="present",
                       preferred_for_streaming=False, size_bytes=size, checksum_sha256=result.sha256,
                       etag=result.info.etag, object_version=result.info.version,
                       storage_class=result.info.storage_class or destination.storage_class, verified_at=now,
                       verify_ok=True, last_seen_at=now, job_item_id=item.id, restore_requested_at=None,
                       restore_expires_at=None)  # fmt: skip
    item.checksum_sha256 = result.sha256
    db.commit()
    return size


def _replicate_video(db: Session, job: StorageReplicationJob, item: StorageJobItem) -> int:
    """Copy a music video's file (from the videos folder or its storage location) and record the copy."""
    video = db.get(VideoFile, item.asset_id)
    if video is None:
        raise ItemSkipped("The video file was removed.")
    if video.status != "present":
        raise ItemSkipped("The video file is missing.")
    try:
        destination = common.check_destination(db, job)
    except Conflict as exc:
        raise PauseJob(exc.message) from None
    if video.storage_location_id == destination.id:
        raise ItemSkipped(f"The video is kept on “{destination.name}” already.")
    failed = _existing(db, "video", video.id, destination)
    adapter = registry.adapter_for(db, destination)
    key = common.free_key(adapter, video.relative_path)
    item.dest_key = key
    item.source_location_id, item.source_key = video.storage_location_id, video.relative_path
    db.commit()
    result = migration.copy_video(
        db, video, destination, key, verify=cast(Literal["checksum", "size"], job.verify)
    )
    size = _record(db, job, item, "video", video.id, destination, key, result)
    _replace_failed(db, failed, destination, key)
    return size


def _replicate_variant(db: Session, job: StorageReplicationJob, item: StorageJobItem) -> int:
    """Copy a stored streaming variant from one of its present copies (verified copies first). An outdated variant,
    or one of a retired file, is skipped (Phase 36: never replicated; a current one is made instead)."""
    try:
        destination = common.check_destination(db, job)
    except Conflict as exc:
        raise PauseJob(exc.message) from None
    if not _variant_current(db, item.asset_id):
        raise ItemSkipped("The variant is outdated or its file was replaced; it isn't copied.")
    failed = _existing(db, "variant", item.asset_id, destination)
    sources = list(db.scalars(select(MediaAssetLocation).where(
        MediaAssetLocation.asset_type == "variant", MediaAssetLocation.asset_id == item.asset_id,
        MediaAssetLocation.state == "present", MediaAssetLocation.location_id != destination.id)
        .order_by(MediaAssetLocation.verify_ok.desc().nulls_last())))  # fmt: skip
    if not sources:
        raise ItemSkipped("The variant has no stored copy to copy from any more.")
    adapter = registry.adapter_for(db, destination)
    last: StorageError | None = None
    for source in sources:
        location = db.get(StorageLocation, source.location_id)
        if location is None or not location.enabled:
            continue
        key = common.free_key(adapter, source.object_key)
        item.dest_key, item.source_location_id, item.source_key = key, location.id, source.object_key
        db.commit()
        try:
            result = objects.copy(db, location, source.object_key, destination, key,
                                  verify_mode=cast(Literal["checksum", "size"], job.verify), if_none_match=True)  # fmt: skip
        except (ObjectNotFound, ProviderUnavailable) as exc:
            last = exc
            continue
        size = _record(db, job, item, "variant", item.asset_id, destination, key, result)
        _replace_failed(db, failed, destination, key)
        return size
    raise last or ProviderUnavailable("No copy of this variant can be read right now.",
                                      location_id=item.source_location_id)  # fmt: skip


def _variant_current(db: Session, variant_id: uuid.UUID) -> bool:
    from sonara.models import AudioFile, AudioVariant
    from sonara.services.storage import variants as stored

    variant = db.get(AudioVariant, variant_id)
    audio = db.get(AudioFile, variant.audio_file_id) if variant is not None else None
    if variant is None or audio is None or audio.status == "retired":
        return False
    return stored.is_current(variant, audio, stored.profile(db, variant.profile_key))


# --- on-import replication ----------------------------------------------------------------------------------------


def add_on_import(
    db: Session, rule: StorageRoutingRule, audio: AudioFile | VideoFile
) -> StorageReplicationJob | None:
    """Add a file that just entered the library to its rule's open on-import job (made when there's none). The job
    starts a minute after its first file; files arriving while it runs are copied by it too. A video file (a
    ``video`` rule) goes into the rule's own job the same way."""
    destination = db.get(StorageLocation, rule.location_id)
    if destination is None:
        return None
    asset_type = "video" if isinstance(audio, VideoFile) else "audio"
    existing = common.copy_row(db, asset_type, audio.id, destination.id)
    if (
        existing is not None
        and existing.state in ("present", "archived", "restoring")
        and existing.verify_ok is not False
    ):
        return None  # it has a copy there already
    job = db.scalar(select(StorageReplicationJob).where(
        StorageReplicationJob.rule_id == rule.id, StorageReplicationJob.trigger == "on_import",
        StorageReplicationJob.state.in_(("scheduled", "running"))).order_by(StorageReplicationJob.created_at.desc())
        .limit(1).with_for_update())  # fmt: skip
    if job is None:
        verify = (
            (rule.options or {}).get("verify")
            if (rule.options or {}).get("verify") in ("checksum", "size")
            else "checksum"
        )
        job = StorageReplicationJob(
            name=f"Copy new files to {destination.name}"[:200], state="scheduled",
            selection={"kind": "tracks", "ids": [], "filters": None, "all_files": False,
                       **({"media": ["video"]} if asset_type == "video" else {})},
            destination_location_id=destination.id, verify=verify, schedule_at=utcnow() + ON_IMPORT_WINDOW,
            rule_id=rule.id, trigger="on_import", role=rule.role or "replica", created_by_id=rule.created_by_id,
            estimate={"items": 0, "bytes": 0, "by_source": [], "already_there": 0, "problems": [], "sample": [],
                      "destination": {"free_bytes": None, "quota_left": None, "ok": True}},
        )  # fmt: skip
        db.add(job)
        db.flush()
        audit.record(db, "storage.replication.create", target_type="storage_replication", target_id=job.id,
                     details={"name": job.name, "trigger": "on_import", "rule_id": str(rule.id)})  # fmt: skip
    queued = db.scalar(select(func.count()).select_from(StorageJobItem).where(
        StorageJobItem.replication_job_id == job.id, StorageJobItem.asset_id == audio.id,
        StorageJobItem.state == "pending"))  # fmt: skip
    if queued:
        return job
    if isinstance(audio, VideoFile):
        source = audio.storage_location_id
    else:
        source = db.scalar(
            select(LibraryRoot.storage_location_id).where(LibraryRoot.id == audio.library_root_id)
        )
    db.add(StorageJobItem(replication_job_id=job.id, asset_type=asset_type, asset_id=audio.id, source_location_id=source,
                          source_key=audio.relative_path, dest_location_id=destination.id,
                          size_bytes=audio.size_bytes, state="pending", attempts=0))  # fmt: skip
    job.items_total += 1
    job.bytes_total += int(audio.size_bytes or 0)
    selection = dict(job.selection or {})
    ids = list(selection.get("ids") or [])
    track_id = getattr(audio, "track_id", None)
    if track_id is not None and str(track_id) not in ids and len(ids) < selections.MAX_IDS:
        ids.append(str(track_id))
    selection["ids"] = ids
    job.selection = selection
    estimate = dict(job.estimate or {})
    estimate["items"], estimate["bytes"] = job.items_total, job.bytes_total
    job.estimate = estimate
    db.flush()
    return job


# --- copies -------------------------------------------------------------------------------------------------------


def get_copy(db: Session, copy_id: uuid.UUID) -> MediaAssetLocation:
    row = db.get(MediaAssetLocation, copy_id)
    if row is None or row.state == "deleted":
        raise NotFound("Copy not found.")
    return row


def set_preferred(db: Session, row: MediaAssetLocation, preferred: bool, *, actor: User | None,
                  ip: str | None = None) -> MediaAssetLocation:  # fmt: skip
    """Make a copy the one streamed first (at most one per file), or stop preferring it."""
    if preferred and row.state != "present":
        raise Conflict("Only a copy that's present can be preferred for streaming.")
    if preferred:
        for other in db.scalars(select(MediaAssetLocation).where(
                MediaAssetLocation.asset_type == row.asset_type, MediaAssetLocation.asset_id == row.asset_id,
                MediaAssetLocation.id != row.id, MediaAssetLocation.preferred_for_streaming.is_(True))):  # fmt: skip
            other.preferred_for_streaming = False
    row.preferred_for_streaming = preferred
    db.flush()
    audit.record(db, "storage.copy.update", actor=actor, target_type="storage_copy", target_id=row.id, ip_address=ip,
                 details={"asset_id": str(row.asset_id), "location_id": str(row.location_id),
                          "preferred_for_streaming": preferred})  # fmt: skip
    return row


def delete_copy(db: Session, row: MediaAssetLocation, *, actor: User | None, ip: str | None = None) -> None:
    """Delete an extra copy and its object (audited). Never a primary: primaries aren't copy rows, and the object
    helper refuses a library's primary file anyway."""
    location = db.get(StorageLocation, row.location_id)
    if location is None:
        raise NotFound("Copy not found.")
    if common.protection_holds(row):
        until = f" until {row.retain_until.date().isoformat()}" if row.retain_until else ""
        raise Conflict(f"This copy is protected{until} (a Sonara Quality backup): delete it from the Backup Manager.",
                       details={"reason": "protected"})  # fmt: skip
    if location.mode != "read_write":
        raise ReadOnlyLocation(f"“{location.name}” is read-only, so Sonara can't delete the copy there.",
                               location_id=location.id)  # fmt: skip
    try:
        objects.delete(db, location, row.object_key, actor=actor, reason="Copy deleted", ip_address=ip,
                       version=None, size=row.size_bytes if row.state == "present" else None)  # fmt: skip
    except ObjectNotFound:
        pass
    except StorageError:
        raise
    audit.record(db, "storage.copy.delete", actor=actor, target_type="storage_copy", target_id=row.id, ip_address=ip,
                 details={"asset_id": str(row.asset_id), "location": location.name, "key": row.object_key,
                          "role": row.role})  # fmt: skip
    # Phase 36: an unprotected backup copy deleted here: its backup can't restore any more
    if row.role == "backup":
        from sonara.models import AudioBackup

        for backup in db.scalars(select(AudioBackup).where(AudioBackup.copy_id == row.id,
                                                           AudioBackup.state != "deleted")):  # fmt: skip
            backup.state, backup.deleted_at = "deleted", utcnow()
    db.delete(row)
    db.flush()


__all__ = [
    "add_on_import",
    "create",
    "delete_copy",
    "estimate",
    "get_copy",
    "process_item",
    "run",
    "set_preferred",
]
