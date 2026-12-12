"""From the 1.11 backups to Sonara Vault (decisions §13): bootstrap steps and the legacy surfaces.

Bootstrap steps (``vault.bootstrap.ensure`` runs them after migrations, each in a savepoint, idempotent):

* ``engine.essential_protection`` — once (the internal ``vault_bootstrap`` group remembers it), when no policy exists,
  **Essential Protection** (``profile_key`` ``essential_protection``, the official profile) from the ``backups`` settings:
  daily or weekly at 03:00 in ``vault.timezone``, keep N → retention ``daily``/``weekly`` N, the secret key and
  artwork when they were included, to this server's folder, plus a location destination when a ``backups`` routing
  rule places backups on a storage location (this server's folder stays too when ``keep_local_copy`` was on);
* ``engine.legacy_backups`` — every completed ``backup_records`` row with a file becomes a ``legacy`` recovery point
  (``legacy_backup_id``; its file stays where it is and ``/admin/backups/{id}/download`` serves it); runs that were
  still queued or running are failed;
* ``engine.legacy_schedule`` — the ``maintenance.backup`` system schedule is removed (policies have their own).

Legacy surfaces: :func:`list_backups`, :func:`start_backup`, :func:`download` and :func:`delete` serve the
``/admin/backups`` aliases (kept for this release) and Sonara Flow's ``action.system.backup``.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete as sql_delete
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    BackupRecord,
    ScheduledTask,
    VaultDestination,
    VaultJob,
    VaultObject,
    VaultPointCopy,
    VaultPolicy,
    VaultRecoveryPoint,
)
from sonara.services.vault import bootstrap, registry

logger = logging.getLogger("sonara.vault.engine")

ESSENTIAL_KEY = "essential_protection"  # the official profile's key (policies_profiles)
ESSENTIAL_NAME = "Essential Protection"
ONE_OFF_KEY = "backup:one-off"  # the job key of the legacy surfaces' one-off backups
INTERRUPTED = "Interrupted by the update to Sonara Vault."

__all__ = ["ESSENTIAL_KEY", "LegacyBackup", "delete", "download", "essential_policy", "fetch_database",
           "legacy_job", "list_backups", "start_backup"]  # fmt: skip


# --- bootstrap ------------------------------------------------------------------------------------------------------


def essential_policy(db: Session) -> VaultPolicy | None:
    return db.scalar(select(VaultPolicy).where(VaultPolicy.profile_key == ESSENTIAL_KEY).order_by(
        VaultPolicy.created_at).limit(1))  # fmt: skip


def _backups_location(db: Session) -> Any:
    from sonara.services.storage import routing

    try:
        return routing.choose_location(db, routing.RouteContext(content_type="backups"), default=None)
    except Exception:
        logger.warning("the backups routing rule couldn't be read", exc_info=True)
        return None


def create_essential(db: Session) -> dict[str, Any]:
    """Essential Protection from the legacy ``backups`` settings, when no policy exists yet. Done once: after the first
    look, policies are the administrator's (all of them deleted stays all of them deleted)."""
    from sonara.services.settings import BackupSettings, VaultBootstrapState, get_group, put_group
    from sonara.services.vault import config
    from sonara.services.vault.policies_profiles import PROFILES

    state = get_group(db, "vault_bootstrap", VaultBootstrapState)
    if state.essential_checked_at is not None:
        return {"created": False, "reason": "checked before"}
    put_group(db, "vault_bootstrap", state.model_copy(update={"essential_checked_at": utcnow().isoformat()}))
    if db.scalar(select(VaultPolicy.id).limit(1)) is not None:
        return {"created": False}
    legacy = get_group(db, "backups", BackupSettings)
    builtin = bootstrap.builtin_destination(db)
    if builtin is None:
        return {"created": False, "reason": "no built-in destination"}
    destinations: list[uuid.UUID] = []
    location = _backups_location(db)
    if location is not None:
        existing = db.scalar(select(VaultDestination).where(VaultDestination.kind == "location",
                                                            VaultDestination.storage_location_id == location.id))  # fmt: skip
        if existing is None:
            name = f"{location.name} (backups)"[:100]
            if db.scalar(select(VaultDestination.id).where(VaultDestination.name == name)) is not None:
                name = f"{location.name} (Vault {uuid.uuid4().hex[:4]})"[:100]
            existing = VaultDestination(name=name, kind="location", storage_location_id=location.id,
                                        prefix="sonara-vault", encryption="none", role_declared="auto",
                                        repository_id=uuid.uuid4())  # fmt: skip
            db.add(existing)
            db.flush()
        destinations.append(existing.id)
        if legacy.keep_local_copy:
            destinations.insert(0, builtin.id)
    else:
        destinations.append(builtin.id)
    categories = ["database", "configuration"]
    if legacy.include_secret_key:
        categories.append("secret_key")
    if legacy.include_artwork:
        categories.append("artwork")
    schedule: dict[str, Any] = {"mode": legacy.interval, "time": "03:00", "timezone": config.settings(db).timezone,
                                "jitter_s": 900, "catch_up": True}  # fmt: skip
    if legacy.interval == "weekly":
        schedule["days"] = ["sun"]
    # Checked and tested like the official Essential Protection profile; kept as the old settings kept backups.
    profile = PROFILES[ESSENTIAL_KEY].policy
    what = "Your database, settings and configuration" + (" and artwork" if legacy.include_artwork else "")
    when = "every night" if legacy.interval == "daily" else "every Sunday night"
    policy = VaultPolicy(
        name=ESSENTIAL_NAME if db.scalar(select(VaultPolicy.id).where(VaultPolicy.name == ESSENTIAL_NAME)) is None
        else f"{ESSENTIAL_NAME} ({uuid.uuid4().hex[:4]})",
        description=f"{what} {when} (from the backup settings of earlier versions). Add a destination away from "
                    "this server to survive losing it.",
        profile_key=ESSENTIAL_KEY, origin="legacy", enabled=legacy.enabled,
        backup_type="full" if legacy.include_artwork else "metadata", categories=categories,
        destination_ids=destinations, schedule=schedule, full_every={},
        retention={legacy.interval: legacy.keep}, verification=dict(profile["verification"]),
        restore_test=dict(profile["restore_test"]), limits={}, priority="essential",
        failure=dict(profile["failure"]), notify=dict(profile["notify"]),
        rpo_minutes=(2 if legacy.interval == "daily" else 8) * 1440, state={},
    )  # fmt: skip
    db.add(policy)
    db.flush()
    return {"created": True, "policy_id": str(policy.id), "destinations": len(destinations)}


