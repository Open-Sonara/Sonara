"""QL: protected audio backups (§52.21) and their retention and cleanup (§52.22).

A backup is an ``audio_backups`` row plus a ``media_asset_locations`` copy with role ``backup`` (``asset_type``
"audio", ``protected``, ``retain_until``) made with the existing ``objects.copy`` and verified with checksums
(``storage_integrity_checks``; ``source_sha256``/``backup_sha256``). The destination is Storage's routing for content
type ``audio_backups`` (``storage.manage`` configures it); none configured → "replace with backup" defers (job
``waiting``, ``waiting_for`` "backup_location") and offers keep both. A local general location may be the target
(``same_device`` true, with the spec's warning). Backup-only locations have ``playback_allowed`` false. "Protected" is
enforced by Sonara (no provider object lock): Storage's copy deletion, migration and replication refuse or skip a
protected copy until its ``retain_until``. Backups never appear in the library or search and never stream unless
explicitly authorized. ``uq_media_asset_locations_asset`` allows one copy per (asset, location): when the backup
location already holds a replica of the asset (QM19), that replica becomes the backup once its checksum matches (and
goes back to being a replica if the backup is deleted while the asset is still in the library). ``duplicate_backups``
and Collections' cleanup stay separate (QM18).

Retention (``quality.backup_retention``): ``7d``/``30d``/``90d``/``1y``/``custom`` set ``retain_until``;
``indefinite`` keeps it null; ``keep_latest``/``keep_versions`` keep the newest 1/N backups of a recording (older ones
expire when a newer one exists); ``preserve_originals`` keeps a recording's first backup forever and later ones
``backup_retention_days``. The strategies ``replace_after_retention`` (``standard`` protection, a fixed period) and
``manual_cleanup`` (``standard``, no end) set their own.

Job kinds registered here: ``backup`` (one asset), ``backup_verify`` (one backup or a scheduled batch) and
``backup_cleanup`` (a preview that waits ``ready`` with the list, confirmed by :func:`cleanup_confirm`, which starts a
second ``backup_cleanup`` job that deletes them after checking each one again).
"""

from __future__ import annotations

import contextlib
import logging
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.paths import safe_join, sanitize_component
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioBackup,
    AudioFile,
    LibraryRoot,
    MediaAssetLocation,
    QualityJob,
    RecordingQualityStatus,
    StorageIntegrityCheck,
    StorageLocation,
    StorageRoutingRule,
    Track,
    User,
)
from sonara.models.quality import BACKUP_LIVE, BACKUP_REASONS, BACKUP_STATES
from sonara.services.quality import events, history, jobs
from sonara.services.quality.base import NotSupported, QualityConflict, settings, track_key

logger = logging.getLogger("sonara.quality.backups")

CONTENT_TYPE = "audio_backups"
KEY_PREFIX = "audio-backups"
RETENTION_DAYS = {"7d": 7, "30d": 30, "90d": 90, "1y": 365}
# States whose bytes still exist (they count against the backup quota).
HOLDING_STATES = ("creating", "verified", "failed", "restoring", "restored", "expired")
RESTORABLE_STATES = ("verified", "expired")
CLEANABLE_STATES = ("verified", "failed", "restored", "expired")
MAX_BATCH = 200


# --- small helpers ------------------------------------------------------------------------------------------------


def _hex(value: bytes | None) -> str | None:
    return value.hex() if value is not None else None


def protection_holds(backup: AudioBackup, now: datetime | None = None) -> bool:
    """Whether a backup is protected right now: ``protected`` and within its retention (null: indefinitely)."""
    if backup.protection != "protected":
        return False
    return backup.retain_until is None or backup.retain_until > (now or utcnow())


def reachable(db: Session, backup: AudioBackup) -> bool:
    """Whether the backup's copy can be read now: its location exists, is enabled and healthy, and the copy is
    present (not archived, missing or deleted)."""
    from sonara.services.storage import routing

    if backup.vault_object_id is not None:
        from sonara.services.vault import restore_backed

        return restore_backed.vault_reachable(db, backup)
    if backup.location_id is None or backup.copy_id is None or not backup.object_key:
        return False
    location = db.get(StorageLocation, backup.location_id)
    row = db.get(MediaAssetLocation, backup.copy_id)
    return bool(
        location is not None and routing.healthy(location) and row is not None and row.state == "present"
    )


def restorable(db: Session, audio_file_id: uuid.UUID) -> AudioBackup | None:
    """The backup a retired asset comes back from: its newest verified (or expired, not yet deleted) backup."""
    return db.scalar(select(AudioBackup).where(AudioBackup.audio_file_id == audio_file_id,
                                               AudioBackup.state.in_(RESTORABLE_STATES),
                                               AudioBackup.verify_ok.isnot(False))
                     .order_by(AudioBackup.created_at.desc()).limit(1))  # fmt: skip


def publish_updated(db: Session, backup: AudioBackup) -> None:
    events.publish(db, "quality.backup_updated", {"backup_id": backup.id, "state": backup.state,
                                                  "track_id": backup.track_id})  # fmt: skip


def _notify_managers(db: Session, event: str | None, title: str, body: str, *, group_key: str,
                     severity: str | None = None, track_id: uuid.UUID | None = None, **data: Any) -> None:  # fmt: skip
    """A notification for the people who manage Quality about ``event`` (their severity threshold and digest apply;
    ``event`` None: never held for a digest, ``severity`` says how much it matters)."""
    from sonara.services.quality import digest

    try:
        digest.notify_managers(db, event, title[:200], body, track_id=track_id,
                               data={k: str(v) if isinstance(v, uuid.UUID) else v for k, v in data.items()},
                               group_key=group_key, severity=severity)  # fmt: skip
    except Exception:  # a notification never stops backup work
        logger.debug("quality notification not sent", exc_info=True)


def _once_a_day(key: str) -> bool:
    """Whether something said at most once a day (per ``key``) may be said now (Redis down: yes)."""
    from sonara.core.redis import get_redis

    try:
        return bool(get_redis().set(f"quality:{key}:{utcnow().date().isoformat()}", "1", nx=True,
                                    ex=int(timedelta(days=1).total_seconds())))  # fmt: skip
    except Exception:
        logger.debug("quality notice not deduplicated", exc_info=True)
        return True


def sees_locations(user: User) -> bool:
    """Whether someone sees which storage location holds a copy or a backup (its id and name): people who manage
    Quality or Storage, as in the comparison, the overview's filters and a recording's storage."""
    return user.has_permission("quality.manage") or user.has_permission("storage.manage")


def _restricted(db: Session) -> bool:
    from sonara.services import restrictions

    current = restrictions.current(db)
    return current is not None and current.active


def backup_out(db: Session, backup: AudioBackup, *, locations: bool) -> dict[str, Any]:
    """A backup for the API (never paths or object keys; checksums as hex). ``locations`` (:func:`sees_locations`):
    the backup's location id and name, else both null."""
    track = db.get(Track, backup.track_id) if backup.track_id else None
    return {
        "id": backup.id, "audio_file_id": backup.audio_file_id, "track_id": backup.track_id,
        "track_title": track.title if track is not None else None,
        "replacement_audio_file_id": backup.replacement_audio_file_id,
        "location_id": backup.location_id if locations else None,
        "location_name": backup.location_name if locations else None, "state": backup.state,
        "protection": backup.protection,
        "protected": protection_holds(backup), "retain_until": backup.retain_until, "reason": backup.reason,
        "policy": {k: v for k, v in (backup.policy or {}).items() if k in ("strategy", "retention", "days",
                                                                          "keep_versions", "original",
                                                                          "reused_copy")},
        "size_bytes": backup.size_bytes, "source_sha256": _hex(backup.source_sha256),
        "backup_sha256": _hex(backup.backup_sha256), "verified_at": backup.verified_at, "verify_ok": backup.verify_ok,
        "same_device": backup.same_device, "original_tier": backup.original_tier,
        "original_quality": backup.original_quality or {}, "created_at": backup.created_at,
        "updated_at": backup.updated_at, "restored_at": backup.restored_at, "deleted_at": backup.deleted_at,
        "created_by_id": backup.created_by_id, "job_id": backup.job_id, "reachable": reachable(db, backup),
        "vault_backed": backup.vault_object_id is not None,
    }  # fmt: skip


