"""Garbage collection of Vault objects (owner: policies builder, decisions §9): job kind ``gc``, one destination at
a time under the session advisory lock ``(40, crc32(destination id))`` held by a dedicated connection.

**Mark** — every object something still needs:

* the objects named by every point manifest found on the destination (its database, configuration, files list and
  catalog parts, and each entry of its files list, read from the local manifest cache and downloaded when missing).
  If **any** manifest or files list can't be read, nothing is deleted: the job ends with the ``chain_invalid`` alert;
* Sonara Quality's vault-backed audio backups (``audio_backups.vault_object_id``, unless deleted), Sonara Migration's
  journal (``migration_journal.vault_object_id``), protected operations' objects
  (``vault_operations.protected_objects``), recycle bin entries' held objects (``media[].object_id`` of trashed
  entries), and the protected-asset index of points that aren't deleted.

**Sweep** — content, manifest, catalog and configuration objects that aren't marked, weren't written or reused in
the last 24 hours (nor since the oldest active backup or protection job started), and whose provider lock has passed:
each is marked ``deleted`` first (a conditional update, so a backup can't reuse it afterwards), then deleted from
the destination (its exact version on a versioned bucket). Key files, deletion records and snapshots are never
swept. While a backup or protection job is running the job waits, so an object can't be reused while it is being
removed. Usage (requests) and an audit entry are recorded.
"""

from __future__ import annotations

import contextlib
import logging
import uuid
import zlib
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, delete, or_, select, text, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioBackup,
    MigrationJournalEntry,
    User,
    VaultDestination,
    VaultJob,
    VaultObject,
    VaultOperation,
    VaultProtectedAsset,
    VaultRecoveryPoint,
    VaultRecycleBin,
)
from sonara.services import audit
from sonara.services.vault import alerts, jobs, registry

logger = logging.getLogger("sonara.vault.gc")

__all__ = ["GRACE", "LOCK_CLASS", "SWEEP_KINDS", "DestinationLock", "collect", "lock_key", "start", "writing"]

LOCK_CLASS = 40
GRACE = timedelta(hours=24)
SWEEP_KINDS = ("audio", "video", "artwork", "file", "database", "manifest", "catalog", "config")
WRITERS = ("backup", "protect")
BATCH = 200


class ManifestUnreadable(Exception):
    """A point manifest or files list on the destination couldn't be read: nothing may be deleted."""


def lock_key(destination_id: uuid.UUID | str) -> int:
    """The advisory lock key of a destination (signed 32-bit ``crc32`` of its id)."""
    value = zlib.crc32(str(destination_id).encode())
    return value - 2**32 if value >= 2**31 else value


class DestinationLock:
    """The destination's advisory lock on a dedicated connection: exclusive for garbage collection, shared for
    writers (:func:`writing`)."""

    def __init__(self, destination_id: uuid.UUID | str, *, shared: bool = False) -> None:
        self.key = lock_key(destination_id)
        self.shared = shared
        self.conn: Any = None

    def acquire(self) -> bool:
        from sonara.db.session import get_engine

        self.conn = get_engine().connect()
        fn = "pg_try_advisory_lock_shared" if self.shared else "pg_try_advisory_lock"
        got = bool(self.conn.execute(text(f"SELECT {fn}(:c, :k)"), {"c": LOCK_CLASS, "k": self.key}).scalar())
        self.conn.commit()
        if not got:
            self.conn.close()
            self.conn = None
        return got

    def release(self) -> None:
        if self.conn is None:
            return
        fn = "pg_advisory_unlock_shared" if self.shared else "pg_advisory_unlock"
        try:
            self.conn.execute(text(f"SELECT {fn}(:c, :k)"), {"c": LOCK_CLASS, "k": self.key})
            self.conn.commit()
        except Exception:
            logger.debug("vault gc lock release failed", exc_info=True)
        finally:
            self.conn.close()
            self.conn = None


@contextlib.contextmanager
def writing(destination_id: uuid.UUID | str) -> Iterator[bool]:
    """For writers (the backup engine, protection): hold the destination's shared lock while choosing and writing
    objects; yields False when garbage collection holds it (wait and try later)."""
    lock = DestinationLock(destination_id, shared=True)
    got = lock.acquire()
    try:
        yield got
    finally:
        if got:
            lock.release()


def start(db: Session, destination_id: uuid.UUID, *, origin: str = "system",
          actor_id: uuid.UUID | None = None) -> VaultJob:  # fmt: skip
    """Queue garbage collection for a destination (one active job per destination)."""
    job, _ = jobs.create_or_get(db, "gc", job_key=f"gc:{destination_id}", origin=origin, actor_id=actor_id,
                                params={"destination_id": str(destination_id)}, destination_id=destination_id)  # fmt: skip
    return job