def convert_legacy_backups(db: Session) -> dict[str, Any]:
    """``backup_records`` → ``legacy`` points (once per record); unfinished runs are failed."""
    from sonara.services import backup

    converted = failed = 0
    known = set(db.scalars(select(VaultRecoveryPoint.legacy_backup_id).where(
        VaultRecoveryPoint.legacy_backup_id.is_not(None))))  # fmt: skip
    for record in db.scalars(select(BackupRecord).order_by(BackupRecord.created_at)):
        if record.status in ("queued", "running"):
            record.status, record.finished_at, record.error = "failed", utcnow(), INTERRUPTED
            failed += 1
            continue
        if record.status != "completed" or record.id in known:
            continue
        try:
            present = backup.has_file(record)
        except Exception:
            present = False
        if not present:
            continue
        details = record.details or {}
        includes = list(details.get("includes") or [])
        categories = ["database"] + [c for c in ("secret_key", "artwork") if c in includes]
        coverage = {"categories": {key: ({"state": "complete"} if key in categories else {"state": "not_configured"})
                                   for key in registry.CATEGORIES},
                    "legacy": {"location": (details.get("storage") or {}).get("location")}}  # fmt: skip
        db.add(VaultRecoveryPoint(
            kind="legacy", status="complete", categories=categories, coverage=coverage,
            boundary={"alembic_revision": details.get("alembic_revision")},
            counts={"tables": details.get("tables") or 0, "rows": details.get("rows") or 0,
                    "bytes_total": record.size_bytes or 0},
            legacy_backup_id=record.id, created_by_id=record.created_by_id, created_at=record.created_at,
            completed_at=record.finished_at or record.created_at, verification="none",
            note="A backup from an earlier version of Sonara.",
        ))  # fmt: skip
        converted += 1
    db.flush()
    return {"converted": converted, "failed": failed}


def remove_legacy_schedule(db: Session) -> dict[str, Any]:
    removed = db.execute(sql_delete(ScheduledTask).where(ScheduledTask.task_name == "maintenance.backup",
                                                     ScheduledTask.entity_id.is_(None)))  # fmt: skip
    return {"removed": int(getattr(removed, "rowcount", 0) or 0)}


bootstrap.register("engine.essential_protection", create_essential, order=20)
bootstrap.register("engine.legacy_backups", convert_legacy_backups, order=30)
bootstrap.register("engine.legacy_schedule", remove_legacy_schedule, order=40)


# --- /admin/backups ------------------------------------------------------------------------------------------------