# --- destination, capacity, retention ----------------------------------------------------------------------------


def _rules(db: Session) -> list[StorageRoutingRule]:
    from sonara.services.storage import routing

    return routing.rules(db, "place", (CONTENT_TYPE,))


def _is_library_location(db: Session, location: StorageLocation) -> bool:
    return (
        location.purpose == "library"
        or db.scalar(select(LibraryRoot.id).where(LibraryRoot.storage_location_id == location.id).limit(1))
        is not None
    )


def _route(db: Session, audio: AudioFile) -> tuple[StorageLocation | None, str | None]:
    """(the location, None) or (None, why not): ``no_backup_location`` (nothing usable is configured),
    ``no_capacity`` (a configured location is full) or ``location_unavailable`` (an outage)."""
    from sonara.services.storage import routing

    rules = _rules(db)
    if not rules:
        return None, "no_backup_location"
    ctx = routing.RouteContext(content_type=CONTENT_TYPE, size_bytes=audio.size_bytes, codec=audio.codec,
                               container=audio.container, bitrate_kbps=audio.bitrate_kbps, lossless=audio.lossless,
                               library_root_id=audio.library_root_id, track_id=audio.track_id)  # fmt: skip
    evaluator = routing.Evaluator(db)
    problems: list[str] = []
    for rule in rules:
        location = db.get(StorageLocation, rule.location_id)
        if location is None or _is_library_location(db, location):
            continue  # a library is never a backup destination (the scanner would see the files)
        if not evaluator.matches(rule.conditions, ctx, destination=location):
            continue
        reason = routing.unusable_reason(db, location, CONTENT_TYPE, size=audio.size_bytes)
        if reason is None:
            return location, None
        if "quota" in reason:
            problems.append("no_capacity")
        elif "unavailable" in reason:
            problems.append("location_unavailable")
    if "location_unavailable" in problems:
        return None, "location_unavailable"
    if "no_capacity" in problems:
        return None, "no_capacity"
    return None, "no_backup_location"


def destination(db: Session, audio: AudioFile) -> StorageLocation | None:
    """Where a backup of ``audio`` goes (routing content type ``audio_backups``), or None when not configured."""
    return _route(db, audio)[0]


def used_bytes(db: Session) -> int:
    """Bytes held by backups whose copies still exist (what ``backup_quota_gb`` counts). Vault-backed backups hold no
    copy of their own (the bytes are Sonara Vault's), so they don't count."""
    return int(db.scalar(select(func.coalesce(func.sum(AudioBackup.size_bytes), 0))
                         .where(AudioBackup.state.in_(HOLDING_STATES),
                                AudioBackup.vault_object_id.is_(None))) or 0)  # fmt: skip


def capacity_ok(db: Session, location: StorageLocation, size_bytes: int) -> bool:
    """Whether the location has room (free space and ``quality.backup_quota_gb``)."""
    from sonara.services.storage import routing

    free = routing.free_bytes(db, location)
    if free is not None and free < size_bytes:
        return False
    quota = settings(db).backup_quota_gb * 1024**3
    return not quota or used_bytes(db) + size_bytes <= quota


def _profile_retention(db: Session, track_id: uuid.UUID | None) -> dict[str, Any]:
    """The recording's quality profile's retention (QP: ``{policy, days, keep_versions, protection}``, each None for
    the server's backup defaults); empty without a shared profile."""
    if track_id is None:
        return {}
    from sonara.services.quality import profiles

    try:
        profile = profiles.effective(db, [track_id]).get(track_id)
    except NotSupported:
        return {}
    if profile is None or profile.profile_id is None or not profile.shared:
        return {}
    retention = (profile.settings or {}).get("retention") or {}
    return {key: value for key, value in retention.items() if value is not None}


def retention_for(db: Session, strategy: str, track_id: uuid.UUID | None) -> dict[str, Any]:
    """The protection, ``retain_until`` and policy snapshot of a new backup under ``strategy``: the recording's
    quality profile's retention where it sets one, the server's backup settings otherwise."""
    cfg = settings(db)
    own = _profile_retention(db, track_id)
    days_default = int(own.get("days") or cfg.backup_retention_days)
    now = utcnow()
    if strategy == "manual_cleanup":
        return {"protection": "standard", "retain_until": None,
                "policy": {"strategy": strategy, "retention": "manual"}}  # fmt: skip
    if strategy == "replace_after_retention":
        return {"protection": "standard", "retain_until": now + timedelta(days=days_default),
                "policy": {"strategy": strategy, "retention": "custom", "days": days_default}}  # fmt: skip
    name = own.get("policy") or cfg.backup_retention
    policy: dict[str, Any] = {"strategy": strategy, "retention": name}
    if own:
        policy["profile"] = True
    retain_until: datetime | None = None
    if name in RETENTION_DAYS or name == "custom":
        days = RETENTION_DAYS.get(name, days_default)
        policy["days"] = days
        retain_until = now + timedelta(days=days)
    elif name in ("keep_latest", "keep_versions"):
        policy["keep_versions"] = 1 if name == "keep_latest" else int(own.get("keep_versions")
                                                                        or cfg.backup_keep_versions)  # fmt: skip
    elif name == "preserve_originals":
        first = track_id is None or db.scalar(select(AudioBackup.id).where(
            AudioBackup.track_id == track_id, AudioBackup.state != "deleted").limit(1)) is None  # fmt: skip
        policy["original"] = bool(first)
        if not first:
            policy["days"] = days_default
            retain_until = now + timedelta(days=days_default)
    return {"protection": own.get("protection") or cfg.backup_protection, "retain_until": retain_until,
            "policy": policy}  # fmt: skip


def _same_device(db: Session, audio: AudioFile, location: StorageLocation) -> bool:
    from sonara.services.storage import media

    root = db.get(LibraryRoot, audio.library_root_id)
    if root is None or media.is_remote_root(root) or not location.base_path:
        return False
    try:
        return os.stat(root.path).st_dev == os.stat(location.base_path).st_dev
    except OSError:
        return False


def _key(audio: AudioFile) -> str:
    name = PurePosixPath(audio.relative_path).name or f"{audio.id.hex}.{audio.container or 'audio'}"
    return f"{KEY_PREFIX}/{audio.id.hex[:2]}/{audio.id.hex}/{sanitize_component(name, max_bytes=180)}"


def _source_sha(db: Session, audio: AudioFile) -> bytes:
    """The SHA-256 of the asset's library file (read once; the backup must match it)."""
    from sonara.services.storage import media, objects, registry

    root = db.get(LibraryRoot, audio.library_root_id)
    assert root is not None
    if media.is_remote_root(root):
        digest, _ = objects.readback_sha256(registry.adapter_for(db, media.root_location(db, root)),
                                            audio.relative_path)  # fmt: skip
        return digest
    from sonara.services.quality.assets import sha256_path

    return sha256_path(safe_join(Path(root.path), audio.relative_path))