# --- mark -----------------------------------------------------------------------------------------------------------


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _marked_names(
    db: Session, destination: VaultDestination, store: Any, encryption: Any
) -> tuple[set[str], int]:
    """Object names the destination's point manifests reference; raises :class:`ManifestUnreadable`."""
    import gzip
    import json

    from sonara.services.vault import crypto, repository
    from sonara.services.vault.store import StoreError

    names: set[str] = set()
    manifests = 0
    try:
        listed = list(repository.list_points(store))
    except StoreError as exc:
        raise ManifestUnreadable("the destination's points couldn't be listed") from exc
    for point_id, _name, encrypted in listed:
        manifests += 1
        try:
            if encrypted and not encryption.encrypted:
                raise repository.RepositoryError("no key for an encrypted point")
            manifest = repository.read_point_manifest(store, point_id, encryption)
            for value in manifest.values():
                if isinstance(value, dict) and isinstance(value.get("object"), str):
                    names.add(value["object"])
            files = manifest.get("files")
            if isinstance(files, dict) and isinstance(files.get("object"), str):
                sha = bytes.fromhex(str(files["sha256"])) if files.get("sha256") else None
                path = repository.cached_jsonl(store, destination.id, files["object"], encryption,
                                               plaintext_sha256=sha)  # fmt: skip
                for entry in repository.read_jsonl(path):
                    obj = entry.get("obj") if isinstance(entry, dict) else None
                    if isinstance(obj, str):
                        names.add(obj)
        except (repository.RepositoryError, crypto.CryptoError, StoreError, OSError, EOFError, ValueError,
                gzip.BadGzipFile, json.JSONDecodeError) as exc:  # fmt: skip
            raise ManifestUnreadable(f"recovery point {point_id} couldn't be read") from exc
    return names, manifests


def _marked_ids(db: Session, destination_id: uuid.UUID) -> set[uuid.UUID]:
    """Objects other parts of Sonara hold on to."""
    ids: set[uuid.UUID] = set()
    ids.update(i for i in db.scalars(select(AudioBackup.vault_object_id).where(
        AudioBackup.vault_object_id.is_not(None), AudioBackup.state != "deleted")) if i is not None)  # fmt: skip
    ids.update(i for i in db.scalars(select(MigrationJournalEntry.vault_object_id)
                                     .where(MigrationJournalEntry.vault_object_id.is_not(None))) if i is not None)  # fmt: skip
    for objects in db.scalars(select(VaultOperation.protected_objects)):
        for value in (objects or {}).values():
            parsed = _uuid(value)
            if parsed is not None:
                ids.add(parsed)
    for media in db.scalars(select(VaultRecycleBin.media).where(VaultRecycleBin.state == "trashed")):
        for entry in media or []:
            parsed = _uuid(entry.get("object_id")) if isinstance(entry, dict) else None
            if parsed is not None:
                ids.add(parsed)
    ids.update(db.scalars(select(VaultProtectedAsset.object_id)
                          .outerjoin(VaultRecoveryPoint, VaultRecoveryPoint.id == VaultProtectedAsset.point_id)
                          .where(VaultProtectedAsset.destination_id == destination_id,
                                 or_(VaultProtectedAsset.point_id.is_(None), VaultRecoveryPoint.status != "deleted"))))  # fmt: skip
    return ids


def _writers_running(db: Session) -> bool:
    return db.scalar(select(VaultJob.id).where(VaultJob.kind.in_(WRITERS), VaultJob.status == "running")
                     .limit(1)) is not None  # fmt: skip


def _cutoff(db: Session) -> Any:
    """Objects written or reused after this may belong to a point still being made."""
    now = utcnow()
    oldest = db.scalar(select(VaultJob.created_at).where(VaultJob.kind.in_(WRITERS),
                                                         VaultJob.status.in_(registry.JOB_ACTIVE))
                       .order_by(VaultJob.created_at).limit(1))  # fmt: skip
    cutoff = now - GRACE
    return min(cutoff, oldest) if oldest is not None else cutoff


# --- sweep ----------------------------------------------------------------------------------------------------------