@dataclass
class LegacyBackup:
    """One row of ``/admin/backups``: a recovery point that holds the database (or a backup job not started
    yet)."""

    id: uuid.UUID
    kind: str
    status: str
    filename: str | None
    size_bytes: int | None
    details: dict[str, Any]
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    file_present: bool
    storage_location: dict[str, Any] | None


_STATUS = {"creating": "running", "complete": "completed", "partial": "completed", "failed": "failed",
           "expired": "failed", "deleted": "failed"}  # fmt: skip


def _database_copy(db: Session, point: VaultRecoveryPoint) -> tuple[VaultDestination, VaultObject] | None:
    """An unencrypted stored copy of the point's database archive (what the legacy download may serve)."""
    from sonara.services.vault import repository
    from sonara.services.vault.store import open_store

    for copy in db.scalars(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id,
                                                        VaultPointCopy.state.in_(("stored", "verified")))):  # fmt: skip
        destination = db.get(VaultDestination, copy.destination_id)
        if destination is None or destination.encryption != "none":
            continue
        try:
            manifest = repository.read_point_manifest(open_store(db, destination), point.id)
        except Exception:
            logger.debug("a copy's manifest couldn't be read for the legacy download", exc_info=True)
            continue
        name = (manifest.get("database") or {}).get("object")
        if not name:
            continue
        row = db.scalar(select(VaultObject).where(VaultObject.destination_id == destination.id,
                                                  VaultObject.name == name, VaultObject.state == "present"))  # fmt: skip
        if row is not None:
            return destination, row
    return None


def _encrypted_only(db: Session, point: VaultRecoveryPoint) -> bool:
    ids = list(db.scalars(select(VaultPointCopy.destination_id).where(
        VaultPointCopy.point_id == point.id, VaultPointCopy.state.in_(("stored", "verified")))))  # fmt: skip
    if not ids:
        return False
    return all(
        d.encryption != "none"
        for d in db.scalars(select(VaultDestination).where(VaultDestination.id.in_(ids)))
    )


def to_legacy(db: Session, point: VaultRecoveryPoint, *, cheap: bool = True) -> LegacyBackup:
    from sonara.services import backup
    from sonara.services.vault import engine

    origin_kind = "manual"
    job = db.get(VaultJob, point.id)
    if job is not None and job.origin == "schedule":
        origin_kind = "scheduled"
    counts = point.counts or {}
    details = {"tables": counts.get("tables"), "rows": counts.get("rows"),
               "includes": [c for c in ("secret_key", "artwork") if c in (point.categories or [])],
               "alembic_revision": (point.boundary or {}).get("alembic_revision"), "point_kind": point.kind,
               "point_status": point.status, "policy_id": str(point.policy_id) if point.policy_id else None}  # fmt: skip
    if point.legacy_backup_id is not None:
        record = db.get(BackupRecord, point.legacy_backup_id)
        if record is not None:
            location = None
            if record.storage_location_id is not None:
                from sonara.models import StorageLocation

                found = db.get(StorageLocation, record.storage_location_id)
                location = {"id": record.storage_location_id, "name": found.name if found else ""}
            try:
                present = backup.has_file(record)
            except Exception:
                present = False
            return LegacyBackup(id=point.id, kind=record.kind, status="completed", filename=record.filename,
                                size_bytes=record.size_bytes, details={**(record.details or {}), **details},
                                error=None, created_at=record.created_at, started_at=record.started_at,
                                finished_at=record.finished_at, file_present=present,
                                storage_location=location)  # fmt: skip
    present = point.status in ("complete", "partial") and not _encrypted_only(db, point)
    if present and not cheap:
        present = _database_copy(db, point) is not None
    return LegacyBackup(id=point.id, kind=origin_kind, status=_STATUS.get(point.status, point.status),
                        filename=engine.download_name(point) if present else None,
                        size_bytes=counts.get("bytes_total"), details=details, error=point.error,
                        created_at=point.created_at, started_at=job.started_at if job is not None else None,
                        finished_at=point.completed_at, file_present=present, storage_location=None)  # fmt: skip


def _job_row(job: VaultJob) -> LegacyBackup:
    return LegacyBackup(id=job.id, kind="scheduled" if job.origin == "schedule" else "manual",
                        status="queued" if job.status in ("queued", "waiting", "paused") else "running",
                        filename=None, size_bytes=None, details={"categories": (job.params or {}).get("categories")},
                        error=None, created_at=job.created_at, started_at=job.started_at, finished_at=None,
                        file_present=False, storage_location=None)  # fmt: skip