def _quota_reached(db: Session, location: StorageLocation | None) -> None:
    """``quality.backup_quota_reached`` and a notification for the people who manage Quality, once a day per backup
    location (or the server's backup quota): upgrades waiting for room retry and the maintenance pass checks daily."""
    if not _once_a_day(f"backup_quota:{location.id if location is not None else 'server'}"):
        return
    quota = settings(db).backup_quota_gb * 1024**3
    used = used_bytes(db)
    if location is not None and location.quota_bytes:
        payload = {"location_id": location.id, "used_bytes": int(location.used_bytes or 0),
                   "quota_bytes": int(location.quota_bytes)}  # fmt: skip
    else:
        payload = {"location_id": location.id if location is not None else None, "used_bytes": used,
                   "quota_bytes": quota or None}  # fmt: skip
    events.emit(db, "quality.backup_quota_reached", payload)
    _notify_managers(db, "quality.backup_quota_reached", "Backup storage is full",
                     "Upgrades that need a backup wait until there's room. Free space, raise the backup quota or "
                     "choose another backup location.", group_key="quality-backup-quota")  # fmt: skip


def _not_made(db: Session, audio: AudioFile, reason: str, message: str) -> None:
    """``quality.backup_failed`` for a backup that couldn't be made at all (``no_backup_location``, ``no_capacity``:
    no backup row; once a day per file, since what needs it waits and tries again). Committed, so it stands even when
    the caller rolls back."""
    if not _once_a_day(f"backup_failed:{reason}:{audio.id}"):
        return
    events.emit(db, "quality.backup_failed", {"backup_id": None, "track_id": audio.track_id,
                                              "audio_file_id": audio.id, "reason": reason, "message": message})  # fmt: skip
    db.commit()


def transfer_paused(db: Session, location: StorageLocation) -> str | None:
    """Why a backup copy to ``location`` waits now (Phase 34: Quality's traffic is background work): a pause of
    background backups (Storage's background transfer manager, by a person or a workflow), or, for a location that
    isn't on this server, its cost restriction, a budget flag or a transfer allowance that pauses background work.
    None: copy now."""
    from sonara.services.storage import background, costs

    waiting = background.blocked_reason(db, "backups")
    if waiting is not None:
        return waiting.removeprefix(background.WAIT_PREFIX).rstrip(".")
    if location.provider.kind != "local":
        return costs.background_block_reason(db, location)
    return None


# --- creating and verifying ---------------------------------------------------------------------------------------


def create(db: Session, audio: AudioFile, *, reason: str = "upgrade", user: User | None = None,
           job: QualityJob | None = None, replacement_audio_file_id: uuid.UUID | None = None,
           strategy: str = "replace_with_backup") -> AudioBackup:  # fmt: skip
    """Copy and verify a backup (``creating`` → ``verified`` or ``failed``); ``quality.backup_created`` /
    ``quality.backup_failed``; history ``backup_created``/``backup_failed``. Raises ``QualityConflict`` with reason
    ``no_backup_location`` or ``no_capacity`` (callers wait or offer keep both), ``location_unavailable`` (an outage,
    or background transfers to the location may not run now, :func:`transfer_paused`: wait) or ``backup_failed`` (the
    copy didn't verify). The copy is a ``backups`` background transfer (its bandwidth limit applies). Commits: the row exists (``creating``) before any byte is
    written, so an interrupted backup is found and finished or failed. An asset's verified backup is returned as is
    (one live backup per asset)."""
    from sonara.services.quality import assets
    from sonara.services.storage import background, media, objects, registry
    from sonara.services.storage.base import (
        ChecksumMismatch,
        ProviderUnavailable,
        QuotaExceeded,
        StorageError,
    )
    from sonara.services.storage.jobs import common

    if reason not in BACKUP_REASONS:
        raise ValueError(f"unknown backup reason {reason!r}")
    live = db.scalar(select(AudioBackup).where(AudioBackup.audio_file_id == audio.id,
                                               AudioBackup.state.in_(BACKUP_LIVE)))  # fmt: skip
    if live is not None and live.state == "verified" and live.verify_ok:
        if replacement_audio_file_id is not None and live.replacement_audio_file_id is None:
            live.replacement_audio_file_id = replacement_audio_file_id
        return live
    if live is not None:  # interrupted (creating) or mid-restore: never reuse a half-made backup
        if live.state == "restoring":
            raise QualityConflict("This file's backup is being restored.", details={"reason": "track_busy"})
        mark_failed(db, live, "The backup was interrupted before it was verified.", reason="interrupted")
        _remove_copy(db, live, actor=None, reason="An interrupted backup was removed")
        db.commit()
    if audio.status not in ("present", "retired") or audio.relative_path.startswith(".sonara-retired/"):
        raise QualityConflict(
            "Only a file that's in the library can be backed up.", details={"reason": "not_present"}
        )
    from sonara.services.vault import restore_backed

    backed = restore_backed.quality_backup(db, audio, reason=reason, user=user, job=job,
                                           replacement_audio_file_id=replacement_audio_file_id, strategy=strategy)  # fmt: skip
    if backed is not None:  # Sonara Vault already holds these bytes where they survive: no second copy
        return backed
    location, problem = _route(db, audio)
    if location is None:
        message = {"no_backup_location": "No backup location is configured: choose one for backups of replaced "
                                         "audio under Storage → Routing (content type “audio backups”), or keep "
                                         "both files.",
                   "no_capacity": "The backup location is full.",
                   "location_unavailable": "The backup location can't be reached right now."}[str(problem)]  # fmt: skip
        if problem == "no_capacity":
            _quota_reached(db, None)
        if problem in ("no_backup_location", "no_capacity"):  # an outage isn't a failure: it's tried again
            _not_made(db, audio, str(problem), message)
        raise QualityConflict(message, details={"reason": problem})
    size = int(audio.size_bytes or 0)
    if not capacity_ok(db, location, size):
        _quota_reached(db, location)
        _not_made(db, audio, "no_capacity", "There isn't enough room for the backup.")
        raise QualityConflict(
            "There isn't enough room for the backup.",
            details={"reason": "no_capacity", "location_id": str(location.id)},
        )
    paused = transfer_paused(db, location)
    if paused is not None:  # deferred, never failed: nothing is copied or replaced until transfers may run
        raise QualityConflict(f"The backup waits: {paused[:1].lower()}{paused[1:]}.",
                              details={"reason": "location_unavailable", "paused": paused})  # fmt: skip
    root = db.get(LibraryRoot, audio.library_root_id)
    assert root is not None
    try:
        source_sha = _source_sha(db, audio)
    except (OSError, StorageError) as exc:
        raise QualityConflict("The file's library can't be read right now.",
                              details={"reason": "location_unavailable"}) from exc  # fmt: skip
    keep = retention_for(db, strategy, audio.track_id)
    status_row = db.get(RecordingQualityStatus, audio.track_id) if audio.track_id else None
    backup = AudioBackup(
        audio_file_id=audio.id, track_id=audio.track_id, replacement_audio_file_id=replacement_audio_file_id,
        location_id=location.id, location_name=location.name[:100], original_root_id=root.id,
        original_relative_path=audio.relative_path, original_tier=status_row.tier_key if status_row else None,
        original_quality=assets.summary(db, audio.id) or {}, size_bytes=size, source_sha256=source_sha,
        same_device=_same_device(db, audio, location), state="creating", protection=keep["protection"],
        retain_until=keep["retain_until"], policy=keep["policy"], reason=reason,
        created_by_id=user.id if user else None, job_id=job.id if job else None)  # fmt: skip
    db.add(backup)
    db.flush()
    existing = common.copy_row(db, "audio", audio.id, location.id)
    reused = existing is not None and existing.state == "present"
    if reused:
        assert existing is not None
        backup.object_key = existing.object_key
    else:
        if existing is not None:  # a deleted or failed copy row of this asset here: replace it
            db.delete(existing)
            db.flush()
        backup.object_key = common.free_key(registry.adapter_for(db, location), _key(audio))
    db.commit()
    publish_updated(db, backup)
    source = media.root_location(db, root)
    try:
        with background.transfer("backups"):  # the background transfer manager's bandwidth limit for backups
            if reused:
                assert existing is not None
                adapter = registry.adapter_for(db, location)
                digest, written = objects.readback_sha256(adapter, existing.object_key)
                if digest != source_sha:
                    raise ChecksumMismatch(
                        "The copy already on the backup location is different.", location_id=location.id
                    )
                method, info_etag, info_version = "sha256", existing.etag, existing.object_version
                row = existing
                backup.policy = {**(backup.policy or {}), "reused_copy": True, "previous_role": existing.role}
            else:
                result = objects.copy(db, source, audio.relative_path, location, str(backup.object_key),
                                      sha256=source_sha, if_none_match=True)  # fmt: skip
                digest, written = (result.sha256 or source_sha), int(result.info.size)
                method, info_etag, info_version = result.method, result.info.etag, result.info.version
                row = None
    except ChecksumMismatch as exc:
        db.rollback()
        backup = db.get(AudioBackup, backup.id)  # type: ignore[assignment]
        assert backup is not None
        _record_check(db, backup, audio.id, "mismatch", "sha256", detail=exc.message)
        mark_failed(db, backup, "The backup copy didn't match the file.", reason="checksum_mismatch")
        db.commit()
        raise QualityConflict(
            "The backup copy didn't match the file, so nothing was replaced.",
            details={"reason": "backup_failed", "backup_id": str(backup.id)},
        ) from exc
    except QuotaExceeded as exc:
        db.rollback()
        backup = db.get(AudioBackup, backup.id)  # type: ignore[assignment]
        assert backup is not None
        mark_failed(db, backup, "The backup location is full.", reason="no_capacity", notify=False)
        _quota_reached(db, location)
        db.commit()
        raise QualityConflict(
            "There isn't enough room for the backup.", details={"reason": "no_capacity"}
        ) from exc
    except (ProviderUnavailable, StorageError, OSError) as exc:
        db.rollback()
        backup = db.get(AudioBackup, backup.id)  # type: ignore[assignment]
        assert backup is not None
        mark_failed(db, backup, "The backup location couldn't be written: try again later.",
                    reason="location_unavailable", notify=False)  # fmt: skip
        with contextlib.suppress(Exception):
            _remove_copy(db, backup, actor=None, reason="An interrupted backup was removed")
        db.commit()
        raise QualityConflict("The backup location can't be reached right now.",
                              details={"reason": "location_unavailable"}) from exc  # fmt: skip
    now = utcnow()
    if row is None:
        row = common.upsert_copy(db, "audio", audio.id, location.id, object_key=backup.object_key, role="backup",
                                 state="present", size_bytes=written, checksum_sha256=digest, etag=info_etag,
                                 object_version=info_version, verified_at=now, verify_ok=True, last_seen_at=now,
                                 preferred_for_streaming=False)  # fmt: skip
    row.role, row.protected, row.retain_until = (
        "backup",
        backup.protection == "protected",
        backup.retain_until,
    )
    row.checksum_sha256, row.verified_at, row.verify_ok = digest, now, True
    backup.copy_id, backup.backup_sha256 = row.id, digest
    _record_check(db, backup, audio.id, "ok", method if method in ("sha256", "provider_checksum", "content_md5")
                  else "sha256", expected=source_sha, actual=digest)  # fmt: skip
    backup.state, backup.verified_at, backup.verify_ok = "verified", now, True
    db.flush()
    history.record(db, "backup_created", track=audio.track_id, audio_file_id=audio.id, actor=user,
                   before=backup.original_quality or None,
                   details={"backup_id": backup.id, "location_id": location.id, "reason": reason,
                            "same_device": backup.same_device, "quality_job_id": job.id if job else None})  # fmt: skip
    events.emit(db, "quality.backup_created", {"backup_id": backup.id, "track_id": backup.track_id,
                                               "audio_file_id": audio.id, "location_id": location.id,
                                               "size_bytes": written})  # fmt: skip
    publish_updated(db, backup)
    db.commit()
    return backup


