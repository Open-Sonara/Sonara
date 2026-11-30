"""Replication: extra copies of files on other locations (contract §9, spec §50.11).

A copy is copied and verified like a migration's, then recorded as a ``media_asset_locations`` row with the job's
role (``secondary``, ``backup`` or ``replica``). Nothing switches: the file's primary copy, its track and its id stay
as they are, so a replica never shows up as another song. Readers fail over to copies when the primary can't be
read (``media.copies``); ``preferred_for_streaming`` puts one copy first.

Triggers: a person (``POST /storage/replications``), ``replicate`` rules with ``schedule=on_import`` (files that just
entered the library are added to one open on-import job per rule: :func:`add_on_import`), scheduled rules
(``jobs.tiering``) and Flow.

Replication is not a backup strategy on its own: keep database backups and versioned or protected copies too.
"""

from __future__ import annotations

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
) -> StorageReplicationJob:
    """A replication job, estimated in the background like a migration (``audio_ids``: estimated right away). Jobs
    not made by a person start by themselves once estimated."""
    destination = migration._destination(db, destination.id)
    if role not in ("secondary", "backup", "replica"):
        raise ValidationFailed({"role": ["must be secondary, backup or replica"]})
    if verify not in ("checksum", "size"):
        raise ValidationFailed({"verify": ["must be checksum or size"]})
    normalized = selection if audio_ids is not None else selections.normalize(selection)
    job = StorageReplicationJob(name=(name or f"Copy to {destination.name}")[:200], state="estimating",
                                selection=normalized, destination_location_id=destination.id, verify=verify,
                                schedule_at=schedule_at, rule_id=rule.id if rule else None, trigger=trigger, role=role,
                                created_by_id=actor.id if actor else None, origin=origin)  # fmt: skip
    db.add(job)
    db.flush()
    common._audit(db, job, "create", actor, ip, destination=destination.name, role=role, trigger=trigger)
    if audio_ids is not None:
        migration.plan(db, job, audio_ids)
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
        migration.plan(db, job, migration.candidates_for(db, job, destination))
        return str(job.state)


def run(job_id: uuid.UUID, worker_id: str | None = None) -> str:
    """``storage.replication_run``."""
    return common.run(REPLICATION, job_id, process_item, worker_id=worker_id)


def process_item(db: Session, job: StorageReplicationJob, item: StorageJobItem) -> int:
    """Copy one file from its best readable copy, verify it and record it. Returns its size."""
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
    existing = common.copy_row(db, "audio", audio.id, destination.id)
    if existing is not None and existing.state in ("present", "archived", "restoring"):
        raise ItemSkipped(f"It has a copy on “{destination.name}” already.")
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
    return size


# --- on-import replication ----------------------------------------------------------------------------------------


def add_on_import(db: Session, rule: StorageRoutingRule, audio: AudioFile) -> StorageReplicationJob | None:
    """Add a file that just entered the library to its rule's open on-import job (made when there's none). The job
    starts a minute after its first file; files arriving while it runs are copied by it too."""
    destination = db.get(StorageLocation, rule.location_id)
    if destination is None:
        return None
    existing = common.copy_row(db, "audio", audio.id, destination.id)
    if existing is not None and existing.state in ("present", "archived", "restoring"):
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
            selection={"kind": "tracks", "ids": [], "filters": None, "all_files": False},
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
    source = db.scalar(select(LibraryRoot.storage_location_id).where(LibraryRoot.id == audio.library_root_id))
    db.add(StorageJobItem(replication_job_id=job.id, asset_type="audio", asset_id=audio.id, source_location_id=source,
                          source_key=audio.relative_path, dest_location_id=destination.id,
                          size_bytes=audio.size_bytes, state="pending", attempts=0))  # fmt: skip
    job.items_total += 1
    job.bytes_total += int(audio.size_bytes or 0)
    selection = dict(job.selection or {})
    ids = list(selection.get("ids") or [])
    if audio.track_id is not None and str(audio.track_id) not in ids and len(ids) < selections.MAX_IDS:
        ids.append(str(audio.track_id))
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