def legacy_job(db: Session, job: VaultJob) -> LegacyBackup:
    """A backup job as a ``/admin/backups`` row: its point once it exists, else the job waiting to start."""
    point = db.get(VaultRecoveryPoint, job.id)
    return to_legacy(db, point) if point is not None else _job_row(job)


def list_backups(db: Session, *, limit: int = 50,
                 after: tuple[datetime, uuid.UUID] | None = None) -> tuple[list[LegacyBackup], bool]:  # fmt: skip
    """Points that hold the database (newest first; ``after`` is the ``created_at`` and id of the previous page's
    last point), with backup jobs whose point doesn't exist yet first on the first page. Returns (rows, whether a
    next page exists); the next cursor is the last row's ``created_at`` and id."""
    from sqlalchemy import tuple_

    rows: list[LegacyBackup] = []
    if after is None:
        started = select(VaultRecoveryPoint.id)
        pending = db.scalars(select(VaultJob).where(VaultJob.kind == "backup",
                                                    VaultJob.status.in_(registry.JOB_ACTIVE),
                                                    VaultJob.id.not_in(started))
                             .order_by(VaultJob.created_at.desc()).limit(20))  # fmt: skip
        rows.extend(
            _job_row(job) for job in pending if "database" in ((job.params or {}).get("categories") or [])
        )
    stmt = (select(VaultRecoveryPoint).where(VaultRecoveryPoint.categories.contains(["database"]),
                                             VaultRecoveryPoint.status != "deleted")
            .order_by(VaultRecoveryPoint.created_at.desc(), VaultRecoveryPoint.id.desc()).limit(limit + 1))  # fmt: skip
    if after is not None:
        stmt = stmt.where(tuple_(VaultRecoveryPoint.created_at, VaultRecoveryPoint.id) < tuple_(*after))
    points = list(db.scalars(stmt))
    rows.extend(to_legacy(db, p) for p in points[:limit])
    return rows, len(points) > limit


def start_backup(db: Session, *, actor_id: uuid.UUID | None, origin: str = "manual",
                 essential: bool = True) -> tuple[VaultJob, bool]:  # fmt: skip
    """``POST /admin/backups`` and Flow's backup action: run Essential Protection (``essential``, when it exists and
    is on), else a one-off ``metadata`` point (database and configuration) on this server's folder. A backup these
    surfaces started that is still going is answered instead (one at a time, as in 1.11). Returns (job, whether it
    was started now)."""
    from sonara.services.vault import engine, jobs

    found = essential_policy(db)
    for key in (
        ONE_OFF_KEY,
        f"backup:{found.id}" if found is not None else None,
    ):  # one at a time, as in 1.11
        going = jobs.active(db, key) if key else None
        if going is not None:
            return going, False
    policy = found if essential else None
    if policy is not None and policy.enabled:
        return engine._queue(db, policy_id=policy.id, kind=policy.backup_type, categories=list(policy.categories or []),
                             destination_ids=list(policy.destination_ids or []), origin=origin, actor_id=actor_id,
                             operation_id=None, note=None, enqueue=True)  # fmt: skip
    builtin = bootstrap.builtin_destination(db)
    return engine._queue(db, policy_id=None, kind="metadata", categories=["database", "configuration"],
                         destination_ids=[builtin.id] if builtin is not None else [], origin=origin,
                         actor_id=actor_id, operation_id=None, note=None, enqueue=True,
                         job_key=ONE_OFF_KEY)  # fmt: skip


def find(db: Session, backup_id: uuid.UUID) -> tuple[VaultRecoveryPoint | None, BackupRecord | None]:
    """A legacy id: a recovery point (or its legacy record), or a record not converted (yet)."""
    point = db.get(VaultRecoveryPoint, backup_id)
    if point is not None:
        record = db.get(BackupRecord, point.legacy_backup_id) if point.legacy_backup_id else None
        return point, record
    record = db.get(BackupRecord, backup_id)
    if record is not None:
        point = db.scalar(select(VaultRecoveryPoint).where(VaultRecoveryPoint.legacy_backup_id == record.id))
        return point, record
    return None, None


@dataclass
class Download:
    """What the legacy download serves: a local file, or a stream of chunks."""

    filename: str
    path: Path | None = None
    chunks: Any = None
    size: int | None = None
    close: Any = None
    cleanup: Any = None  # called once the file was sent