def _record_check(db: Session, backup: AudioBackup, asset_id: uuid.UUID | None, result: str, method: str, *,
                  expected: bytes | None = None, actual: bytes | None = None,
                  detail: str | None = None) -> StorageIntegrityCheck | None:  # fmt: skip
    asset = asset_id or backup.audio_file_id
    if asset is None and backup.copy_id is not None:
        row = db.get(MediaAssetLocation, backup.copy_id)
        asset = row.asset_id if row is not None else None
    if asset is None or not backup.object_key:
        return None
    check = StorageIntegrityCheck(asset_type="audio", asset_id=asset, location_id=backup.location_id,
                                  object_key=backup.object_key, method=method, expected=_hex(expected),
                                  actual=_hex(actual), result=result, detail=(detail or "")[:2000] or None)  # fmt: skip
    db.add(check)
    db.flush()
    return check


# ``quality.backup_failed`` reasons (the event's ``reason``; ``message`` says it in words)
FAILURE_REASONS = ("checksum_mismatch", "size_mismatch", "missing", "interrupted", "location_unavailable",
                   "no_capacity", "no_backup_location")  # fmt: skip


def mark_failed(db: Session, backup: AudioBackup, detail: str, *, reason: str, notify: bool = True) -> None:
    """A backup whose copy is damaged, missing or never finished: ``failed`` (it can't restore anything);
    ``quality.backup_failed`` (``reason``, one of :data:`FAILURE_REASONS`, and ``detail`` as ``message``); history
    ``backup_failed``; the copy row's ``verify_ok`` false."""
    if reason not in FAILURE_REASONS:
        raise ValueError(f"unknown backup failure {reason!r}")
    backup.state, backup.verify_ok, backup.verified_at = "failed", False, utcnow()
    if backup.copy_id is not None:
        row = db.get(MediaAssetLocation, backup.copy_id)
        if row is not None and row.state != "deleted":
            row.verify_ok, row.verified_at = False, utcnow()
    db.flush()
    history.record(db, "backup_failed", track=backup.track_id, audio_file_id=backup.audio_file_id, outcome="failed",
                   details={"backup_id": backup.id, "reason": detail[:300], "code": reason})  # fmt: skip
    events.emit(db, "quality.backup_failed", {"backup_id": backup.id, "track_id": backup.track_id,
                                              "audio_file_id": backup.audio_file_id, "reason": reason,
                                              "message": detail[:300]})  # fmt: skip
    publish_updated(db, backup)
    if notify:
        _notify_managers(db, "quality.backup_failed", "A backup failed its check", detail,
                         group_key="quality-backup-failed", track_id=backup.track_id, backup_id=backup.id)  # fmt: skip


def verify(db: Session, backup: AudioBackup, *, job: QualityJob | None = None) -> AudioBackup:
    """Check a backup's checksum (``verify_ok``, ``verified_at``); a damaged backup is ``failed`` and reported.

    The provider's full-object SHA-256 is used when it has one; otherwise the copy is read back and hashed. Every
    check is a ``storage_integrity_checks`` row. An outage changes nothing (never "damaged")."""
    check(db, backup, job=job)
    return backup


