"""What Sonara Flow's storage nodes call (``services/flow/nodes/actions_storage.py`` and the storage condition
fields): free space per location, selections, and the seams to the jobs and cache services.

Jobs (``sonara.services.storage.jobs``)
    Migrations, replications, integrity checks and archive restores are created through the four functions below.

    Recursion protection: jobs created by a workflow finish later, in a worker, outside the step. Each passes the
    step's ``origin`` (``flow.context.current_origin``) as a dict; the job keeps it (``origin`` column) and emits its
    completion event inside that origin (``jobs.common._flow_origin``), so Flow's chain and depth limits apply to
    workflows that react to ``storage.migration_completed`` / ``storage.replication_completed``.

Cache (cache builder, contract §8)
    :func:`cache_unavailable` says why the cache can't be used (caching is switched off).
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

from sonara.models import StorageLocation, StorageProvider, Track, User
from sonara.services.storage import health
from sonara.services.storage.base import NotSupported

logger = logging.getLogger("sonara.storage.automation")

DISK_TIMEOUT_S = 5.0
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="storage-free")
NETWORK_FLAVORS = ("smb", "nfs")
# what Flow's storage nodes select (``collections``: a collection's owned recordings; Sonara Collections, Phase 35)
SELECTION_KINDS = ("tracks", "albums", "artists", "playlists", "collections", "library_roots", "locations",
                   "all")  # fmt: skip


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
    """A migration job started by a workflow (``trigger="flow"``). It starts by itself once estimated; ``origin`` (the
    step's) is kept on the job, so its ``storage.migration_completed`` event stays within Flow's chain limits."""
    jobs = jobs_module("migration")
    if jobs is None:
        raise NotSupported("Storage migrations aren't available on this server.")
    job = jobs.create(db, selection=selection, destination=destination, actor=actor, name=name,
                      delete_source=delete_source, verify=verify, trigger="flow", origin=origin)  # fmt: skip
    return _job(job, "migration")


def create_replication(db: Session, *, selection: dict[str, Any], destination: StorageLocation, role: str,
                       name: str | None, actor: User | None,
                       origin: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """A replication job started by a workflow (``trigger="flow"``), like :func:`create_migration`."""
    jobs = jobs_module("replication")
    if jobs is None:
        raise NotSupported("Storage replication isn't available on this server.")
    job = jobs.create(db, selection=selection, destination=destination, actor=actor, role=role, name=name,
                      verify="checksum", trigger="flow", origin=origin)  # fmt: skip
    return _job(job, "replication")


def queue_integrity(db: Session, *, selection: dict[str, Any] | None, location: StorageLocation | None,
                    sample: int | None, actor: User | None) -> int:  # fmt: skip
    """Integrity checks in the background (``POST /storage/integrity/verify``); returns how many were queued."""
    jobs = jobs_module("integrity")
    if jobs is None:
        raise NotSupported("Integrity checks aren't available on this server.")
    return int(jobs.queue_verify(db, selection=selection, location=location, sample=sample, actor=actor))


def restore_track(db: Session, track: Track, *, days: int, actor: User | None) -> dict[str, Any]:
    """Ask for a track's archived file (or its first archived copy) to be restored. ``{requested: 1}``, or
    ``{requested: 0, skipped}`` when nothing of the track is in archive storage."""
    from sonara.core.errors import Conflict

    jobs = jobs_module("restore")
    if jobs is None:
        raise NotSupported("Restoring archived files isn't available on this server.")
    try:
        audio = jobs.restore_track(db, track, days=days, actor=actor)
    except Conflict as exc:
        return {"requested": 0, "skipped": exc.message}
    return {"requested": 1, "audio_file_id": str(audio.id)}


# --- bandwidth and cost protection (Phase 34, INTEGRATION SEAM) ---------------------------------------------------
#
# Sonara Flow's bandwidth conditions and actions call the routing, metering and enforcement services through these
# functions. Each looks the service up when it's called, so a server without it answers None (conditions) or
# ``NotSupported`` (actions, which the editor shows as unavailable). What's expected of each service:
#
# * ``storage.variants`` (routing): ``profiles(db)``, ``request(db, audio_file_ids, profile_key, *, origin)``,
#   ``has_current(db, track_id)`` (contracts);
# * ``storage.quota`` (enforcement): ``remaining(db, *, user_id=None, location_id=None, period="month") -> dict``
#   whose ``remaining_bytes`` is what's left (None: no allowance) (contracts), and for the actions
#   ``set_user_allowance(db, *, user_id, period, limit_bytes, actor=None)``,
#   ``suspend_cloud_playback(db, *, location_id=None, until=None, reason="", actor=None)`` and
#   ``resume_cloud_playback(db, *, location_id=None, actor=None)``;
# * ``storage.metering`` (metering): ``remaining_budget(db, *, provider_id=None) -> float | None``.


def _service(name: str) -> ModuleType | None:
    try:
        return importlib.import_module(f"sonara.services.storage.{name}")
    except ModuleNotFoundError as exc:
        if exc.name is not None and exc.name.startswith(f"sonara.services.storage.{name}"):
            return None
        raise


def service_function(module: str, name: str) -> Any:
    """``sonara.services.storage.<module>.<name>``, or None when this server doesn't have it."""
    found = _service(module)
    return getattr(found, name, None) if found is not None else None


def require_function(module: str, name: str, what: str) -> Any:
    function = service_function(module, name)
    if function is None:
        raise NotSupported(f"{what} isn't available on this server.")
    return function


def _remaining(db: Session, **kwargs: Any) -> int | None:
    remaining = service_function("quota", "remaining")
    if remaining is None:
        return None
    try:
        result = remaining(db, **kwargs)
    except Exception:
        logger.debug("remaining allowance unknown", exc_info=True)
        return None
    if not isinstance(result, dict):
        return None
    values = [i.get("remaining_bytes") for i in result.get("items") or [] if isinstance(i, dict)]
    if "remaining_bytes" in result:
        values.append(result.get("remaining_bytes"))
    left = [int(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool)]
    return min(left) if left else None  # the tightest allowance that applies


def remaining_bytes(db: Session, *, user_id: Any = None) -> int | None:
    """What's left of a monthly transfer allowance (the installation's, or a person's); None without one."""
    return _remaining(db, user_id=user_id, period="month")


def within_allowance(db: Session, user_id: Any) -> bool | None:
    """Whether a person has transfer allowance left this month (no allowance: yes); None without enforcement."""
    if service_function("quota", "remaining") is None:
        return None
    left = _remaining(db, user_id=user_id, period="month")
    return left is None or left > 0


def remaining_budget(db: Session) -> float | None:
    """What's left of the installation's estimated cost allowance this billing period; None without one."""
    function = service_function("metering", "remaining_budget")
    if function is None:
        return None
    try:
        value = function(db)
    except Exception:
        logger.debug("remaining budget unknown", exc_info=True)
        return None
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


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