def download(db: Session, backup_id: uuid.UUID) -> Download:
    """The legacy file of a converted backup, or the database archive of an unencrypted point (read in place in this
    server's folder; from a location, fetched and checked into the work area first, removed by ``cleanup`` after it
    was sent). Encrypted points are restored through Sonara Vault."""
    from sonara.services import backup
    from sonara.services.vault import crypto, repository
    from sonara.services.vault.store import StoreError, open_store

    point, record = find(db, backup_id)
    if record is not None:
        try:
            return Download(filename=record.filename or "backup.tar.gz", path=backup.file_for(record))
        except NotFound:
            if not backup.is_remote(record):
                raise
            chunks, size, close = backup.open_remote(db, record)
            return Download(
                filename=record.filename or "backup.tar.gz", chunks=chunks, size=size, close=close
            )
    if point is None:
        raise NotFound("Backup not found.")
    if point.status not in ("complete", "partial") or "database" not in (point.categories or []):
        raise NotFound("This backup has no file.")
    found = _database_copy(db, point)
    if found is None:
        if _encrypted_only(db, point):
            raise Conflict("This backup is encrypted: restore it, or browse it, in Sonara Vault.",
                           details={"reason": "encrypted"})  # fmt: skip
        raise NotFound("This backup has no file.")
    from sonara.services.vault import engine

    destination, row = found
    store = open_store(db, destination)
    local = store.local_path(row.name)
    name = engine.download_name(point)
    if local is not None:
        if not local.is_file():
            raise NotFound("The backup file is missing from its destination.")
        return Download(filename=name, path=local)
    # A remote copy is fetched (and checked) into the work area first, then served as a file and removed after.
    from sonara.services.vault import paths

    folder = paths.work_dir() / f"download-{uuid.uuid4().hex}"
    folder.mkdir(parents=True)
    target = folder / name
    try:
        repository.get_object(store, row.name, target, repository.NONE, plaintext_sha256=row.plaintext_sha256,
                              plaintext_size=row.plaintext_size)  # fmt: skip
    except (StoreError, repository.RepositoryError, crypto.DecryptFailed) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise Conflict(
            "The backup's destination can't be reached right now, or its copy is damaged."
        ) from exc
    return Download(filename=name, path=target, cleanup=lambda: shutil.rmtree(folder, ignore_errors=True))


def delete(db: Session, backup_id: uuid.UUID, *, actor: Any) -> None:
    """Delete a converted legacy backup (its file and record; the point is marked deleted). Vault points are
    removed by their policy's retention or in Sonara Vault."""
    from sonara.services import backup

    point, record = find(db, backup_id)
    if point is None and record is None:
        raise NotFound("Backup not found.")
    if record is None or (point is not None and point.kind != "legacy"):
        raise Conflict("Recovery points are removed by their policy's retention or in Sonara Vault.",
                       details={"reason": "vault_point"})  # fmt: skip
    if record.status in ("queued", "running"):
        raise Conflict("This backup is still running.")
    if point is not None:
        point.status, point.legacy_backup_id = "deleted", None
        db.flush()
    backup.remove(db, record, actor=actor)


def fetch_database(db: Session, backup_id: uuid.UUID) -> Path:
    """``sonara restore --backup-id``: the database archive of a recovery point (from the first stored copy that
    can be read, decrypted and checked) or of a legacy backup, as a file in the backup folder."""
    from sonara.services import backup
    from sonara.services.vault import engine, keys, repository
    from sonara.services.vault.store import StoreError, open_store

    point, record = find(db, backup_id)
    if record is not None:
        return backup.fetch_remote(db, record)
    if point is None or "database" not in (point.categories or []):
        raise NotFound("No recovery point or backup with this id holds the database.")
    problems: list[str] = []
    for copy in db.scalars(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id,
                                                        VaultPointCopy.state.in_(("stored", "verified")))):  # fmt: skip
        destination = db.get(VaultDestination, copy.destination_id)
        if destination is None:
            continue
        try:
            store = open_store(db, destination)
            encryption = keys.encryption_for(db, destination, reading=True)
            manifest = repository.read_point_manifest(store, point.id, encryption)
            info = manifest.get("database") or {}
            if not info.get("object"):
                continue
            target = backup.backup_dir() / engine.download_name(point)
            repository.get_object(store, info["object"], target, encryption,
                                  plaintext_sha256=bytes.fromhex(info["sha256"]),
                                  plaintext_size=int(info["size"]))  # fmt: skip
            return target
        except (StoreError, repository.RepositoryError, keys.KeyUnavailable, ValueError) as exc:
            problems.append(f"{destination.name}: {getattr(exc, 'message', None) or exc}")
        except Exception as exc:  # a damaged or undecryptable copy: try the next one
            problems.append(f"{destination.name}: {type(exc).__name__}")
    raise NotFound("No copy of this recovery point could be read" + (f" ({'; '.join(problems)})" if problems
                                                                     else "") + ".")  # fmt: skip