def collect(db: Session, destination: VaultDestination, *, actor: User | None = None,
            checkpoint: Any = None) -> dict[str, Any]:  # fmt: skip
    """Mark and sweep one destination (the caller holds its lock). Raises :class:`ManifestUnreadable` after opening
    the ``chain_invalid`` alert when a manifest can't be read (nothing deleted)."""
    from sonara.services.vault import budgets, keys
    from sonara.services.vault.store import ObjectMissing, StoreError, open_store

    store = open_store(db, destination)
    encryption = keys.encryption_for(db, destination, reading=True)
    try:
        names, manifests = _marked_names(db, destination, store, encryption)
    except ManifestUnreadable as exc:
        alerts.open_alert(db, "chain_invalid", ("destination", str(destination.id)),
                          f"Garbage collection on {destination.name} stopped: a recovery point couldn't be read, so "
                          "nothing was deleted. Verify the destination's points.",
                          details={"reason": "manifest_unreadable"})  # fmt: skip
        logger.warning("vault gc aborted: %s", exc, extra={"destination_id": str(destination.id)})
        raise
    keep_ids = _marked_ids(db, destination.id)
    cutoff = _cutoff(db)
    now = utcnow()
    candidates = [row for row in db.execute(
        select(VaultObject.id, VaultObject.name).where(
            VaultObject.destination_id == destination.id, VaultObject.state != "deleted",
            VaultObject.kind.in_(SWEEP_KINDS),
            or_(and_(VaultObject.last_seen_at.is_(None), VaultObject.created_at < cutoff),
                VaultObject.last_seen_at < cutoff),
            or_(VaultObject.retain_until.is_(None), VaultObject.retain_until <= now)))
        if row.name not in names and row.id not in keep_ids]  # fmt: skip
    deleted, failed, freed, requests = 0, 0, 0, 0
    for start_at in range(0, len(candidates), BATCH):
        if _writers_running(db):
            break
        batch = [row.id for row in candidates[start_at : start_at + BATCH]]
        claimed = list(db.execute(
            update(VaultObject).where(VaultObject.id.in_(batch), VaultObject.state != "deleted",
                                      or_(VaultObject.last_seen_at.is_(None), VaultObject.last_seen_at < cutoff))
            .values(state="deleted")
            .returning(VaultObject.id, VaultObject.name, VaultObject.version_id, VaultObject.stored_size,
                       VaultObject.plaintext_size)))  # fmt: skip
        db.commit()  # from here on no backup reuses them
        gone: list[uuid.UUID] = []
        for row in claimed:
            try:
                store.delete(row.name, version_id=row.version_id, size=row.stored_size)
                requests += 1
            except ObjectMissing:
                pass
            except StoreError:
                failed += 1
                db.execute(update(VaultObject).where(VaultObject.id == row.id).values(state="present"))
                continue
            deleted += 1
            gone.append(row.id)
            freed += int(row.stored_size or row.plaintext_size or 0)
        if gone:  # that version of those assets is no longer protected
            db.execute(delete(VaultProtectedAsset).where(VaultProtectedAsset.object_id.in_(gone)))
        db.commit()
        if checkpoint is not None:
            checkpoint({"deleted": deleted, "failed": failed, "freed_bytes": freed})
    budgets.record_transfer(db, policy_id=None, destination_id=destination.id, requests=requests + manifests)
    alerts.resolve(db, "chain_invalid", ("destination", str(destination.id)))
    result = {"manifests": manifests, "candidates": len(candidates), "deleted": deleted, "failed": failed,
              "freed_bytes": freed, "waited_for_backup": deleted + failed < len(candidates)}  # fmt: skip
    audit.record(db, "vault.gc", actor=actor, target_type="vault_destination", target_id=destination.id,
                 details=result)  # fmt: skip
    return result


def _job(ctx: jobs.JobContext) -> dict[str, Any]:
    from sonara.services.vault import policies_schedule
    from sonara.services.vault.store import StoreError

    db = ctx.db
    destination_id = _uuid(ctx.params.get("destination_id"))
    destination = db.get(VaultDestination, destination_id) if destination_id else None
    if destination is None:
        return {"skipped": "destination_gone"}
    if policies_schedule.recovery_mode_active(db):
        ctx.wait(
            "recovery_mode",
            retry_in=timedelta(hours=1),
            detail="Nothing is deleted while recovery mode is on.",
        )
    if not destination.enabled:
        return {"skipped": "destination_disabled"}
    if _writers_running(db):
        ctx.wait("backup", retry_in=timedelta(minutes=15), detail="Waits for running backups to finish.")
    lock = DestinationLock(destination.id)
    if not lock.acquire():
        ctx.wait("lock", retry_in=timedelta(minutes=5), detail="Another job holds the destination.")
    try:
        ctx.step("gc")
        actor = db.get(User, ctx.job.created_by_id) if ctx.job.created_by_id else None
        try:
            return collect(db, destination, actor=actor)
        except ManifestUnreadable:
            db.commit()  # keep the alert
            ctx.fail("A recovery point on the destination couldn't be read; nothing was deleted.")
        except StoreError as exc:
            ctx.retry(f"The destination couldn't be reached ({type(exc).__name__}).")
    finally:
        lock.release()


jobs.register("gc", _job)
