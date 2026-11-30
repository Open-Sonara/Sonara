"""Archive restores (contract §9, spec §50.9): copies in archive storage classes (S3 Glacier, Deep Archive…) must be
restored before they can be read.

* :func:`restore_copy` asks the provider to restore a stored copy (``media_asset_locations``): the row becomes
  ``restoring`` (or ``present`` when the provider says it's readable already) with ``restore_requested_at``;
* :func:`restore_track` restores what a track needs: its primary file when that's archived, otherwise its first
  archived copy. A primary's pending restore is remembered in Redis (``audio_files.status`` has no restore state);
* :func:`poll` (``storage.jobs``, every minute) asks the provider how restores are going: a finished restore makes
  the copy ``present`` until ``restore_expires_at``, after which it's ``archived`` again. Administrators are told
  when a restore finishes.

Status and an availability estimate are shown only when the provider reports them (``ObjectInfo.restore``).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, MediaAssetLocation, StorageLocation, Track, User
from sonara.services import audit
from sonara.services.storage import media, registry
from sonara.services.storage.base import Capability, NotSupported, ObjectNotFound, RestoreState, StorageError
from sonara.services.storage.jobs import common

logger = logging.getLogger("sonara.storage.restore")

PENDING_PRIMARIES = "storage:restore:primaries"
MAX_DAYS = 365


def _days(days: int) -> int:
    if not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise ValidationFailed({"days": [f"must be between 1 and {MAX_DAYS}"]})
    return days


def _request(db: Session, location: StorageLocation, key: str, days: int) -> RestoreState:
    adapter = registry.adapter_for(db, location)
    if not adapter.supports(Capability.ARCHIVE_RESTORE):
        raise NotSupported(
            f"“{location.name}” has no archive storage to restore from.", location_id=location.id
        )
    return adapter.restore(key, days=days)


def restore_copy(db: Session, row: MediaAssetLocation, *, days: int, actor: User | None,
                 ip: str | None = None) -> MediaAssetLocation:  # fmt: skip
    """Ask the provider to restore an archived copy for ``days`` days."""
    days = _days(days)
    location = db.get(StorageLocation, row.location_id)
    if location is None:
        raise NotFound("Copy not found.")
    state = _request(db, location, row.object_key, days)
    row.restore_requested_at = utcnow()
    row.restore_expires_at = state.expires_at
    row.state = "restoring" if state.in_progress else "present"
    db.flush()
    audit.record(db, "storage.copy.restore", actor=actor, target_type="storage_copy", target_id=row.id, ip_address=ip,
                 details={"location": location.name, "key": row.object_key, "days": days})  # fmt: skip
    return row


def restore_track(
    db: Session, track: Track, *, days: int, actor: User | None, ip: str | None = None
) -> AudioFile:
    """Restore what a track needs to play: its archived primary file, otherwise its first archived copy."""
    days = _days(days)
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None:
        raise Conflict("This track has no file.")
    found = media.copies(db, audio, purpose="verify")
    primary = next((c for c in found if c.role == "primary"), None)
    if primary is not None and primary.remote and primary.archived:
        state = _request(db, primary.location, primary.key, days)
        if state.in_progress:
            try:
                get_redis().sadd(PENDING_PRIMARIES, f"{audio.id}|{primary.location.id}")
            except Exception:
                logger.debug("restore not remembered for polling", exc_info=True)
        audit.record(db, "storage.copy.restore", actor=actor, target_type="audio_file", target_id=audio.id,
                     ip_address=ip, details={"location": primary.location.name, "key": primary.key, "days": days,
                                             "primary": True})  # fmt: skip
        return audio
    archived = next((c for c in found if c.copy_id is not None and c.archived), None)
    if archived is None or archived.copy_id is None:
        raise Conflict("Nothing to restore: no copy of this track is in archive storage.")
    row = db.get(MediaAssetLocation, archived.copy_id)
    assert row is not None
    restore_copy(db, row, days=days, actor=actor, ip=ip)
    return audio


def poll(db: Session) -> int:
    """How restores are going (``storage.jobs``). Returns how many finished or expired."""
    changed = 0
    now = utcnow()
    for row in db.scalars(
        select(MediaAssetLocation).where(MediaAssetLocation.state == "restoring").limit(500)
    ):
        location = db.get(StorageLocation, row.location_id)
        if location is None:
            continue
        try:
            info = registry.adapter_for(db, location).head(row.object_key)
        except ObjectNotFound:
            row.state = "missing"
            changed += 1
            continue
        except StorageError:
            continue
        if info.archived and (info.restore is None or info.restore.in_progress):
            continue
        row.state = "present"
        row.restore_expires_at = info.restore.expires_at if info.restore else None
        changed += 1
        _tell(db, location, row.object_key, row.restore_expires_at, {"copy_id": str(row.id)})
    for row in db.scalars(select(MediaAssetLocation).where(MediaAssetLocation.state == "present",
                                                           MediaAssetLocation.restore_expires_at < now).limit(500)):  # fmt: skip
        row.state, row.restore_expires_at = "archived", None  # the restored copy expired: back in the archive
        changed += 1
    changed += _poll_primaries(db)
    db.flush()
    return changed


def _poll_primaries(db: Session) -> int:
    try:
        pending = [str(v) for v in get_redis().smembers(PENDING_PRIMARIES)]
    except Exception:
        return 0
    done = 0
    for value in pending[:500]:
        audio_raw, _, location_raw = value.partition("|")
        try:
            audio = db.get(AudioFile, uuid.UUID(audio_raw))
            location = db.get(StorageLocation, uuid.UUID(location_raw))
        except ValueError:
            audio = location = None
        if audio is None or location is None or audio.library_root.storage_location_id != location.id:
            _forget(value)
            continue
        try:
            info = registry.adapter_for(db, location).head(audio.relative_path)
        except ObjectNotFound:
            _forget(value)
            continue
        except StorageError:
            continue
        if info.archived and (info.restore is None or info.restore.in_progress):
            continue
        _forget(value)
        done += 1
        _tell(db, location, audio.relative_path, info.restore.expires_at if info.restore else None,
              {"audio_file_id": str(audio.id)})  # fmt: skip
    return done


def _forget(value: str) -> None:
    try:
        get_redis().srem(PENDING_PRIMARIES, value)
    except Exception:
        logger.debug("restore poll entry not removed", exc_info=True)


def _tell(db: Session, location: StorageLocation, key: str, until: Any, data: dict[str, Any]) -> None:
    when = f" until {until:%Y-%m-%d %H:%M} UTC" if until else ""
    common.notify_admins(db, "A file was restored from archive storage",
                         f"{key} on “{location.name}” can be played{when}.", data=data,
                         group_key=f"storage-restore:{location.id}")  # fmt: skip


def pending_primary(audio: AudioFile) -> bool:
    """Whether a restore of this file's primary copy was asked for and isn't finished."""
    try:
        return any(str(v).startswith(f"{audio.id}|") for v in get_redis().smembers(PENDING_PRIMARIES))
    except Exception:
        return False


__all__ = ["pending_primary", "poll", "restore_copy", "restore_track"]