def check(db: Session, backup: AudioBackup, *, job: QualityJob | None = None) -> str:
    """:func:`verify`, returning the result: ``ok``, ``mismatch``, ``missing``, ``error`` (an outage: nothing
    changed), ``skipped`` (archived, or a backup that isn't checkable)."""
    from sonara.services.storage import objects, registry
    from sonara.services.storage.base import ObjectNotFound, StorageError

    if backup.state in ("deleted", "creating"):
        return "skipped"
    if backup.vault_object_id is not None:
        from sonara.services.vault import restore_backed

        return restore_backed.check_quality_backup(db, backup, job=job)
    location = db.get(StorageLocation, backup.location_id) if backup.location_id else None
    row = db.get(MediaAssetLocation, backup.copy_id) if backup.copy_id else None
    if location is None or row is None or not backup.object_key:
        mark_failed(db, backup, "The backup's storage location or copy no longer exists.", reason="missing")
        return "missing"
    expected = backup.source_sha256
    try:
        adapter = registry.adapter_for(db, location)
        info = adapter.head(backup.object_key)
        if info.archived:
            _record_check(
                db, backup, None, "skipped", "size", detail="It's in archive storage: restore it to check it."
            )
            return "skipped"
        if backup.size_bytes is not None and info.size != backup.size_bytes:
            _record_check(
                db,
                backup,
                None,
                "mismatch",
                "size",
                detail=f"{info.size} bytes instead of {backup.size_bytes}.",
            )
            mark_failed(db, backup, "The backup's size is different from the original file's.",
                        reason="size_mismatch")  # fmt: skip
            return "mismatch"
        if info.checksum_sha256 is not None:
            digest, method = info.checksum_sha256, "provider_checksum"
        else:
            digest, _ = objects.readback_sha256(adapter, backup.object_key)
            method = "sha256"
    except ObjectNotFound:
        _record_check(db, backup, None, "missing", "size", detail="The backup object isn't there.")
        row.state = "missing"
        mark_failed(db, backup, "The backup is missing from its storage location.", reason="missing")
        return "missing"
    except StorageError as exc:
        _record_check(db, backup, None, "error", "size", detail=exc.message)
        logger.info("backup not verified: storage unavailable", extra={"backup_id": str(backup.id)})
        return "error"
    now = utcnow()
    if digest != expected:
        _record_check(db, backup, None, "mismatch", method, expected=expected, actual=digest,
                      detail="The backup's SHA-256 is different from the original file's.")  # fmt: skip
        mark_failed(db, backup, "The backup is damaged: its checksum doesn't match the original file.",
                    reason="checksum_mismatch")  # fmt: skip
        return "mismatch"
    _record_check(db, backup, None, "ok", method, expected=expected, actual=digest)
    backup.verify_ok, backup.verified_at, backup.backup_sha256 = True, now, digest
    row.verify_ok, row.verified_at, row.last_seen_at = True, now, now
    db.flush()
    history.record(db, "backup_verified", track=backup.track_id, audio_file_id=backup.audio_file_id,
                   details={"backup_id": backup.id, "method": method,
                            "quality_job_id": job.id if job else None})  # fmt: skip
    publish_updated(db, backup)
    return "ok"


# --- listing ------------------------------------------------------------------------------------------------------


def list_backups(db: Session, user: User, *, state: str | None = None, track_id: uuid.UUID | None = None,
                 before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50) -> list[AudioBackup]:  # fmt: skip
    """Backups, newest first (keyset on ``(created_at, id)``). Deleted backups only when asked for by state. A person
    with content restrictions sees backups of the recordings they can see only (the join reads ``tracks``)."""
    query = select(AudioBackup)
    if _restricted(db):
        query = query.join(Track, Track.id == AudioBackup.track_id)
    if state is not None:
        if state not in BACKUP_STATES:
            raise ValidationFailed({"state": [f"one of {', '.join(BACKUP_STATES)}"]})
        query = query.where(AudioBackup.state == state)
    else:
        query = query.where(AudioBackup.state != "deleted")
    if track_id is not None:
        query = query.where(AudioBackup.track_id == track_id)
    if before is not None:
        created, ident = before
        query = query.where((AudioBackup.created_at < created)
                            | ((AudioBackup.created_at == created) & (AudioBackup.id < ident)))  # fmt: skip
    return list(db.scalars(query.order_by(AudioBackup.created_at.desc(), AudioBackup.id.desc()).limit(limit)))


def summary_counts(db: Session) -> dict[str, Any]:
    """Counts per state and the bytes held, for the Backup Manager's header (over the recordings a person with
    content restrictions can see). Vault-backed backups count as backups but hold no bytes of their own."""
    own = case((AudioBackup.vault_object_id.is_(None), AudioBackup.size_bytes), else_=0)
    query = select(AudioBackup.state, func.count(), func.coalesce(func.sum(own), 0))
    if _restricted(db):
        query = query.join(Track, Track.id == AudioBackup.track_id)
    rows = db.execute(query.group_by(AudioBackup.state)).all()
    cfg = settings(db)
    return {"states": {str(state): int(count) for state, count, _ in rows},
            "used_bytes": sum(int(size or 0) for state, _, size in rows if state in HOLDING_STATES),
            "quota_bytes": cfg.backup_quota_gb * 1024**3 or None, "configured": bool(_rules(db)),
            "maintenance_enabled": cfg.backup_maintenance_enabled, "automatic_cleanup": cfg.automatic_cleanup,
            "cleanup_confirm_over": cfg.cleanup_confirm_over}  # fmt: skip


def get(db: Session, user: User, backup_id: uuid.UUID) -> AudioBackup:
    """A backup (``quality.use`` sees backups of recordings they can see); 404 otherwise."""
    backup = db.get(AudioBackup, backup_id)
    if backup is None or (_restricted(db) and (
            backup.track_id is None or db.scalar(select(Track.id).where(Track.id == backup.track_id)) is None)):  # fmt: skip
        raise NotFound("Backup not found.")
    return backup


def request_verify(db: Session, user: User, backup: AudioBackup) -> QualityJob:
    """Queue a ``backup_verify`` job for one backup (``POST /quality/backups/{id}/verify``, 202)."""
    if backup.state in ("deleted", "creating"):
        raise Conflict("This backup can't be checked.", details={"state": backup.state})
    job, _ = jobs.create(db, "backup_verify", user=user, track_id=backup.track_id, audio_file_id=backup.audio_file_id,
                         params={"backup_id": str(backup.id)}, job_key=f"quality:backup_verify:{backup.id}")  # fmt: skip
    return job


