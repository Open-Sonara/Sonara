"""Sonara Vault behind Sonara Quality's backups and Sonara Migration's move-mode rollback (restore builder;
decisions §14, spec 55.31, 55.32, VD13).

**Quality.** Before copying a file it is about to replace, ``quality/backups.create`` asks :func:`quality_backup`
for a verified Vault object with the file's SHA-256 on a destination that survives the loss of this server
(``destinations.effective_role`` ``independent``, or the declared role when that is ``unknown``), or on a
``local_rollback`` destination when Quality itself would keep a same-device backup today (its routing resolves to a
location on the file's own device). Found: the backup is recorded as *Vault-backed* (``vault_object_id``, no copy, no
storage location; the location name is the Vault destination's), with the same checksums, retention and quality
information as a copied backup. Quality's verification (:func:`check_quality_backup`: the stored bytes against the
object's recorded SHA-256), restore and rollback (:func:`restore_quality_copy`: decrypted, checked against the original
SHA-256, placed without overwriting) read it through Vault; ``retire`` still requires a verified backup. Vault's
garbage collection keeps objects that ``audio_backups.vault_object_id`` points at (the policies builder).

**Migration.** A move-mode storage migration deletes each original after its copy is verified (Migration journals one
``deleted_by_move`` entry per storage migration). :func:`restore_moved_sources` brings those originals back from Vault
before Sonara Storage's rollback runs: per done item whose original copy is gone, the Vault object named by the
journal (``migration_journal.vault_object_id``, set where the deletion is guarded) or else found by the item's
recorded SHA-256 is decrypted, checked and written back to the source location under its old key (never over
different bytes), and the original copy row is recorded again, so the storage rollback puts the file back.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.paths import safe_join
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioBackup,
    AudioFile,
    LibraryRoot,
    MediaAssetLocation,
    StorageJobItem,
    StorageLocation,
    StorageMigrationJob,
    User,
    VaultDestination,
    VaultObject,
)
from sonara.services.vault import crypto, keys, paths, repository
from sonara.services.vault.store import ObjectMissing, StoreError, TransferBlocked, open_store

logger = logging.getLogger("sonara.vault.restore")

OBJECT_KINDS = ("audio", "file")

__all__ = ["check_quality_backup", "find_object", "quality_backup", "restore_moved_sources", "restore_quality_copy",
           "vault_reachable"]  # fmt: skip


# --- finding a usable object ---------------------------------------------------------------------------------------


def _role(db: Session, destination: VaultDestination) -> str:
    from sonara.services.vault import destinations

    role = destinations.effective_role(db, destination)
    if role == "unknown" and destination.role_declared in ("independent", "local_rollback"):
        return destination.role_declared
    return role


def find_object(db: Session, sha256: bytes, *, allow_local: bool,
                object_id: uuid.UUID | None = None) -> tuple[VaultObject, VaultDestination, str] | None:  # fmt: skip
    """A present, verified Vault object holding ``sha256`` on an enabled destination: independent destinations
    first, ``local_rollback`` ones only with ``allow_local``. ``object_id`` is tried first when given."""
    query = (select(VaultObject, VaultDestination).join(VaultDestination, VaultDestination.id == VaultObject.destination_id)
             .where(VaultObject.plaintext_sha256 == sha256, VaultObject.state == "present",
                    VaultObject.kind.in_(OBJECT_KINDS), VaultObject.verify_ok.is_(True),
                    VaultDestination.enabled.is_(True))
             .order_by(VaultObject.verified_at.desc().nulls_last()))  # fmt: skip
    rows = list(db.execute(query).all())
    if object_id is not None:
        rows.sort(key=lambda r: r[0].id != object_id)
    local: tuple[VaultObject, VaultDestination, str] | None = None
    for obj, destination in rows:
        if destination.health == "unavailable":
            continue
        role = _role(db, destination)
        if role == "independent":
            return obj, destination, role
        if role == "local_rollback" and allow_local and local is None:
            local = (obj, destination, role)
    return local


def _source_sha(db: Session, audio: AudioFile) -> bytes | None:
    from sonara.services.quality import backups
    from sonara.services.storage.base import StorageError

    try:
        return backups._source_sha(db, audio)
    except (OSError, StorageError):
        return None


def _same_device_accepted(db: Session, audio: AudioFile) -> bool:
    """Whether Quality would keep a same-device backup of this file today (its route resolves to a location on the
    file's own device)."""
    from sonara.services.quality import backups

    try:
        location, _problem = backups._route(db, audio)
        return location is not None and backups._same_device(db, audio, location)
    except Exception:
        return False


# --- Quality -------------------------------------------------------------------------------------------------------


def quality_backup(db: Session, audio: AudioFile, *, reason: str, user: User | None, job: Any,
                   replacement_audio_file_id: uuid.UUID | None, strategy: str) -> AudioBackup | None:  # fmt: skip
    """A Vault-backed Quality backup of ``audio`` when Vault already holds its bytes where Quality may count on them;
    None otherwise (Quality copies the file as before). Commits when it records one."""
    from sonara.models import RecordingQualityStatus, VaultProtectedAsset
    from sonara.services.quality import assets, backups, events, history

    # candidates first (the hash Sonara knows, what Vault backed up of this asset); the file is read only when Vault
    # may hold it, and its actual SHA-256 decides
    known = {bytes(b) for b in db.scalars(select(VaultProtectedAsset.plaintext_sha256).where(
        VaultProtectedAsset.asset_type == "audio", VaultProtectedAsset.asset_id == audio.id))}  # fmt: skip
    if audio.content_hash:
        known.add(bytes(audio.content_hash))
    if not known or db.scalar(select(VaultObject.id).where(VaultObject.plaintext_sha256.in_(known),
                                                           VaultObject.state == "present",
                                                           VaultObject.verify_ok.is_(True)).limit(1)) is None:  # fmt: skip
        return None
    sha = _source_sha(db, audio)
    if sha is not None and sha not in known:
        sha = None
    if sha is None:
        return None
    found = find_object(db, sha, allow_local=False) or (
        find_object(db, sha, allow_local=True) if _same_device_accepted(db, audio) else None)  # fmt: skip
    if found is None:
        return None
    obj, destination, role = found
    keep = backups.retention_for(db, strategy, audio.track_id)
    status_row = db.get(RecordingQualityStatus, audio.track_id) if audio.track_id else None
    now = utcnow()
    backup = AudioBackup(
        audio_file_id=audio.id, track_id=audio.track_id, replacement_audio_file_id=replacement_audio_file_id,
        location_id=None, location_name=destination.name[:100], original_root_id=audio.library_root_id,
        original_relative_path=audio.relative_path, original_tier=status_row.tier_key if status_row else None,
        original_quality=assets.summary(db, audio.id) or {}, size_bytes=int(obj.plaintext_size), source_sha256=sha,
        backup_sha256=sha, same_device=role == "local_rollback", state="verified", verified_at=obj.verified_at or now,
        verify_ok=True, protection=keep["protection"], retain_until=keep["retain_until"],
        policy={**(keep["policy"] or {}), "vault_backed": True}, reason=reason,
        created_by_id=user.id if user else None, job_id=job.id if job else None, vault_object_id=obj.id)  # fmt: skip
    db.add(backup)
    db.flush()
    backups._record_check(
        db, backup, audio.id, "ok", "sha256", expected=sha, actual=bytes(obj.plaintext_sha256)
    )
    history.record(db, "backup_created", track=audio.track_id, audio_file_id=audio.id, actor=user,
                   before=backup.original_quality or None,
                   details={"backup_id": backup.id, "vault_backed": True, "vault_destination_id": destination.id,
                            "reason": reason, "same_device": backup.same_device,
                            "quality_job_id": job.id if job else None})  # fmt: skip
    events.emit(db, "quality.backup_created", {"backup_id": backup.id, "track_id": backup.track_id,
                                               "audio_file_id": audio.id, "location_id": None,
                                               "size_bytes": backup.size_bytes})  # fmt: skip
    backups.publish_updated(db, backup)
    db.commit()
    return backup


def _object(db: Session, backup: AudioBackup) -> tuple[VaultObject | None, VaultDestination | None]:
    obj = db.get(VaultObject, backup.vault_object_id) if backup.vault_object_id else None
    destination = db.get(VaultDestination, obj.destination_id) if obj is not None else None
    return obj, destination


def vault_reachable(db: Session, backup: AudioBackup) -> bool:
    """Whether a Vault-backed backup can be read now: its object is present on an enabled destination that isn't
    known to be unavailable."""
    obj, destination = _object(db, backup)
    return bool(obj is not None and destination is not None and obj.state == "present" and destination.enabled
                and destination.health != "unavailable")  # fmt: skip


def check_quality_backup(db: Session, backup: AudioBackup, *, job: Any = None) -> str:
    """Quality's verification of a Vault-backed backup: the object is there, its size and its stored bytes' SHA-256
    are what Vault recorded, and it holds the original file's SHA-256. ``ok``, ``mismatch`` (the object is marked
    damaged), ``missing`` (marked missing) or ``error`` (the destination can't be read now: nothing changes)."""
    from sonara.services.quality import backups, history

    obj, destination = _object(db, backup)
    if obj is None or destination is None or obj.state in ("missing", "deleted"):
        backups.mark_failed(
            db, backup, "The backup's Sonara Vault object no longer exists.", reason="missing"
        )
        return "missing"
    if obj.state == "damaged" or bytes(obj.plaintext_sha256) != bytes(backup.source_sha256):
        backups._record_check(db, backup, None, "mismatch", "sha256", detail="The Vault object is damaged.")
        backups.mark_failed(db, backup, "The backup is damaged: its checksum doesn't match the original file.",
                            reason="checksum_mismatch")  # fmt: skip
        return "mismatch"
    try:
        store = open_store(db, destination)
        found = store.head(obj.name)
        if found is None:
            raise ObjectMissing("missing")
        stored_size = obj.stored_size if obj.stored_size is not None else obj.plaintext_size
        digest = hashlib.sha256()
        if found.size != stored_size:
            damaged = True
        else:
            with store.open(obj.name) as handle:
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
            expected = obj.stored_sha256 if obj.stored_sha256 is not None else obj.plaintext_sha256
            damaged = digest.digest() != bytes(expected)
    except ObjectMissing:
        obj.state = "missing"
        backups._record_check(db, backup, None, "missing", "size", detail="The Vault object isn't there.")
        backups.mark_failed(
            db, backup, "The backup is missing from its Sonara Vault destination.", reason="missing"
        )
        return "missing"
    except (StoreError, OSError) as exc:
        backups._record_check(db, backup, None, "error", "size", detail=type(exc).__name__)
        return "error"
    now = utcnow()
    if damaged:
        obj.state, obj.verify_ok, obj.verified_at = "damaged", False, now
        backups._record_check(
            db, backup, None, "mismatch", "sha256", detail="The Vault object's bytes changed."
        )
        backups.mark_failed(db, backup, "The backup is damaged: its checksum doesn't match the original file.",
                            reason="checksum_mismatch")  # fmt: skip
        return "mismatch"
    obj.verify_ok, obj.verified_at, obj.last_seen_at = True, now, now
    backups._record_check(db, backup, None, "ok", "sha256", expected=backup.source_sha256,
                          actual=bytes(obj.plaintext_sha256))  # fmt: skip
    backup.verify_ok, backup.verified_at, backup.backup_sha256 = True, now, bytes(obj.plaintext_sha256)
    db.flush()
    history.record(db, "backup_verified", track=backup.track_id, audio_file_id=backup.audio_file_id,
                   details={"backup_id": backup.id, "method": "sha256", "vault_backed": True,
                            "quality_job_id": job.id if job else None})  # fmt: skip
    backups.publish_updated(db, backup)
    return "ok"


def _fetch(db: Session, obj: VaultObject, destination: VaultDestination, target: Path, sha256: bytes) -> None:
    """Decrypt the object into ``target`` (promoted only when its SHA-256 matches). Budgets apply to destinations on
    Storage locations."""
    from sonara.services.vault import budgets

    remote = destination.kind != "builtin"
    if remote:
        blocked = budgets.check_object(db, policy_id=None, destination_id=destination.id,
                                       size=int(obj.stored_size or obj.plaintext_size), direction="download")  # fmt: skip
        if blocked is not None:
            raise TransferBlocked(blocked)
    store = open_store(db, destination)
    encryption = keys.encryption_for(db, destination, reading=True)
    result = repository.get_object(store, obj.name, target, encryption, plaintext_sha256=sha256,
                                   plaintext_size=int(obj.plaintext_size))  # fmt: skip
    if remote:
        budgets.record_transfer(db, policy_id=None, destination_id=destination.id,
                                downloaded=int(result.stored_size or obj.stored_size or 0), requests=1)  # fmt: skip


def restore_quality_copy(db: Session, audio: AudioFile, backup: AudioBackup, root: LibraryRoot, relative: str, *,
                         job: Any = None) -> None:  # fmt: skip
    """``quality/assets._restore_copy`` for a Vault-backed backup: decrypted and checked against the original
    SHA-256 before it enters the library, row first, never over another file; ``audio`` gets its place, size and
    modification time (not committed as present). Raises ``QualityConflict`` (``backup_unreachable``,
    ``backup_damaged``)."""
    from sonara.services.quality import assets, backups
    from sonara.services.quality import jobs as quality_jobs
    from sonara.services.quality.base import QualityConflict
    from sonara.services.storage import media, objects
    from sonara.services.storage.base import StorageError

    obj, destination = _object(db, backup)
    if obj is None or destination is None or not vault_reachable(db, backup):
        raise QualityConflict("The backup's Sonara Vault destination can't be read right now.",
                              details={"reason": "backup_unreachable", "backup_id": str(backup.id)})  # fmt: skip
    backup.state = "restoring"
    if job is not None:
        quality_jobs.set_step(db, job, "restoring", restore_audio_file_id=audio.id, backup_id=backup.id)
    db.commit()
    try:
        if media.is_remote_root(root):
            with paths.scratch("quality-restore") as work:
                temp = work / "original"
                _fetch(db, obj, destination, temp, bytes(backup.source_sha256))
                location = media.root_location(db, root)
                result = objects.put_file(db, location, relative, temp, sha256=bytes(backup.source_sha256),
                                          if_none_match=True, readback=False)  # fmt: skip
            audio.library_root_id, audio.relative_path = root.id, relative
            audio.object_etag, audio.object_version = result.info.etag, result.info.version
            audio.size_bytes = int(result.info.size)
            audio.mtime = result.info.last_modified or utcnow()
            return
        base = Path(root.path)
        temp = safe_join(base, assets._temp_name(relative))
        try:
            _fetch(db, obj, destination, temp, bytes(backup.source_sha256))
            audio.library_root_id, audio.relative_path = root.id, relative
            db.commit()
            final = safe_join(base, relative)
            for _ in range(5):
                if assets._link_no_clobber(temp, final):
                    break
                audio.relative_path = assets._free_relative(db, root, relative)
                db.commit()
                final = safe_join(base, audio.relative_path)
            else:
                raise QualityConflict("No free file name was found for the restored file.",
                                      details={"reason": "no_free_name"})  # fmt: skip
        finally:
            temp.unlink(missing_ok=True)
        st = final.stat()
        audio.size_bytes, audio.mtime = st.st_size, datetime.fromtimestamp(st.st_mtime, UTC)
    except crypto.DecryptFailed as exc:
        backup_id, object_id = backup.id, obj.id
        db.rollback()
        damaged = db.get(AudioBackup, backup_id)
        vault_object = db.get(VaultObject, object_id)
        if vault_object is not None:
            vault_object.state, vault_object.verify_ok, vault_object.verified_at = "damaged", False, utcnow()
        assert damaged is not None
        backups.mark_failed(db, damaged, "The backup doesn't match the original file's checksum.",
                            reason="checksum_mismatch")  # fmt: skip
        db.commit()
        raise QualityConflict("The backup is damaged: it doesn't match the original file.",
                              details={"reason": "backup_damaged", "backup_id": str(backup_id)}) from exc  # fmt: skip
    except (StoreError, StorageError, OSError, keys.KeyUnavailable) as exc:
        backup_id = backup.id
        db.rollback()
        waiting = db.get(AudioBackup, backup_id)
        if waiting is not None and waiting.state == "restoring":
            waiting.state = "verified"
            db.commit()
        raise QualityConflict("The backup's Sonara Vault destination can't be read right now.",
                              details={"reason": "backup_unreachable", "backup_id": str(backup_id)}) from exc  # fmt: skip


# --- Migration -----------------------------------------------------------------------------------------------------


def _journal_objects(db: Session, storage_job_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """Vault objects the guarded deletion recorded: item id (or asset id) → object id."""
    from sonara.models import MigrationJournalEntry

    found: dict[str, uuid.UUID] = {}
    rows = db.execute(select(MigrationJournalEntry.target_table, MigrationJournalEntry.target_id,
                             MigrationJournalEntry.vault_object_id)
                      .where(MigrationJournalEntry.storage_job_id == storage_job_id,
                             MigrationJournalEntry.vault_object_id.is_not(None)))  # fmt: skip
    for _table, target, object_id in rows:
        if object_id is not None:
            found[str(target)] = object_id
    return found


def restore_moved_sources(db: Session, sjob: StorageMigrationJob, *, dry_run: bool = False) -> dict[str, Any]:
    """Bring the originals a move-mode storage migration deleted back from Vault (see the module docstring).
    Returns ``{"restored", "already_there", "not_in_vault", "failed", "candidates"}``; with ``dry_run`` only counts
    what could come back. Commits per file. Runs in Migration's rollback (a worker)."""
    from sonara.services.storage import objects, registry
    from sonara.services.storage.base import ObjectNotFound, PreconditionFailed, StorageError
    from sonara.services.storage.jobs import common

    counts = {"restored": 0, "already_there": 0, "not_in_vault": 0, "failed": 0, "candidates": 0}
    if not sjob.delete_source:
        return counts
    journal = _journal_objects(db, sjob.id)
    items = list(db.scalars(select(StorageJobItem).where(StorageJobItem.migration_job_id == sjob.id,
                                                         StorageJobItem.state == "done",
                                                         StorageJobItem.asset_type == "audio")
                            .order_by(StorageJobItem.id)))  # fmt: skip
    for item in items:
        present = db.scalar(select(MediaAssetLocation.id).where(
            MediaAssetLocation.job_item_id == item.id, MediaAssetLocation.location_id == item.source_location_id,
            MediaAssetLocation.state == "present"))  # fmt: skip
        if present is not None or item.source_location_id is None:
            continue
        counts["candidates"] += 1
        sha = bytes(item.checksum_sha256) if item.checksum_sha256 else None
        object_id = journal.get(str(item.id)) or journal.get(str(item.asset_id))
        found = None
        if object_id is not None:
            obj = db.get(VaultObject, object_id)
            if obj is not None and sha is None:
                sha = bytes(obj.plaintext_sha256)
        if sha is not None:
            found = find_object(db, sha, allow_local=True, object_id=object_id)
        if found is None:
            counts["not_in_vault"] += 1
            continue
        if dry_run:
            counts["restored"] += 1
            continue
        obj, destination, _role_name = found
        sha = bytes(obj.plaintext_sha256)
        source = db.get(StorageLocation, item.source_location_id)
        if source is None or source.mode != "read_write":
            counts["failed"] += 1
            continue
        try:
            with paths.scratch("migration-restore") as work:
                temp = work / "original"
                _fetch(db, obj, destination, temp, sha)
                size = temp.stat().st_size
                try:
                    result = objects.put_file(db, source, item.source_key, temp, sha256=sha, if_none_match=True,
                                              readback=False)  # fmt: skip
                    etag, version = result.info.etag, result.info.version
                except PreconditionFailed:
                    adapter = registry.adapter_for(db, source)
                    there, _ = objects.readback_sha256(adapter, item.source_key)
                    if there != sha:  # something else took the name: never overwritten
                        counts["failed"] += 1
                        continue
                    etag = version = None
                    counts["already_there"] += 1
            common.upsert_copy(db, "audio", item.asset_id, source.id, object_key=item.source_key, role="secondary",
                               state="present", preferred_for_streaming=False, size_bytes=size, checksum_sha256=sha,
                               etag=etag, object_version=version, storage_class=None, verified_at=utcnow(),
                               verify_ok=True, last_seen_at=utcnow(), job_item_id=item.id)  # fmt: skip
            db.commit()
            counts["restored"] += 1
        except (
            crypto.DecryptFailed,
            StoreError,
            StorageError,
            ObjectNotFound,
            OSError,
            keys.KeyUnavailable,
        ) as exc:
            db.rollback()
            logger.warning("a moved original couldn't be restored from Vault: %s", type(exc).__name__)
            counts["failed"] += 1
    return counts
