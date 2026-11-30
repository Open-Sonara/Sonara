"""What Sonara Flow's storage nodes call (``services/flow/nodes/actions_storage.py`` and the storage condition
fields): free space per location, selections, and the seams to the jobs and cache services.

INTEGRATION SEAM (jobs builder, contract §9)
    Migrations, replications, integrity checks and archive restores belong to ``sonara.services.storage.jobs``. The
    functions below call that package by its contract names (``jobs.migration.create``, ``jobs.replication.create``,
    ``jobs.integrity.queue``, ``jobs.restore.restore_track``) with the signatures documented on each. Until the package
    exists they raise :class:`NotSupported`, which a workflow step reports as ``not_supported`` ("… isn't available on
    this server yet"). If the jobs builder's names or signatures differ, adapt only these four functions.

    Recursion protection: jobs created by a workflow finish later, in a worker, outside the step. Each seam passes the
    step's ``origin`` (``flow.context.current_origin``) as a dict; the jobs service should keep it on the job and emit
    its completion event inside ``current_origin.set(Origin(**origin))``, so Flow's chain and depth limits apply to
    workflows that react to ``storage.migration_completed`` / ``storage.replication_completed``.

Cache (cache builder, contract §8)
    :func:`cache_unavailable` says why the cache can't be used: the ``storage_cache`` settings group doesn't exist yet
    (the cache stub is in place) or caching is switched off. Pinning goes through ``cache.pin``, whose stub raises
    ``NotSupported``.
"""

from __future__ import annotations

import importlib
import logging
import shutil
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from types import ModuleType
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import StorageLocation, StorageProvider, Track, User
from sonara.services.storage import health
from sonara.services.storage.base import NotSupported

logger = logging.getLogger("sonara.storage.automation")

DISK_TIMEOUT_S = 5.0
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="storage-free")
NETWORK_FLAVORS = ("smb", "nfs")
SELECTION_KINDS = ("tracks", "albums", "artists", "playlists", "library_roots", "locations", "all")


# --- free space ---------------------------------------------------------------------------------------------------


def _disk_free(path: str, flavor: str) -> int | None:
    try:
        if flavor not in NETWORK_FLAVORS:
            return int(shutil.disk_usage(path).free)
        return int(_POOL.submit(shutil.disk_usage, path).result(timeout=DISK_TIMEOUT_S).free)
    except (OSError, FutureTimeout):
        return None


def free_bytes(db: Session, location: StorageLocation) -> int | None:
    """Free space on a location as far as Sonara knows: what its quota leaves, and for local folders the free space
    of their filesystem (the smaller of both). None when neither is known (a remote location without a quota)."""
    provider = db.get(StorageProvider, location.provider_id)
    known: list[int] = []
    if location.quota_bytes:
        known.append(max(0, int(location.quota_bytes) - int(location.used_bytes or 0)))
    if provider is not None and provider.kind == "local" and location.base_path:
        disk = _disk_free(location.base_path, provider.flavor)
        if disk is not None:
            known.append(disk)
    return min(known) if known else None


def lowest_free_bytes(db: Session) -> int | None:
    """The least free space among enabled locations that know theirs (``system.storage_free_bytes``)."""
    values = [free_bytes(db, loc) for loc in db.scalars(select(StorageLocation).where(StorageLocation.enabled.is_(True)))
              if not health.is_open(loc.id)]  # fmt: skip
    known = [v for v in values if v is not None]
    return min(known) if known else None


# --- jobs (INTEGRATION SEAM) --------------------------------------------------------------------------------------


def jobs_module(name: str) -> ModuleType | None:
    """``sonara.services.storage.jobs.<name>``, or None while the jobs builder's package isn't on this server."""
    try:
        return importlib.import_module(f"sonara.services.storage.jobs.{name}")
    except ModuleNotFoundError as exc:
        if exc.name is not None and exc.name.startswith("sonara.services.storage.jobs"):
            return None
        raise


def _job(job: Any, kind: str) -> dict[str, Any]:
    return {"id": str(job.id), "name": job.name, "state": job.state, "kind": kind}


def create_migration(db: Session, *, selection: dict[str, Any], destination: StorageLocation, delete_source: bool,
                     verify: str, name: str | None, actor: User | None,
                     origin: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """A migration job started by a workflow (``trigger="flow"``), to run as soon as it's estimated.

    Calls ``jobs.migration.create(db, *, selection, destination, delete_source, verify, name, schedule_at, trigger,
    actor, origin) -> StorageMigrationJob``."""
    jobs = jobs_module("migration")
    if jobs is None:
        raise NotSupported("Storage migrations aren't available on this server yet.")
    job = jobs.create(db, selection=selection, destination=destination, delete_source=delete_source, verify=verify,
                      name=name, schedule_at=utcnow(), trigger="flow", actor=actor, origin=origin)  # fmt: skip
    return _job(job, "migration")


def create_replication(db: Session, *, selection: dict[str, Any], destination: StorageLocation, role: str,
                       name: str | None, actor: User | None,
                       origin: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """A replication job started by a workflow (``trigger="flow"``).

    Calls ``jobs.replication.create(db, *, selection, destination, role, verify, name, schedule_at, trigger, actor,
    origin) -> StorageReplicationJob``."""
    jobs = jobs_module("replication")
    if jobs is None:
        raise NotSupported("Storage replication isn't available on this server yet.")
    job = jobs.create(db, selection=selection, destination=destination, role=role, verify="checksum", name=name,
                      schedule_at=utcnow(), trigger="flow", actor=actor, origin=origin)  # fmt: skip
    return _job(job, "replication")


def queue_integrity(db: Session, *, selection: dict[str, Any] | None, location: StorageLocation | None,
                    sample: int | None, actor: User | None) -> int:  # fmt: skip
    """Integrity checks in the background (``POST /storage/integrity/verify``); returns how many were queued.

    Calls ``jobs.integrity.queue(db, *, selection, location, sample, actor) -> int``."""
    jobs = jobs_module("integrity")
    if jobs is None:
        raise NotSupported("Integrity checks aren't available on this server yet.")
    return int(jobs.queue(db, selection=selection, location=location, sample=sample, actor=actor))


def restore_track(db: Session, track: Track, *, days: int, actor: User | None) -> dict[str, Any]:
    """Ask for archived copies of a track to be restored (``POST /tracks/{id}/storage/restore``).

    Calls ``jobs.restore.restore_track(db, track, *, days, actor) -> dict`` (``{requested, already_available, …}``)."""
    jobs = jobs_module("restore")
    if jobs is None:
        raise NotSupported("Restoring archived files isn't available on this server yet.")
    return dict(jobs.restore_track(db, track, days=days, actor=actor))


# --- cache --------------------------------------------------------------------------------------------------------


def cache_unavailable(db: Session) -> tuple[str, str] | None:
    """Why the local cache can't take files now, as ``(step error code, message)`` (None: it can)."""
    from sonara.services import settings

    schema = settings.GROUPS.get("storage_cache")
    if schema is None:
        return "not_supported", "The storage cache isn't available on this server yet."
    if getattr(settings.get_group(db, "storage_cache", schema), "enabled", True) is False:
        return "cache_disabled", "The storage cache is switched off (Settings → Storage → Cache)."
    return None