def request_backup(db: Session, user: User | None, audio: AudioFile, *,
                   origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Queue a ``backup`` job for an asset (Sonara Flow's "Back up audio file"): a worker copies and verifies it,
    never the caller's transaction. Refused at once when the asset isn't in the library or no backup location is set
    up (``not_present``, ``no_backup_location``); a full, unreachable or budget-limited location makes the job wait.
    Deduplicated by ``quality:backup:<audio file id>``; the backup keeps the recording's retention, as an upgrade's
    would."""
    if audio.status != "present":
        raise QualityConflict(
            "Only a file that's in the library can be backed up.", details={"reason": "not_present"}
        )
    location, problem = _route(db, audio)
    if location is None and problem == "no_backup_location":
        raise QualityConflict("No backup location is configured: choose one for backups of replaced audio under "
                              "Storage → Routing (content type “audio backups”).",
                              details={"reason": "no_backup_location"})  # fmt: skip
    job, _ = jobs.create(db, "backup", user=user, track_id=audio.track_id, audio_file_id=audio.id,
                         params={"reason": "manual", "strategy": "replace_with_backup"},
                         job_key=f"quality:backup:{audio.id}", origin=origin)  # fmt: skip
    return job


# --- deleting -----------------------------------------------------------------------------------------------------


def _copy_shared(db: Session, backup: AudioBackup) -> bool:
    """Whether another backup that isn't deleted uses the same copy (a backup made again after a restore)."""
    if backup.copy_id is None:
        return False
    return db.scalar(select(AudioBackup.id).where(AudioBackup.copy_id == backup.copy_id, AudioBackup.id != backup.id,
                                                  AudioBackup.state != "deleted").limit(1)) is not None  # fmt: skip


def _remove_copy(db: Session, backup: AudioBackup, *, actor: User | None, reason: str) -> int:
    """Delete the backup's object and retire its copy row (a reused replica of an asset still in the library goes
    back to being a replica). Returns the bytes freed. Raises storage errors (callers decide)."""
    from sonara.services.storage import objects
    from sonara.services.storage.base import ObjectNotFound

    row = db.get(MediaAssetLocation, backup.copy_id) if backup.copy_id else None
    location = db.get(StorageLocation, backup.location_id) if backup.location_id else None
    if row is None or row.state == "deleted" or _copy_shared(db, backup):
        return 0
    audio = db.get(AudioFile, backup.audio_file_id) if backup.audio_file_id else None
    policy = backup.policy or {}
    if policy.get("reused_copy") and audio is not None and audio.status == "present":
        row.role = str(policy.get("previous_role") or "secondary")
        row.protected, row.retain_until = False, None
        db.flush()
        return 0
    freed = 0
    if location is not None and backup.object_key:
        with contextlib.suppress(ObjectNotFound):
            objects.delete(db, location, backup.object_key, actor=actor, reason=reason,
                           size=row.size_bytes if row.state == "present" else None)  # fmt: skip
            freed = int(row.size_bytes or 0)
    row.state, row.protected, row.retain_until = "deleted", False, None
    db.flush()
    return freed


def delete(db: Session, user: User, backup: AudioBackup) -> None:
    """Delete one backup's copy and mark it ``deleted`` (``quality.manage``; a protected backup within retention needs
    the administrator's ``automatic_cleanup``-level confirmation per the route); history ``backup_deleted``,
    ``quality.backup_expired`` with ``reason`` "deleted".

    A backup protected within its retention can only be deleted by an administrator (``system.manage``); backups being
    made or restored, and backups of a recording with an active upgrade or rollback, can't be deleted."""
    if backup.state == "deleted":
        raise Conflict("This backup was already deleted.", details={"state": backup.state})
    if backup.state in ("creating", "restoring"):
        raise Conflict("This backup is in use right now.", details={"state": backup.state})
    if backup.track_id is not None and jobs.active(db, track_key(backup.track_id)) is not None:
        raise QualityConflict("An upgrade or rollback of this recording is in progress.",
                              details={"reason": "track_busy"})  # fmt: skip
    if protection_holds(backup) and not user.has_permission("system.manage"):
        until = backup.retain_until.date().isoformat() if backup.retain_until else "it's released"
        raise Forbidden(f"This backup is protected until {until}. Only an administrator can delete it before then.",
                        details={"missing": ["system.manage"]})  # fmt: skip
    freed = _remove_copy(db, backup, actor=user, reason="Backup deleted (Sonara Quality)")
    backup.state, backup.deleted_at = "deleted", utcnow()
    db.flush()
    history.record(db, "backup_deleted", track=backup.track_id, audio_file_id=backup.audio_file_id, actor=user,
                   details={"backup_id": backup.id, "bytes": freed, "protected": protection_holds(backup)})  # fmt: skip
    events.emit(db, "quality.backup_expired", {"count": 1, "backup_ids": [backup.id], "deleted": True,
                                               "reason": "deleted"})  # fmt: skip
    publish_updated(db, backup)


# --- cleanup ------------------------------------------------------------------------------------------------------

_FILTER_KEYS = ("expired_only", "track_id", "location_id", "reason", "older_than_days", "include_failed")


def _filters(raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = dict(raw or {})
    unknown = sorted(set(raw) - set(_FILTER_KEYS))
    if unknown:
        raise ValidationFailed({f"filters.{k}": ["unknown filter"] for k in unknown})
    out: dict[str, Any] = {"expired_only": bool(raw.get("expired_only", True)),
                           "include_failed": bool(raw.get("include_failed", True))}  # fmt: skip
    for key in ("track_id", "location_id"):
        if raw.get(key) is not None:
            try:
                out[key] = str(uuid.UUID(str(raw[key])))
            except ValueError:
                raise ValidationFailed({f"filters.{key}": ["not an id"]}) from None
    if raw.get("reason") is not None:
        if raw["reason"] not in BACKUP_REASONS:
            raise ValidationFailed({"filters.reason": [f"one of {', '.join(BACKUP_REASONS)}"]})
        out["reason"] = raw["reason"]
    if raw.get("older_than_days") is not None:
        try:
            days = int(raw["older_than_days"])
        except (TypeError, ValueError):
            raise ValidationFailed({"filters.older_than_days": ["a number of days"]}) from None
        if days < 0 or days > 36500:
            raise ValidationFailed({"filters.older_than_days": ["between 0 and 36500"]})
        out["older_than_days"] = days
    return out


def _version_kept(db: Session, backup: AudioBackup) -> bool:
    """Whether ``keep_versions`` keeps this backup (it's among the newest N of its recording)."""
    keep = (backup.policy or {}).get("keep_versions")
    if not keep or backup.track_id is None:
        return False
    newer = db.scalar(select(func.count()).select_from(AudioBackup).where(
        AudioBackup.track_id == backup.track_id, AudioBackup.state.in_(HOLDING_STATES),
        AudioBackup.created_at > backup.created_at)) or 0  # fmt: skip
    return int(newer) < int(keep)


def keep_reasons(db: Session, backup: AudioBackup, now: datetime | None = None) -> list[str]:
    """Why a backup can't be deleted now (empty: it can): §52.22's checks before deleting a backup."""
    now = now or utcnow()
    reasons: list[str] = []
    if backup.state not in CLEANABLE_STATES:
        reasons.append("in_use")
    if protection_holds(backup, now):
        reasons.append("protected")
    if backup.state != "failed":
        audio = db.get(AudioFile, backup.audio_file_id) if backup.audio_file_id else None
        if backup.replacement_audio_file_id is not None:
            replacement = db.get(AudioFile, backup.replacement_audio_file_id)
            if replacement is None or replacement.status != "present":
                reasons.append("replacement_unavailable")
            elif replacement.integrity_status == "failed":
                reasons.append("replacement_failed_integrity")
        if audio is not None and audio.status == "retired" and audio.track_id is not None:
            present = db.scalar(select(AudioFile.id).where(AudioFile.track_id == audio.track_id,
                                                           AudioFile.status == "present").limit(1))  # fmt: skip
            if present is None:
                reasons.append("only_copy")
        if (backup.policy or {}).get("original") and backup.retain_until is None:
            reasons.append("original_preserved")
        if _version_kept(db, backup):
            reasons.append("keep_versions")
    if backup.track_id is not None and jobs.active(db, track_key(backup.track_id)) is not None:
        reasons.append("track_busy")
    return reasons


def _plan(db: Session, filters: dict[str, Any]) -> dict[str, Any]:
    now = utcnow()
    states = list(CLEANABLE_STATES if filters.get("include_failed", True) else
                  tuple(s for s in CLEANABLE_STATES if s != "failed"))  # fmt: skip
    query = select(AudioBackup).where(AudioBackup.state.in_(states))
    if filters.get("expired_only", True):
        query = query.where((AudioBackup.state.in_(("expired", "failed")))
                            | (AudioBackup.retain_until.isnot(None) & (AudioBackup.retain_until <= now)))  # fmt: skip
    if filters.get("track_id"):
        query = query.where(AudioBackup.track_id == uuid.UUID(filters["track_id"]))
    if filters.get("location_id"):
        query = query.where(AudioBackup.location_id == uuid.UUID(filters["location_id"]))
    if filters.get("reason"):
        query = query.where(AudioBackup.reason == filters["reason"])
    if filters.get("older_than_days") is not None:
        query = query.where(AudioBackup.created_at <= now - timedelta(days=filters["older_than_days"]))
    ids: list[str] = []
    kept: list[dict[str, Any]] = []
    size = 0
    for backup in db.scalars(query.order_by(AudioBackup.created_at).limit(5000)):
        reasons = keep_reasons(db, backup, now)
        if reasons:
            if len(kept) < MAX_BATCH:
                kept.append({"backup_id": str(backup.id), "reasons": reasons})
            continue
        ids.append(str(backup.id))
        size += int(backup.size_bytes or 0)
    over = settings(db).cleanup_confirm_over
    return {"backup_ids": ids, "count": len(ids), "bytes": size, "kept": kept, "kept_count": len(kept),
            "filters": filters, "large": len(ids) > over, "confirm_over": over}  # fmt: skip


def cleanup_preview(db: Session, user: User, *, filters: dict[str, Any] | None = None) -> QualityJob:
    """A ``backup_cleanup`` job computing what would go (state ``ready``, ``result``: ``{"backup_ids", "count",
    "bytes"}``, expiring after ``jobs.PREVIEW_TTL``). A preview of the same person still waiting is replaced."""
    clean = _filters(filters)
    key = f"quality:backup_cleanup:{user.id}"
    existing = jobs.active(db, key)
    if existing is not None:
        if existing.state in ("ready", "queued", "waiting") and not (existing.params or {}).get("confirmed"):
            existing.state, existing.finished_at, existing.error = (
                "cancelled",
                utcnow(),
                "Replaced by a new preview.",
            )
            db.flush()
            events.job_changed(db, existing)
        else:
            return existing  # a confirmed cleanup is running
    job, _ = jobs.create(db, "backup_cleanup", user=user, params={"filters": clean}, job_key=key)
    return job


def cleanup_confirm(db: Session, user: User, job: QualityJob, *, confirm_large: bool = False) -> QualityJob:
    """Carry out a ready preview (``quality.manage`` and the administrator setting; more than
    ``cleanup_confirm_over`` backups needs the route's explicit confirmation).

    The preview completes and a new ``backup_cleanup`` job deletes its backups, checking each one again first. A large
    cleanup (more than ``cleanup_confirm_over``) needs an administrator (``system.manage``) and ``confirm_large``
    (``POST /quality/backups/cleanup-confirm``; the generic ``/quality/jobs/{id}/confirm`` can't confirm it)."""
    if job.kind != "backup_cleanup" or (job.params or {}).get("confirmed"):
        raise Conflict("This isn't a backup cleanup preview.")
    if job.state != "ready" or (job.expires_at is not None and job.expires_at < utcnow()):
        raise Conflict("This preview can't be confirmed any more.", details={"state": job.state})
    if not user.has_permission("quality.manage"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["quality.manage"]})
    plan = job.result or {}
    count = int(plan.get("count") or 0)
    over = settings(db).cleanup_confirm_over
    if count > over:
        if not user.has_permission("system.manage"):
            raise Forbidden(f"A cleanup of more than {over} backups needs an administrator.",
                            details={"missing": ["system.manage"]})  # fmt: skip
        if not confirm_large:
            raise BadRequest(f"This cleanup deletes {count} backups: confirm the large deletion.",
                             details={"confirm_large": "required"})  # fmt: skip
    job.state, job.finished_at = "completed", utcnow()
    db.flush()
    events.job_changed(db, job)
    run_job, _ = jobs.create(db, "backup_cleanup", user=user, job_key=job.job_key,
                             params={"confirmed": True, "preview_job_id": str(job.id),
                                     "backup_ids": list(plan.get("backup_ids") or [])})  # fmt: skip
    job.result = {**plan, "cleanup_job_id": str(run_job.id)}
    db.flush()
    return run_job


jobs.confirmer("backup_cleanup")(lambda db, user, job: cleanup_confirm(db, user, job))


def _delete_planned(db: Session, ids: list[str], *, actor: User | None, reason: str,
                    job: QualityJob | None = None) -> dict[str, Any]:  # fmt: skip
    """Delete planned backups (each checked again first). ``reason`` for ``quality.backup_expired``:
    ``automatic_cleanup`` (expired backups only) or ``cleanup`` (a person confirmed a preview, which may hold backups
    that hadn't expired and failed ones)."""
    deleted: list[str] = []
    kept: list[dict[str, Any]] = []
    freed = 0
    now = utcnow()
    for index, raw in enumerate(ids):
        if job is not None and index % 20 == 0 and index and not jobs.heartbeat(db, job):
            break
        backup = db.get(AudioBackup, uuid.UUID(raw))
        if backup is None or backup.state == "deleted":
            continue
        reasons = keep_reasons(db, backup, now)
        if reasons:
            kept.append({"backup_id": raw, "reasons": reasons})
            continue
        try:
            freed += _remove_copy(db, backup, actor=actor, reason="Backup cleanup (Sonara Quality)")
        except Exception as exc:  # an outage: this one stays for the next cleanup
            db.rollback()
            kept.append({"backup_id": raw, "reasons": ["storage_unavailable"]})
            logger.info("backup not deleted", extra={"backup_id": raw, "error": type(exc).__name__})
            continue
        backup.state, backup.deleted_at = "deleted", utcnow()
        deleted.append(raw)
        publish_updated(db, backup)
        db.commit()
    if deleted:
        history.record(db, "backup_deleted", actor=actor, count=len(deleted),
                       details={"backup_ids": deleted[:100], "bytes": freed, "cleanup": True})  # fmt: skip
        events.emit(db, "quality.backup_expired", {"count": len(deleted), "backup_ids": deleted, "deleted": True,
                                                   "reason": reason})  # fmt: skip
    return {"deleted": len(deleted), "deleted_ids": deleted[:MAX_BATCH], "kept": kept[:MAX_BATCH],
            "bytes_freed": freed}  # fmt: skip


# --- maintenance (the quality.backups schedule) -------------------------------------------------------------------


def _expire(db: Session, now: datetime) -> list[str]:
    """Backups past their retention (and older versions beyond ``keep_versions``) become ``expired``."""
    expired: list[str] = []
    for backup in db.scalars(select(AudioBackup).where(AudioBackup.state.in_(("verified", "restored")),
                                                       AudioBackup.retain_until.isnot(None),
                                                       AudioBackup.retain_until <= now).limit(5000)):  # fmt: skip
        backup.state = "expired"
        if backup.copy_id is not None:
            row = db.get(MediaAssetLocation, backup.copy_id)
            if row is not None:
                row.protected = False
        expired.append(str(backup.id))
    for backup in db.scalars(select(AudioBackup).where(AudioBackup.state.in_(("verified", "restored")),
                                                       AudioBackup.retain_until.is_(None),
                                                       AudioBackup.policy["keep_versions"].isnot(None)).limit(5000)):  # fmt: skip
        if not _version_kept(db, backup):
            backup.state, backup.retain_until = "expired", now
            expired.append(str(backup.id))
    db.flush()
    return expired


def run(db: Session) -> dict[str, Any]:
    """The ``quality.backups`` schedule (off by default): verification due (``backup_verify_interval_days``), expiry
    (``quality.backup_expiring``/``quality.backup_expired``), quota warnings (``quality.backup_quota_reached``) and,
    only when ``automatic_cleanup``, deletion of expired backups. Returns a summary.

    The pass commits as it goes (each deletion of a backup copy is final, so its row is saved at once). Called inside
    a savepoint (the scheduled task's), it works in a session of its own."""
    if db.in_nested_transaction():
        from sonara.db.session import session_scope

        with session_scope() as own:
            return _maintenance(own)
    return _maintenance(db)


def _maintenance(db: Session) -> dict[str, Any]:
    from sonara.services.quality import upgrade

    cfg = settings(db)
    now = utcnow()
    out: dict[str, Any] = {"swept": upgrade.sweep(db), "failed": 0, "verify_queued": 0, "expiring": 0, "expired": 0,
                           "deleted": 0, "quota": False}  # fmt: skip
    # Storage's own checks found a backup copy damaged or missing
    for backup, copy_state in db.execute(
            select(AudioBackup, MediaAssetLocation.state)
            .join(MediaAssetLocation, MediaAssetLocation.id == AudioBackup.copy_id)
            .where(AudioBackup.state.in_(("verified", "expired", "restored")),
                   (MediaAssetLocation.verify_ok.is_(False))
                   | MediaAssetLocation.state.in_(("missing", "deleted", "failed"))).limit(1000)).all():  # fmt: skip
        mark_failed(db, backup, "Storage's integrity check found the backup copy damaged or missing.",
                    reason="checksum_mismatch" if copy_state == "present" else "missing")  # fmt: skip
        out["failed"] += 1
    due = list(db.scalars(select(AudioBackup.id).where(
        AudioBackup.state.in_(("verified", "restored", "expired")),
        (AudioBackup.verified_at.is_(None)) | (AudioBackup.verified_at < now - timedelta(days=cfg.backup_verify_interval_days)),
    ).order_by(AudioBackup.verified_at.nulls_first()).limit(MAX_BATCH)))  # fmt: skip
    if due:
        jobs.create(db, "backup_verify", user=None, params={"backup_ids": [str(i) for i in due], "scheduled": True},
                    job_key="quality:backup_verify:scheduled")  # fmt: skip
        out["verify_queued"] = len(due)
    soon = now + timedelta(days=cfg.backup_expiring_notice_days)
    expiring = [b for b in db.scalars(select(AudioBackup).where(
        AudioBackup.state.in_(("verified", "restored")), AudioBackup.retain_until.isnot(None),
        AudioBackup.retain_until > now, AudioBackup.retain_until <= soon).limit(5000))
        if not (b.policy or {}).get("expiring_notified")]  # fmt: skip
    if expiring:
        for backup in expiring:
            backup.policy = {**(backup.policy or {}), "expiring_notified": True}
        events.emit(db, "quality.backup_expiring", {"count": len(expiring), "backup_ids": [b.id for b in expiring],
                                                    "expires_before": soon.isoformat()})  # fmt: skip
        _notify_managers(
            db,
            "quality.backup_expiring",
            f"{len(expiring)} backup{'s' if len(expiring) != 1 else ''} expire soon",
            "They can be deleted by a cleanup after they expire.",
            group_key="quality-backups-expiring",
        )
        out["expiring"] = len(expiring)
    expired = _expire(db, now)
    if expired:
        history.record(db, "backup_expired", count=len(expired), details={"backup_ids": expired[:100]})
        events.emit(db, "quality.backup_expired", {"count": len(expired), "backup_ids": expired, "deleted": False,
                                                   "reason": "expired"})  # fmt: skip
        out["expired"] = len(expired)
    quota = cfg.backup_quota_gb * 1024**3
    if quota and used_bytes(db) >= quota * 0.95:
        _quota_reached(db, None)
        out["quota"] = True
    db.commit()
    if cfg.automatic_cleanup:
        plan = _plan(db, {"expired_only": True, "include_failed": False})
        ids = plan["backup_ids"][: cfg.cleanup_confirm_over]
        if ids:
            out["deleted"] = _delete_planned(db, ids, actor=None, reason="automatic_cleanup")["deleted"]
        if plan["count"] > len(ids):
            _notify_managers(db, None, "A backup cleanup needs your approval",
                             f"{plan['count'] - len(ids)} more expired backups can be deleted: review a cleanup "
                             "preview in the Backup Manager.", group_key="quality-backups-cleanup",
                             severity="warning")  # fmt: skip
    db.commit()
    return out


# --- job handlers -------------------------------------------------------------------------------------------------


@jobs.handler("backup")
def _run_backup(db: Session, job: QualityJob) -> dict[str, Any]:
    audio = db.get(AudioFile, job.audio_file_id) if job.audio_file_id else None
    if audio is None:
        raise NotFound("The file was removed.")
    params = job.params or {}
    user = db.get(User, job.created_by_id) if job.created_by_id else None
    try:
        backup = create(db, audio, reason=str(params.get("reason") or "manual"), job=job, user=user,
                        strategy=str(params.get("strategy") or "manual_cleanup"))  # fmt: skip
    except QualityConflict as exc:
        reason = (exc.details or {}).get("reason")
        if reason == "no_backup_location":
            jobs.wait(db, job, "backup_location", retry_at=utcnow() + timedelta(hours=1))
            return {}
        if reason == "no_capacity":
            jobs.wait(db, job, "backup_capacity", retry_at=utcnow() + timedelta(hours=1))
            return {}
        if reason == "location_unavailable":
            jobs.wait(db, job, "storage", retry_at=utcnow() + timedelta(minutes=15))
            return {}
        raise
    return {"backup_id": str(backup.id), "state": backup.state}


@jobs.handler("backup_verify")
def _run_backup_verify(db: Session, job: QualityJob) -> dict[str, Any]:
    params = job.params or {}
    ids = [params["backup_id"]] if params.get("backup_id") else list(params.get("backup_ids") or [])
    ok = failed = skipped = 0
    for index, raw in enumerate(ids):
        if index and not jobs.heartbeat(db, job):
            break
        backup = db.get(AudioBackup, uuid.UUID(str(raw)))
        if backup is None:
            continue
        outcome = check(db, backup, job=job)
        if outcome == "ok":
            ok += 1
        elif outcome in ("mismatch", "missing"):
            failed += 1
        else:
            skipped += 1
        db.commit()
        jobs.set_progress(db, job, (index + 1) / max(1, len(ids)))
    out: dict[str, Any] = {"checked": ok + failed + skipped, "ok": ok, "failed": failed, "skipped": skipped}
    if params.get("backup_id"):
        backup = db.get(AudioBackup, uuid.UUID(str(params["backup_id"])))
        out.update({"backup_id": str(params["backup_id"]), "verify_ok": backup.verify_ok if backup else None,
                    "state": backup.state if backup else None})  # fmt: skip
    return out


@jobs.handler("backup_cleanup")
def _run_backup_cleanup(db: Session, job: QualityJob) -> dict[str, Any]:
    params = job.params or {}
    if params.get("confirmed"):
        actor = db.get(User, job.created_by_id) if job.created_by_id else None
        return _delete_planned(db, [str(i) for i in params.get("backup_ids") or []], actor=actor, reason="cleanup",
                               job=job)  # fmt: skip
    plan = _plan(db, _filters(params.get("filters")))
    job.state = "ready"
    return plan


__all__ = ["capacity_ok", "cleanup_confirm", "cleanup_preview", "create", "delete", "destination", "get",
           "list_backups", "request_verify", "run", "verify"]  # fmt: skip
