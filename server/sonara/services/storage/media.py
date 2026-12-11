"""The audio access layer (contract §7): where an audio file's bytes are and how to get at them.

An ``AudioFile``'s **primary copy** is its library root's location plus ``relative_path``. Extra copies are
``media_asset_locations`` rows; the local cache is ``cache_entries``. None of them is ever another AudioFile or
Track. For a local root (a folder), everything here behaves exactly as before: the path is
``safe_join(root.path, relative_path)`` and nothing touches the network.

Base functions (core): :func:`copies`, :func:`availability`, :func:`availability_map`, :func:`local_file`,
:func:`open_reader`, :func:`store_new`, :func:`write_sidecar`. The scan and stream builders extend this module by
adding functions, never by changing these.

``MediaUnavailable`` answers HTTP 503 ``media_unavailable`` (``details.reason``: ``unavailable``, ``missing`` or
``budget``) or 409 ``media_archived`` for files that need a restore first. Unavailable is never "missing": a
provider outage doesn't mark files missing.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Literal

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, PathNotAllowed, SonaraError
from sonara.core.paths import safe_join, sanitize_component
from sonara.models import (
    AudioFile,
    CacheEntry,
    LibraryRoot,
    MediaAssetLocation,
    StorageLocation,
    StorageProvider,
    User,
)
from sonara.services.library import media_key
from sonara.services.storage import (
    background,
    cache,
    config,
    costs,
    flavors,
    health,
    objects,
    registry,
    usage,
)
from sonara.services.storage.base import (
    Capability,
    ObjectArchived,
    ObjectInfo,
    ObjectNotFound,
    PreconditionFailed,
    ProviderUnavailable,
    ReadOnlyLocation,
    StorageAdapter,
    StorageError,
    validate_key,
)

logger = logging.getLogger("sonara.storage.media")

REMOTE_ROOT_PREFIX = "storage://"
CopyRole = Literal["primary", "secondary", "backup", "replica", "archive", "cache"]
Network = Literal["local", "remote"]  # where a client is (core.network.client_network), Phase 34
Availability = Literal["available", "cached", "unavailable", "archived", "missing"]
# Purposes whose downloads count against storage.background_fetch_daily_gb and honour fetch_for_analysis.
# Phase 36: "quality", "integrity" and "spectrogram" (Sonara Quality's passes) are background analysis too, so they
# honour fetch_for_analysis, the daily fetch budget, windows and cost restrictions (QM7).
BACKGROUND_PURPOSES = frozenset({"analysis", "fingerprint", "recognition", "prefetch", "waveform", "variant",
                                 "quality", "integrity", "spectrogram"})  # fmt: skip
ANALYSIS_PURPOSES = frozenset({"analysis", "fingerprint", "recognition", "waveform", "quality", "integrity",
                               "spectrogram"})  # fmt: skip


class MediaUnavailable(SonaraError):
    """No copy of the file can be read right now. ``reason``: unavailable, archived, missing or budget."""

    status_code, code = 503, "media_unavailable"

    def __init__(
        self, reason: str, message: str | None = None, *, restore: dict[str, Any] | None = None
    ) -> None:
        defaults = {
            "unavailable": "This file is unavailable right now: its storage can't be reached.",
            "archived": "This file is in archive storage and has to be restored before it can be played.",
            "missing": "This file is missing.",
            "budget": "This file can't be downloaded right now (a download limit was reached).",
        }
        details: dict[str, Any] = {"reason": reason}
        if restore is not None:
            details["restore"] = restore
        super().__init__(message or defaults.get(reason, defaults["unavailable"]), details=details)
        self.reason = reason
        if reason == "archived":
            self.status_code, self.code = 409, "media_archived"


@dataclass(frozen=True)
class Copy:
    location: StorageLocation
    key: str
    role: CopyRole
    local_path: Path | None  # set for local locations and cache entries
    size: int | None
    etag: str | None
    version: str | None
    archived: bool
    preferred: bool
    healthy: bool = True  # local copies are always "healthy" here: readers check the file itself
    state: str = "present"
    copy_id: uuid.UUID | None = None  # the media_asset_locations row (None for the primary and the cache)
    # Phase 36: False for a copy playback never picks by itself: on a backup-only location (``playback_allowed``
    # false) or a protected Sonara Quality backup. ``copies(purpose="stream")`` leaves such copies out.
    playback: bool = True

    @property
    def remote(self) -> bool:
        return self.local_path is None

    @property
    def readable(self) -> bool:
        return self.healthy and not self.archived and self.state == "present"


@dataclass(frozen=True)
class StoredObject:
    relative_path: str
    size: int
    mtime: datetime
    etag: str | None
    version: str | None
    sha256: bytes | None


# --- roots and locations --------------------------------------------------------------------------------------------


def is_remote_root(root: LibraryRoot) -> bool:
    """A root on a remote location (its ``path`` is ``storage://<location id>``, never a filesystem path)."""
    return root.path.startswith(REMOTE_ROOT_PREFIX)


def remote_root_path(location_id: uuid.UUID) -> str:
    return f"{REMOTE_ROOT_PREFIX}{location_id}"


def root_location(db: Session, root: LibraryRoot) -> StorageLocation:
    location = db.get(StorageLocation, root.storage_location_id)
    if location is None:  # the FK makes this impossible; keep the error explicit
        raise StorageError("This library has no storage location.")
    return location


def _provider(db: Session, location: StorageLocation) -> StorageProvider | None:
    return db.get(StorageProvider, location.provider_id)


def _is_local(db: Session, location: StorageLocation) -> bool:
    provider = _provider(db, location)
    return provider is not None and provider.kind == "local"


def _healthy(db: Session, location: StorageLocation) -> bool:
    """Remote locations: enabled, circuit closed and not marked unavailable."""
    return location.enabled and location.health_status != "unavailable" and not health.is_open(location.id)


def _archived_class(db: Session, location: StorageLocation, storage_class: str | None) -> bool:
    provider = _provider(db, location)
    spec = flavors.get(provider.kind, provider.flavor) if provider else None
    return bool(spec and spec.needs_restore(storage_class))


_remote_flag: tuple[float, bool] | None = None
_remote_lock = threading.Lock()
REMOTE_FLAG_TTL_S = 30.0


def remote_enabled(db: Session) -> bool:
    """Whether any enabled non-local location exists (cached per process for 30 s). Local-only servers skip all
    remote work on the strength of this one cheap check."""
    global _remote_flag
    with _remote_lock:
        if _remote_flag is not None and time.monotonic() - _remote_flag[0] < REMOTE_FLAG_TTL_S:
            return _remote_flag[1]
    value = bool(db.scalar(select(exists().where(
        StorageLocation.enabled.is_(True), StorageLocation.provider_id == StorageProvider.id,
        StorageProvider.kind != "local"))))  # fmt: skip
    with _remote_lock:
        _remote_flag = (time.monotonic(), value)
    return value


def invalidate_remote_flag() -> None:
    global _remote_flag
    with _remote_lock:
        _remote_flag = None


# --- copies and availability --------------------------------------------------------------------------------------


def _primary(db: Session, audio: AudioFile) -> Copy:
    root = audio.library_root
    location = root_location(db, root)
    local = not is_remote_root(root)
    path: Path | None = None
    if local:
        try:
            path = safe_join(Path(root.path), audio.relative_path)
        except PathNotAllowed:
            path = None
    return Copy(location=location, key=audio.relative_path, role="primary", local_path=path, size=audio.size_bytes,
                etag=audio.object_etag, version=audio.object_version,
                archived=not local and _archived_class(db, location, location.storage_class), preferred=False,
                healthy=True if local else _healthy(db, location),
                state="present" if audio.status == "present" and (path is not None or not local) else "missing")  # fmt: skip


def _secondary(db: Session, audio: AudioFile) -> list[Copy]:
    rows = db.scalars(select(MediaAssetLocation).where(
        MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
        MediaAssetLocation.state.in_(("present", "archived", "restoring"))))  # fmt: skip
    out: list[Copy] = []
    for row in rows:
        location = db.get(StorageLocation, row.location_id)
        if location is None:
            continue
        local = _is_local(db, location)
        path = None
        if local and location.base_path:
            try:
                path = safe_join(Path(location.base_path), row.object_key)
            except PathNotAllowed:
                continue
        archived = row.state in ("archived", "restoring") or _archived_class(db, location, row.storage_class)
        if (
            row.restore_expires_at is not None
            and row.restore_expires_at > datetime.now(UTC)
            and row.state == "present"
        ):
            archived = False
        out.append(Copy(location=location, key=row.object_key, role=row.role,  # type: ignore[arg-type]
                        local_path=path, size=row.size_bytes, etag=row.etag, version=row.object_version,
                        archived=archived, preferred=row.preferred_for_streaming,
                        healthy=location.enabled and (local or _healthy(db, location)) and row.verify_ok is not False,
                        state="present", copy_id=row.id,
                        playback=bool(location.playback_allowed) and not row.protected))  # fmt: skip
    return out


def copies(
    db: Session,
    audio: AudioFile,
    *,
    purpose: Literal["stream", "read", "verify"] = "read",
    network: Network | None = None,
    authorized: bool = False,
) -> list[Copy]:
    """Every copy of an audio file, best first.

    For ``stream``/``read``: the preferred streaming copy (if healthy), then the cache (ready and fresh), then the
    primary (if healthy and not archived), then other present copies by location priority, then backup copies;
    unhealthy and archived copies go last (readers skip them). ``verify`` lists the primary and the stored copies in
    that order, without the cache.

    Phase 34: ``network`` (where the client is, ``core.network.client_network``) reorders a ``stream`` list by each
    location's routing preference for such clients (:func:`route_by_network`); without it, or with every location at
    "allow" (the default), the order is exactly as above.

    Phase 36: a ``stream`` list leaves out copies playback never picks by itself (:attr:`Copy.playback`: copies on a
    backup-only location and protected Sonara Quality backups) unless ``authorized`` (a Quality manager streaming one
    asset on purpose). Reads for other purposes (analysis, verification, restores) still see them."""
    primary = _primary(db, audio)
    others = _secondary(db, audio)
    if purpose == "verify":
        return [primary, *sorted(others, key=lambda c: (c.location.priority, c.location.name))]
    if purpose == "stream" and not authorized:
        others = [c for c in others if c.playback]
    cached: list[Copy] = []
    if primary.remote:
        path = cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag)
        if path is not None:
            cached.append(Copy(location=primary.location, key=primary.key, role="cache", local_path=path,
                               size=audio.size_bytes, etag=audio.object_etag, version=audio.object_version,
                               archived=False, preferred=False))  # fmt: skip
    preferred = [c for c in others if c.preferred and c.readable]
    rest = [c for c in others if c not in preferred]
    regular = sorted(
        (c for c in rest if c.readable and c.role != "backup"),
        key=lambda c: (c.location.priority, c.location.name),
    )
    backups = sorted(
        (c for c in rest if c.readable and c.role == "backup"),
        key=lambda c: (c.location.priority, c.location.name),
    )
    unreadable = [c for c in rest if not c.readable]
    head = [primary] if primary.readable else []
    tail = [] if primary.readable else [primary]
    ordered = [*preferred, *cached, *head, *regular, *backups, *tail, *unreadable]
    if purpose == "stream" and network is not None:
        return route_by_network(ordered, network)
    return ordered


_ROUTE_RANK = {"prefer": 0, "allow": 1, "avoid": 2}


def route_rank(location: StorageLocation, network: Network) -> int:
    """0 (prefer), 1 (allow) or 2 (avoid): the location's routing preference for clients on ``network``."""
    value = location.route_local if network == "local" else location.route_remote
    return _ROUTE_RANK.get(str(value or "allow"), 1)


def route_by_network(found: list[Copy], network: Network) -> list[Copy]:
    """Readable copies ordered by routing preference (a stable sort: the usual order within each rank), unreadable
    ones last. A cached copy is on this server, whatever its source location prefers, so it ranks as "allow".
    Only the order changes: "avoid" copies still play when nothing else can be read."""
    readable = [c for c in found if c.readable]
    rest = [c for c in found if not c.readable]
    return [
        *sorted(readable, key=lambda c: 1 if c.role == "cache" else route_rank(c.location, network)),
        *rest,
    ]


def _local_exists(path: Path | None) -> bool:
    return path is not None and path.is_file()


def availability(db: Session, audio: AudioFile) -> Availability:
    """``available`` (a copy can be read), ``cached`` (only the local cache can), ``archived`` (only copies that need a
    restore), ``unavailable`` (copies exist but can't be reached now) or ``missing``."""
    found = copies(db, audio, purpose="read")
    readable = [c for c in found if c.readable]
    if readable:
        return (
            "cached"
            if readable[0].role == "cache" and all(c.role == "cache" for c in readable)
            else "available"
        )
    if any(c.archived and c.healthy for c in found):
        return "archived"
    if audio.status == "missing" and not any(c.role != "primary" for c in found):
        return "missing"
    return "unavailable"


def availability_map(db: Session, audio_file_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Availability of many files in one query (track lists). Returns ``{}`` when no remote location is enabled:
    callers then fall back to ``track.available`` (local-only servers pay one cached check, nothing else)."""
    ids = list(dict.fromkeys(audio_file_ids))
    if not ids or not remote_enabled(db):
        return {}
    copy_loc = StorageLocation.__table__.alias("copy_loc")
    present_copy = (
        select(func.count()).select_from(MediaAssetLocation)
        .join(copy_loc, copy_loc.c.id == MediaAssetLocation.location_id)
        .where(MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == AudioFile.id,
               MediaAssetLocation.state == "present", MediaAssetLocation.verify_ok.is_not(False),
               copy_loc.c.enabled.is_(True), copy_loc.c.health_status != "unavailable",
               # Phase 36: copies playback never picks by itself don't make a track playable
               copy_loc.c.playback_allowed.is_(True), MediaAssetLocation.protected.is_(False))
        .correlate(AudioFile).scalar_subquery()
    )  # fmt: skip
    archived_copy = (
        select(func.count()).select_from(MediaAssetLocation)
        .where(MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == AudioFile.id,
               MediaAssetLocation.state.in_(("archived", "restoring")))
        .correlate(AudioFile).scalar_subquery()
    )  # fmt: skip
    # A ready cache entry of the current version (the stream builder): such a file still plays during an outage.
    cached_copy = (
        select(func.count()).select_from(CacheEntry)
        .where(CacheEntry.asset_type == "audio", CacheEntry.asset_id == AudioFile.id, CacheEntry.state == "ready",
               or_(CacheEntry.expires_at.is_(None), CacheEntry.expires_at > func.now()),
               or_(CacheEntry.source_etag.is_(None), AudioFile.object_etag.is_(None),
                   CacheEntry.source_etag == AudioFile.object_etag))
        .correlate(AudioFile).scalar_subquery()
    )  # fmt: skip
    rows = db.execute(
        select(AudioFile.id, AudioFile.status, LibraryRoot.path, StorageLocation.id, StorageLocation.enabled,
               StorageLocation.health_status, present_copy, archived_copy, cached_copy)
        .join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
        .join(StorageLocation, StorageLocation.id == LibraryRoot.storage_location_id)
        .where(AudioFile.id.in_(ids))
    ).all()  # fmt: skip
    open_cache: dict[uuid.UUID, bool] = {}
    out: dict[uuid.UUID, str] = {}
    for file_id, status, root_path, loc_id, enabled, health_status, n_copies, n_archived, n_cached in rows:
        remote = str(root_path).startswith(REMOTE_ROOT_PREFIX)
        if remote:
            if loc_id not in open_cache:
                open_cache[loc_id] = health.is_open(loc_id)
            primary_ok = (
                enabled and health_status != "unavailable" and not open_cache[loc_id] and status == "present"
            )
        else:
            primary_ok = status == "present"
        if primary_ok or n_copies:
            out[file_id] = "available"
        elif remote and n_cached:
            out[file_id] = "cached"
        elif n_archived:
            out[file_id] = "archived"
        elif status == "missing":
            out[file_id] = "missing"
        else:
            out[file_id] = "unavailable"
    return out


def _reason(found: list[Copy], audio: AudioFile) -> str:
    if any(c.archived and c.healthy for c in found):
        return "archived"
    if audio.status == "missing" and not any(c.role != "primary" for c in found):
        return "missing"
    return "unavailable"


# --- reading ------------------------------------------------------------------------------------------------------


def _staging_used(directory: Path) -> int:
    total = 0
    if not directory.is_dir():
        return 0
    for dirpath, _dirs, files in os.walk(directory):
        for name in files:
            with contextlib.suppress(OSError):
                total += (Path(dirpath) / name).stat().st_size
    return total


def _staging_name(key: str) -> str:
    return sanitize_component(PurePosixPath(key).name, fallback="audio")


@contextmanager
def local_file(
    db: Session, audio: AudioFile, *, purpose: str, allow_fetch: bool = True, max_bytes: int | None = None
) -> Iterator[Path]:
    """A local path to the audio's bytes for as long as the ``with`` block runs.

    A local primary (or local copy) is used in place; a cached copy is used from the cache; otherwise the file is
    downloaded into ``data_dir/cache/staging`` (bounded by ``storage.staging_max_gb``), or into the cache when the
    location's cache policy says so, and removed afterwards. Background purposes (analysis, fingerprints,
    recognition, prefetch) honour the location's ``fetch_for_analysis``, the daily fetch budget, a cost or traffic
    restriction on background work (``costs.background_allowed``) and the background transfer manager (its pauses,
    windows and bandwidth limits for the purpose's kind, ``background.PURPOSE_KINDS``). Raises
    :class:`MediaUnavailable` when nothing works."""
    found = copies(db, audio, purpose="read")
    for c in found:
        if c.local_path is not None and c.readable and _local_exists(c.local_path):
            if c.role == "cache":
                cache.record_access(db, "audio", audio.id)
            yield c.local_path
            return
    remote = [c for c in found if c.remote and c.readable]
    if not remote or not allow_fetch:
        raise MediaUnavailable(_reason(found, audio) if not remote else "unavailable")
    settings = config.settings(db)
    is_background = purpose in BACKGROUND_PURPOSES
    kind = background.PURPOSE_KINDS.get(purpose) if is_background else None
    waiting = background.blocked_reason(db, kind) if kind is not None else None
    if waiting is not None:
        detail = waiting.removeprefix(background.WAIT_PREFIX)
        raise MediaUnavailable("budget", detail[:1].upper() + detail[1:])
    reason, message = "unavailable", None
    for c in remote:
        location = c.location
        size = int(c.size or audio.size_bytes or 0)
        if is_background and purpose in ANALYSIS_PURPOSES and not location.fetch_for_analysis:
            reason, message = "budget", f"“{location.name}” doesn't allow downloads for analysis."
            continue
        if is_background and not costs.background_allowed(db, location):
            # a cost or traffic threshold paused background work on this location (never playback)
            reason, message = "budget", (location.restricted_reason
                                         or f"Background downloads from “{location.name}” are paused.")  # fmt: skip
            continue
        if max_bytes is not None and size > max_bytes:
            raise MediaUnavailable("budget", "This file is larger than this task downloads.")
        budget = settings.background_fetch_daily_gb * 1024**3
        if is_background and budget and usage.fetched_today(location.id) + size > budget:
            reason, message = (
                "budget",
                f"Today's background download limit for “{location.name}” was reached.",
            )
            continue
        if cache.wants_cache(db, location):
            with background.transfer(kind):
                entry = cache.ensure(db, audio, reason=purpose, wait=True)
            if entry is not None and entry.state == "ready":
                path = config.cache_dir() / entry.relative_path
                if path.is_file():
                    yield path
                    return
        staging = config.staging_dir()
        if _staging_used(staging) + size > settings.staging_max_gb * 1024**3:
            raise MediaUnavailable(
                "budget", "The staging folder for remote files is full; try again shortly."
            )
        workdir = staging / uuid.uuid4().hex
        workdir.mkdir(parents=True, exist_ok=True)
        target = workdir / _staging_name(c.key)
        try:
            with background.transfer(kind):
                objects.get_to_file(db, location, c.key, target, foreground=not is_background)
        except ObjectArchived:
            shutil.rmtree(workdir, ignore_errors=True)
            reason, message = "archived", None
            continue
        except StorageError as exc:
            shutil.rmtree(workdir, ignore_errors=True)
            logger.info("remote copy couldn't be downloaded",
                        extra={"audio_file_id": str(audio.id), "location_id": str(location.id), "error": exc.code})  # fmt: skip
            continue
        if is_background:
            usage.add_fetched(location.id, size)
        try:
            yield target
        finally:
            if target.exists() and cache.wants_cache(db, location):
                with contextlib.suppress(Exception):
                    cache.adopt(db, audio, target, reason=purpose)  # moves the file into the cache when kept
            shutil.rmtree(workdir, ignore_errors=True)  # the staged file (unless adopted) and its folder
        return
    raise MediaUnavailable(reason, message)


def lead_purpose(purposes: Sequence[str]) -> str:
    """The purpose whose rules a combined pass follows: the first analysis purpose (the strictest: the location's
    ``fetch_for_analysis`` applies), else the first background one, else the first."""
    if not purposes:
        raise ValueError("a pass needs at least one purpose")
    for group in (ANALYSIS_PURPOSES, BACKGROUND_PURPOSES):
        for purpose in purposes:
            if purpose in group:
                return purpose
    return purposes[0]


@contextmanager
def pass_for(
    db: Session,
    audio: AudioFile,
    purposes: Sequence[str],
    *,
    allow_fetch: bool = True,
    max_bytes: int | None = None,
) -> Iterator[Path]:
    """One local copy of the audio's bytes for a pass that serves several purposes (Phase 36, QM8): Sonara Quality's
    analysis, integrity verification and spectrogram, fingerprinting… read the same staged file instead of
    downloading a remote file once per analyzer. The rules of :func:`lead_purpose` apply (``fetch_for_analysis``, the
    daily fetch budget, cost restrictions and the background transfer manager's windows for an analysis pass), and
    the copy is removed (or adopted by the cache) when the block ends, exactly as with :func:`local_file`. A local
    file is used in place. Raises :class:`MediaUnavailable` (``budget`` when a limit says wait; never a sign of
    corruption)."""
    with local_file(
        db, audio, purpose=lead_purpose(purposes), allow_fetch=allow_fetch, max_bytes=max_bytes
    ) as path:
        yield path


def open_reader(db: Session, audio: AudioFile) -> BinaryIO:
    """A seekable binary file object over the first readable copy: an open file for local copies, a
    :class:`RangeReader` (ranged reads, a few blocks at a time) for remote ones. The caller closes it."""
    from sonara.services.storage.rangeio import RangeReader

    found = copies(db, audio, purpose="read")
    for c in found:
        if c.local_path is not None and c.readable and _local_exists(c.local_path):
            return c.local_path.open("rb")
    for c in found:
        if c.remote and c.readable:
            adapter = registry.adapter_for(db, c.location, foreground=True)
            reader = RangeReader(adapter, c.key, size=c.size if c.size else None)
            return io.BufferedReader(reader, buffer_size=reader.block_size)
    raise MediaUnavailable(_reason(found, audio))


# --- writing ------------------------------------------------------------------------------------------------------


def _utc(ts: float) -> datetime:
    return datetime.fromtimestamp(int(ts), UTC)


def _numbered(relative: str, counter: int) -> str:
    stem, dot, ext = relative.rpartition(".")
    if not dot or "/" in ext:
        return f"{relative} ({counter})"
    return f"{stem} ({counter}){dot}{ext}"


def _place_local(source: Path, target: Path, *, move: bool) -> None:
    """Move or copy into a local library without ever exposing a partial file at the final path."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if move:
        try:
            os.replace(source, target)  # same filesystem: atomic
            return
        except OSError:
            pass
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.partial")
    try:
        shutil.copy2(source, temp)
        with open(temp, "r+b") as fh:  # Windows can only fsync handles opened for writing
            os.fsync(fh.fileno())
        os.replace(temp, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
    if move:
        source.unlink(missing_ok=True)


def store_new(
    db: Session,
    root: LibraryRoot,
    relative: str,
    source: Path,
    *,
    move: bool,
    content_type: str | None = None,
    sha256: bytes | None = None,
) -> StoredObject:
    """Put a new file into a library root under ``relative`` (made unique with " (2)", " (3)"… when taken).

    Local roots behave as before (atomic move or copy, fsync). Remote roots upload, verify, and delete the source only
    when ``move`` and the upload verified. Read-only roots and full locations are refused."""
    if root.read_only:
        raise ReadOnlyLocation(f"The library “{root.name}” is read-only.")
    validate_key(relative.replace("\\", "/"))
    relative = relative.replace("\\", "/")
    if not is_remote_root(root):
        from sonara.services.library.organize import unique_path

        base = Path(root.path)
        rel = unique_path(base, relative)
        target = safe_join(base, rel)
        _place_local(source, target, move=move)
        st = target.stat()
        return StoredObject(relative_path=rel, size=st.st_size, mtime=_utc(st.st_mtime), etag=None, version=None,
                            sha256=sha256)  # fmt: skip
    location = root_location(db, root)
    if location.mode == "read_only":
        raise ReadOnlyLocation(f"The location “{location.name}” is read-only.", location_id=location.id)
    if not location.enabled:
        raise ProviderUnavailable(f"The location “{location.name}” is disabled.", location_id=location.id)
    adapter = registry.adapter_for(db, location)
    digest = sha256 or objects.sha256_file(source)
    candidate, counter = relative, 2
    for _ in range(100):
        try:
            adapter.head(candidate)
        except ObjectNotFound:
            try:
                result = objects.put_file(db, location, candidate, source, content_type=content_type, sha256=digest,
                                          if_none_match=True, adapter=adapter)  # fmt: skip
            except PreconditionFailed:
                pass  # someone took the name meanwhile: try the next one
            else:
                if move:
                    source.unlink(missing_ok=True)
                return StoredObject(relative_path=candidate, size=result.info.size, mtime=result.info.last_modified,
                                    etag=result.info.etag, version=result.info.version, sha256=result.sha256)  # fmt: skip
        candidate = _numbered(relative, counter)
        counter += 1
    raise PreconditionFailed("No free name was found for this file.", location_id=location.id)


def sidecar_key(audio: AudioFile, suffix: str) -> str:
    return str(PurePosixPath(audio.relative_path).with_suffix(suffix))


def write_sidecar(db: Session, audio: AudioFile, suffix: str, data: bytes) -> bool:
    """Write ``<audio name><suffix>`` (e.g. ``.lrc``) next to the audio. Managed, writable roots only; never
    overwrites an existing file. Returns whether it was written."""
    root = audio.library_root
    if not root.managed or root.read_only:
        return False
    key = sidecar_key(audio, suffix)
    if not is_remote_root(root):
        try:
            target = safe_join(Path(root.path), key)
            fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            return False
        except (PathNotAllowed, OSError) as exc:
            logger.info("sidecar not written", extra={"audio_file_id": str(audio.id), "reason": str(exc)})
            return False
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        except OSError:
            target.unlink(missing_ok=True)
            return False
        return True
    location = root_location(db, root)
    if location.mode == "read_only" or not location.enabled:
        return False
    try:
        registry.adapter_for(db, location).write_stream(key, [data], size=len(data), if_none_match=True)
    except PreconditionFailed:
        return False
    except StorageError as exc:
        logger.info("sidecar not written", extra={"audio_file_id": str(audio.id), "reason": exc.code})
        return False
    return True


# --- Phase 31, scan builder: remote libraries ----------------------------------------------------------------------
#
# Functions the scanner, the Inbox, acquisitions, organize/relocate, duplicates and compilations use for files in
# remote libraries. Folder libraries keep their old code paths; these only add the remote side.


def scan_adapter(db: Session, location: StorageLocation) -> registry.InstrumentedAdapter:
    """The adapter background scans and imports use: rate limited to the location's ``requests_per_second``, or the
    ``storage.default_scan_rps`` setting when the location has none, and to its ``max_concurrency``. Requests count
    towards usage like every other call."""
    rps = location.requests_per_second or config.settings(db).default_scan_rps or None
    return registry.InstrumentedAdapter(registry.raw_adapter(db, location), location_id=location.id,
                                        requests_per_second=rps, max_concurrency=location.max_concurrency,
                                        foreground=False, policy=health.policy(db),
                                        transfer_limits=background.limits(db))  # fmt: skip


def local_root_path(root: LibraryRoot) -> Path | None:
    """A folder library's folder; None for a remote library."""
    return None if is_remote_root(root) else Path(root.path)


def remote_location_of(db: Session, root: LibraryRoot) -> StorageLocation | None:
    """The location of a remote library; None for a folder library."""
    return root_location(db, root) if is_remote_root(root) else None


def object_info(db: Session, root: LibraryRoot, relative: str) -> ObjectInfo | None:
    """The details of ``relative`` in a remote library (None when there's no such object). Provider errors other than
    "not found" are raised: a failed request never means "missing"."""
    location = root_location(db, root)
    try:
        return registry.adapter_for(db, location).head(validate_key(relative))
    except ObjectNotFound:
        return None


def free_bytes(db: Session, root: LibraryRoot) -> int | None:
    """Room left in a library: free disk space for a folder, what's left of the quota for a remote library (None:
    no quota, or unknown)."""
    if not is_remote_root(root):
        try:
            return shutil.disk_usage(root.path).free
        except OSError:
            return None
    location = root_location(db, root)
    if not location.quota_bytes:
        return None
    return max(0, int(location.quota_bytes) - int(location.used_bytes or 0))


def check_writable(db: Session, root: LibraryRoot, *, size: int | None = None) -> StorageLocation:
    """Refuse writing (``size`` bytes) into a remote library that is read-only, disabled, unreachable or full;
    returns its location."""
    location = root_location(db, root)
    if root.read_only or location.mode == "read_only":
        raise ReadOnlyLocation(f"The library “{root.name}” is read-only.", location_id=location.id)
    if not location.enabled:
        raise ProviderUnavailable(f"The location “{location.name}” is disabled.", location_id=location.id)
    health.check(location.id)
    if size is not None:
        objects.check_quota(db, location, size)
    return location


def fetch_to(db: Session, audio: AudioFile, target: Path) -> tuple[ObjectInfo, bytes]:
    """Download a remote library file's primary object to ``target`` (atomically); returns its details and the
    SHA-256 of what arrived."""
    location = root_location(db, audio.library_root)
    return objects.get_to_file(db, location, audio.relative_path, target)


def _free_key(adapter: StorageAdapter, db: Session, root: LibraryRoot, relative: str, *,
              exclude: uuid.UUID | None = None) -> str:  # fmt: skip
    """``relative``, or ``name (2).ext``… when an object or a catalog row already uses it."""
    candidate, counter = relative, 2
    for _ in range(100):
        conditions = [AudioFile.library_root_id == root.id, AudioFile.relative_path == candidate]
        if exclude is not None:
            conditions.append(AudioFile.id != exclude)
        if db.scalar(select(AudioFile.id).where(*conditions).limit(1)) is None:
            try:
                adapter.head(candidate)
            except ObjectNotFound:
                return candidate
        candidate = _numbered(relative, counter)
        counter += 1
    raise PreconditionFailed("No free name was found for this file.", location_id=adapter.location_id)


def unique_key(db: Session, root: LibraryRoot, relative: str) -> str:
    """A free key in a remote library: ``relative``, or ``name (2).ext``… when an object or a catalog row uses it."""
    return _free_key(registry.adapter_for(db, root_location(db, root)), db, root, validate_key(relative))


def _remember_leftover(
    db: Session, audio: AudioFile, location: StorageLocation, key: str, size: int | None
) -> None:
    """An old object that couldn't be deleted after a move: record it as a copy of the file, so scans recognise it
    and never catalog it as a second file."""
    have = db.scalar(select(MediaAssetLocation.id).where(
        MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
        MediaAssetLocation.location_id == location.id))  # fmt: skip
    if have is not None:
        return
    db.add(MediaAssetLocation(asset_type="audio", asset_id=audio.id, location_id=location.id, object_key=key,
                              role="secondary", state="present", size_bytes=size, last_seen_at=datetime.now(UTC)))  # fmt: skip
    db.flush()


def _move_sidecars(adapter: StorageAdapter, old_key: str, new_key: str) -> None:
    for suffix in (".lrc", ".LRC"):
        old = str(PurePosixPath(old_key).with_suffix(suffix))
        new = str(PurePosixPath(new_key).with_suffix(suffix))
        try:
            found = adapter.head(old)
        except StorageError:
            continue
        try:
            adapter.head(new)
            continue  # never overwrite a sidecar at the destination
        except ObjectNotFound:
            pass
        except StorageError:
            continue
        try:
            if adapter.supports(Capability.SERVER_SIDE_COPY):
                adapter.copy(old, new)
            else:
                data = adapter.read_range(old, 0, max(0, found.size - 1)) if found.size else b""
                adapter.write_stream(new, [data], size=len(data), if_none_match=True)
            if adapter.head(new).size == found.size:
                adapter.delete(old)
        except StorageError as exc:  # the lyrics are in the catalog too; the sidecar is a convenience copy
            logger.info("sidecar not moved", extra={"key": new, "reason": exc.code})


def move_within(db: Session, audio: AudioFile, new_relative: str) -> str:
    """Move an audio file to ``new_relative`` inside its own library (organize). Managed, writable libraries only.
    Returns the relative path used (``name (2).ext``… when the name is taken). The row keeps its id, so playlists,
    likes and history stay attached.

    * Folder library: a rename on the same filesystem, otherwise a copy verified before the original is removed
      (the Inbox's transfer), exactly as organizing always worked.
    * Remote library: a server-side copy (streamed through Sonara when the provider can't copy), verified, then the
      reference switches to the new key, then the old object is deleted (a move the person asked for, inside a
      managed library). If that delete fails, the old object is recorded as a copy of the file, so a scan never
      catalogs it twice.

    A ``.lrc`` sidecar moves with the file; one already at the destination is never overwritten. The caller commits;
    the row is flushed before the old file or object goes, so a database problem stops first."""
    root = audio.library_root
    if root.read_only or not root.managed:
        raise ReadOnlyLocation(f"The library “{root.name}” isn't a managed, writable library.")
    new_relative = validate_key(new_relative.replace("\\", "/"))
    if new_relative == audio.relative_path:
        return new_relative
    if not is_remote_root(root):
        from sonara.services.inbox import fileops
        from sonara.services.library.organize import unique_path

        base = Path(root.path)
        source = safe_join(base, audio.relative_path)
        relative = unique_path(Path(os.path.realpath(base)), new_relative)
        target = safe_join(base, relative)
        audio.relative_path = relative
        db.flush()
        fileops.transfer(source, target, "move", expected=audio.content_hash)
        sidecar = source.with_suffix(".lrc")
        if sidecar.is_file() and not target.with_suffix(".lrc").exists():
            with contextlib.suppress(OSError, fileops.TransferError):
                fileops.transfer(sidecar, target.with_suffix(".lrc"), "move")
        return relative
    location = check_writable(db, root)
    adapter = registry.adapter_for(db, location)
    old_key, size = audio.relative_path, audio.size_bytes
    new_key = _free_key(adapter, db, root, new_relative, exclude=audio.id)
    result = objects.copy(
        db, location, old_key, location, new_key, sha256=audio.content_hash, if_none_match=True
    )
    audio.relative_path = new_key
    audio.object_etag, audio.object_version = result.info.etag, result.info.version
    audio.mtime = result.info.last_modified.replace(microsecond=0)
    if result.sha256 is not None:
        audio.content_hash = result.sha256
    db.flush()
    cache.invalidate(db, "audio", audio.id)
    try:
        objects.delete(db, location, old_key, actor=None, reason="organize", size=size)
    except StorageError as exc:
        logger.warning("old object not deleted after a move",
                       extra={"audio_file_id": str(audio.id), "location_id": str(location.id), "error": exc.code})  # fmt: skip
        _remember_leftover(db, audio, location, old_key, size)
    _move_sidecars(adapter, old_key, new_key)
    return new_key


def rewrite_file[T](db: Session, audio: AudioFile, edit: Callable[[Path], T]) -> T:
    """Change a library file's bytes (tag writing) and keep the row in step. Returns what ``edit`` returns.

    * Folder library: ``edit`` gets the file itself; size and modification time are read again afterwards.
    * Remote library (managed and writable only): the object is downloaded to staging and edited there; the result is
      uploaded under a temporary key and verified, then copied over the original (an atomic replace on S3), so a
      failed upload never damages the original. Size, modification time and ETag are updated and the cached copy
      dropped.

    Sonara Vault keeps the current bytes first (``library.rewrite_tags``, best effort by default)."""
    from sonara.services.vault import protection

    root = audio.library_root
    operation = protection.guard(db, "library.rewrite_tags", actor_id=None, origin=protection.current_origin(),
                                 media=[protection.audio_media(db, audio)],
                                 summary="Writing tags into an audio file")  # fmt: skip
    if not is_remote_root(root):
        path = safe_join(Path(root.path), audio.relative_path)
        out = edit(path)
        st = path.stat()
        changed = st.st_size != audio.size_bytes or _utc(st.st_mtime) != audio.mtime
        if changed:
            audio.content_hash = None
        audio.size_bytes, audio.mtime = st.st_size, _utc(st.st_mtime)
        if changed:
            audio.media_version = media_key.computed_version(audio)  # new bytes: a new media key (Phase 36)
        protection.finish(db, operation.id, status="completed")
        return out
    if root.read_only or not root.managed:
        raise ReadOnlyLocation(f"The library “{root.name}” isn't a managed, writable library: Sonara doesn't change "
                               "its files.")  # fmt: skip
    location = check_writable(db, root)
    adapter = registry.adapter_for(db, location)
    workdir = config.staging_dir() / uuid.uuid4().hex
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        target = workdir / _staging_name(audio.relative_path)
        objects.get_to_file(db, location, audio.relative_path, target, adapter=adapter)
        out = edit(target)
        digest = objects.sha256_file(target)
        size = target.stat().st_size
        readback = config.settings(db).verify_by_readback
        parent = str(PurePosixPath(audio.relative_path).parent)
        temp_key = f"{'' if parent == '.' else parent + '/'}.sonara-{uuid.uuid4().hex}.partial"
        info = adapter.write_file(temp_key, target, sha256=digest, if_none_match=True)
        try:
            objects.verify(adapter, temp_key, size=size, sha256=digest, info=info, readback=readback)
            if adapter.supports(Capability.SERVER_SIDE_COPY):
                info = adapter.copy(temp_key, audio.relative_path)
                objects.verify(adapter, audio.relative_path, size=size, sha256=digest, info=info, readback=readback,
                               uploaded=False)  # fmt: skip
            else:
                info = adapter.write_file(audio.relative_path, target, sha256=digest)
                objects.verify(
                    adapter, audio.relative_path, size=size, sha256=digest, info=info, readback=readback
                )
        finally:
            with contextlib.suppress(StorageError):
                adapter.delete(temp_key)
        final = adapter.head(audio.relative_path)
        audio.size_bytes, audio.mtime = final.size, final.last_modified.replace(microsecond=0)
        audio.object_etag, audio.object_version = final.etag, final.version
        audio.content_hash = digest
        audio.media_version = media_key.computed_version(audio)  # new bytes: a new media key (Phase 36)
        db.flush()
        cache.invalidate(db, "audio", audio.id)
        protection.finish(db, operation.id, status="completed")
        return out
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --- streaming (stream builder, contract §11) ---------------------------------------------------------------------
#
# Remote copies stream either **direct** (a 307 to a short-lived link to the object, made only after the caller's
# permissions were checked) or **proxied** (through the API with range support, :mod:`storage.proxy`). Local copies
# and cache hits are sent as files, exactly as before. Copies are tried in ``copies(purpose="stream")`` order: a copy
# whose provider is down, whose object is archived or gone, is skipped for the next one.

MIN_URL_EXPIRY_S, MAX_URL_EXPIRY_S = 30, 604800
Delivery = Literal["local", "cached", "proxied", "direct", "gateway"]


@dataclass(frozen=True)
class PresignedLink:
    url: str
    expires_at: datetime
    location: StorageLocation


def media_type_of(audio: AudioFile) -> str:
    from sonara.services.library.streaming import media_type

    return media_type(audio)


def url_expiry(location: StorageLocation) -> int:
    return max(MIN_URL_EXPIRY_S, min(int(location.url_expiry_s or 300), MAX_URL_EXPIRY_S))


def require_stream(user: Any) -> None:
    """Temporary links are made only for people allowed to stream (checked again here, whatever the caller did)."""
    if user is None or not user.has_permission("library.stream"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["library.stream"]})


def direct_mode(location: StorageLocation, *, playable: bool) -> bool:
    """Whether the location's streaming mode sends clients to the object itself: ``direct`` always, ``auto`` when
    the client can play the original."""
    return location.streaming_mode == "direct" or (location.streaming_mode == "auto" and playable)


def _playable(audio: AudioFile, formats: Collection[str] | None) -> bool:
    from sonara.services.library.streaming import BROWSER_PLAYABLE

    return audio.codec in (formats if formats is not None else BROWSER_PLAYABLE)


def gateway_allowed(copy: Copy) -> bool:
    """Whether a remote copy streams through its location's cloud gateway (the caller has ruled out transcoding
    and ``proxy=1``). Reads the location row only."""
    from sonara.services.storage import gateway

    return copy.remote and copy.readable and gateway.streams_through(copy.location)


def direct_allowed(
    db: Session,
    copy: Copy,
    audio: AudioFile,
    *,
    formats: Collection[str] | None = None,
    capabilities: Collection[str] | None = None,
) -> bool:
    """Whether a remote copy streams direct (the caller has already ruled out transcoding and ``proxy=1``). Reads the
    database only: the location's mode and whether it can make temporary links."""
    if (
        not copy.remote
        or not copy.readable
        or not direct_mode(copy.location, playable=_playable(audio, formats))
    ):
        return False
    caps = capabilities if capabilities is not None else registry.capabilities_for(db, copy.location)
    return "presigned_urls" in {str(c) for c in caps}


def stream_object(
    db: Session,
    location: StorageLocation,
    key: str,
    request: Any,
    *,
    user: Any,
    media_type: str,
    size: int | None = None,
    etag: str | None = None,
    last_modified: datetime | None = None,
    allow_direct: bool = True,
    playable: bool = True,
    headers: dict[str, str] | None = None,
    meter: Any = None,
    guard: Any = None,
    copy: Copy | None = None,
    entity_tag: str | None = None,
) -> Any:
    """One remote object as a response: a ``307`` to a temporary link when the location streams direct (GET only;
    ``allow_direct`` False for ``proxy=1``), a ``307`` to its cloud gateway with a playback token when it streams
    through one (Phase 34), otherwise proxied with ranges. Raises :class:`StorageError` when the object can't be
    read, before anything is sent. With a ``meter`` (``metering.Meter``), a signed link records its estimated
    transfer and a proxied stream the bytes that reached the client.

    Phase 34: ``guard`` (``storage.enforce.Guard``) authorizes it first: no link when the account or a nearly used up
    allowance must stream through Sonara, the link rate limit and an estimate before a link, a bounded reservation
    for a proxied stream. ``entity_tag``: the proxied response's ETag (the media key)."""
    from starlette.responses import RedirectResponse

    from sonara.services.storage import enforce, gateway, proxy

    if allow_direct and request.method == "GET" and gateway.streams_through(location):
        return gateway.redirect(db, location, key, request, user=user, media_type=media_type, size=size)
    adapter = registry.adapter_for(db, location, foreground=True)
    if (
        allow_direct
        and request.method == "GET"
        and direct_mode(location, playable=playable)
        and adapter.supports("presigned_urls")
        and (guard is None or guard.direct_ok(location, copy))
    ):
        require_stream(user)
        expires = url_expiry(location)
        if guard is not None:
            guard.on_direct(location, key=key, size=size, expires_s=expires, copy=copy)
        url = adapter.presign(key, expires_s=expires, content_type=media_type)
        if meter is not None:
            meter.direct(location.id, size=size, range_header=request.headers.get("range"))
        return RedirectResponse(url, status_code=307, headers={"Cache-Control": "no-store"})
    on_done = meter.served(location.id, "proxied") if meter is not None and request.method == "GET" else None
    budget = guard.budget(location, "proxied", copy=copy) if guard is not None else None
    options = enforce.proxy_options(db) if guard is not None else {}
    return proxy.respond(adapter, key, request, size=size, etag=etag, last_modified=last_modified,
                         media_type=media_type, headers=headers, on_done=on_done, budget=budget,
                         entity_tag=entity_tag, **options)  # fmt: skip


def _restore_info(db: Session, found: list[Copy]) -> dict[str, Any] | None:
    for c in found:
        if not c.archived or c.copy_id is None:
            continue
        row = db.get(MediaAssetLocation, c.copy_id)
        if row is not None and (row.state == "restoring" or row.restore_requested_at is not None):
            expires = row.restore_expires_at.isoformat() if row.restore_expires_at else None
            return {"in_progress": row.state == "restoring", "expires_at": expires}
    return None


def nothing_readable(
    db: Session, audio: AudioFile, found: list[Copy], *, reason: str | None = None
) -> MediaUnavailable:
    """The error for a file none of whose copies can be read now (503, or 409 with restore details if archived)."""
    why = reason or _reason(found, audio)
    return MediaUnavailable(why, restore=_restore_info(db, found) if why == "archived" else None)


def stream_response(
    db: Session,
    audio: AudioFile,
    request: Any,
    *,
    user: Any,
    formats: Collection[str] | None = None,
    allow_direct: bool = True,
    headers: dict[str, str] | None = None,
    found: list[Copy] | None = None,
    meter: Any = None,
    guard: Any = None,
    entity_tag: str | None = None,
) -> Any:
    """The audio file's original bytes as a response (no transcoding): the first readable copy wins. Local copies and
    cache hits are files; remote copies stream direct or proxied (:func:`stream_object`), failing over to the next
    copy when their provider is down or the object is archived or gone. Raises :class:`MediaUnavailable` when no
    copy can be read. ``meter`` (``metering.Meter``) records what was delivered and how; ``guard`` (Phase 34)
    skips copies it didn't authorize and counts what's sent."""
    from sonara.services.storage import metering

    found = found if found is not None else copies(db, audio, purpose="stream")
    media_type = media_type_of(audio)
    base = {"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes", **(headers or {})}
    playable = _playable(audio, formats)
    reason: str | None = None
    for c in found:
        if not c.readable or (guard is not None and not guard.admits(c)):
            continue
        if c.local_path is not None:
            if _local_exists(c.local_path):
                delivery = "cached" if c.role == "cache" else "local"
                response = metering.file_response(c.local_path, meter=meter, location_id=c.location.id,
                                                  delivery=delivery, media_type=media_type, headers=base,
                                                  content_disposition_type="inline")  # fmt: skip
                if guard is None:
                    return response
                return guard.serve_file(response, c.location, delivery, cloud=False, copy=c)
            continue
        try:
            return stream_object(db, c.location, c.key, request, user=user, media_type=media_type, size=c.size,
                                 etag=c.etag, last_modified=audio.mtime if c.role == "primary" else None,
                                 allow_direct=allow_direct, playable=playable, headers=base, meter=meter,
                                 guard=guard, copy=c, entity_tag=entity_tag)  # fmt: skip
        except ObjectArchived:
            reason = "archived"
        except StorageError as exc:
            logger.info("copy not streamed; trying the next one",
                        extra={"audio_file_id": str(audio.id), "location_id": str(c.location.id), "error": exc.code})  # fmt: skip
    raise nothing_readable(db, audio, found, reason=reason)


def presigned_url(
    db: Session, audio: AudioFile, *, user: Any, formats: Collection[str] | None = None
) -> PresignedLink | None:
    """The temporary link direct streaming would send ``user`` to, or None when the file doesn't stream direct (a
    local or cached copy comes first, the location is proxied, or it can't make links). Checks ``library.stream``
    before anything is signed."""
    require_stream(user)
    for c in copies(db, audio, purpose="stream"):
        if not c.readable:
            continue
        if c.local_path is not None:
            if _local_exists(c.local_path):
                return None
            continue
        if not direct_allowed(db, c, audio, formats=formats):
            return None
        expires = url_expiry(c.location)
        url = registry.adapter_for(db, c.location, foreground=True).presign(
            c.key, expires_s=expires, content_type=media_type_of(audio)
        )
        return PresignedLink(
            url=url, expires_at=datetime.now(UTC) + timedelta(seconds=expires), location=c.location
        )
    return None


DIRECT_CHECK_KEY = ".sonara-test/direct-check.wav"


def silent_wav(seconds: float = 0.5, rate: int = 22050) -> bytes:
    """A short silent WAV (mono, 16-bit), made in memory: every browser plays it."""
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


def direct_check(db: Session, location: StorageLocation) -> PresignedLink:
    """A temporary link to a short silent WAV on ``location`` (uploaded once as :data:`DIRECT_CHECK_KEY`), for the
    browser to try direct playback: the page's CSP and the bucket's CORS together, as the player would meet them."""
    from sonara.services.storage.base import NotSupported

    adapter = registry.adapter_for(db, location, foreground=True)
    if not adapter.supports("presigned_urls"):
        raise NotSupported("This location can't make temporary links, so it can only stream through Sonara.",
                           location_id=location.id)  # fmt: skip
    try:
        adapter.head(DIRECT_CHECK_KEY)
    except ObjectNotFound:
        if location.mode == "read_only":
            raise ReadOnlyLocation("The location is read-only, so Sonara can't upload the test file. Upload any "
                                   f"short WAV as “{DIRECT_CHECK_KEY}” in it and try again.",
                                   location_id=location.id) from None  # fmt: skip
        data = silent_wav()
        with contextlib.suppress(PreconditionFailed):  # uploaded meanwhile by another check
            adapter.write_stream(DIRECT_CHECK_KEY, [data], size=len(data), content_type="audio/wav")
    expires = url_expiry(location)
    url = adapter.presign(DIRECT_CHECK_KEY, expires_s=expires, content_type="audio/wav")
    return PresignedLink(
        url=url, expires_at=datetime.now(UTC) + timedelta(seconds=expires), location=location
    )


@contextmanager
def staged_object(
    db: Session, location: StorageLocation, key: str, *, size: int | None = None, foreground: bool = False
) -> Iterator[Path]:
    """One object of ``location`` downloaded into the staging folder for the ``with`` block (media other than audio
    files that FFmpeg needs locally, such as videos), then removed. Bounded by ``storage.staging_max_gb``; raises
    :class:`MediaUnavailable` when it can't be downloaded."""
    staging = config.staging_dir()
    if _staging_used(staging) + int(size or 0) > config.settings(db).staging_max_gb * 1024**3:
        raise MediaUnavailable("budget", "The staging folder for remote files is full; try again shortly.")
    workdir = staging / uuid.uuid4().hex
    workdir.mkdir(parents=True, exist_ok=True)
    target = workdir / _staging_name(key)
    try:
        try:
            objects.get_to_file(db, location, key, target, foreground=foreground)
        except ObjectArchived as exc:
            raise MediaUnavailable("archived") from exc
        except ObjectNotFound as exc:
            raise MediaUnavailable("missing", "The file is missing from its storage location.") from exc
        except StorageError as exc:
            raise MediaUnavailable("unavailable") from exc
        yield target
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def delete_primary(db: Session, audio: AudioFile, *, actor: User | None = None, reason: str) -> None:
    """Delete a remote library file's object because a person explicitly asked for it (a duplicate merge that removes
    files, a compilation's "remove the original", undoing an Inbox import). Audited; refused for read-only
    libraries."""
    root = audio.library_root
    if root.read_only:
        raise ReadOnlyLocation(f"The library “{root.name}” is read-only.")
    location = root_location(db, root)
    objects.delete(db, location, audio.relative_path, actor=actor, reason=reason, allow_primary=True,
                   size=audio.size_bytes)  # fmt: skip


# --- the storage of one file (GET /tracks/{id}/storage) -------------------------------------------------------------


def _location_ref(db: Session, location: StorageLocation) -> dict[str, Any]:
    provider = _provider(db, location)
    return {"id": location.id, "name": location.name, "tier": location.tier,
            "kind": provider.kind if provider else "local"}  # fmt: skip


def _primary_state(audio: AudioFile, archived: bool) -> str:
    if audio.status == "missing":
        return "missing"
    if audio.status != "present":
        return "failed"
    return "archived" if archived else "present"


def storage_detail(db: Session, audio: AudioFile, *, actor: Any) -> dict[str, Any]:
    """Where an audio file's bytes are: its primary copy, its other copies (any state but deleted) and its cache
    entry, for people with ``storage.manage``. Reads the database and the circuit state only."""
    from sonara.models import StorageIntegrityCheck

    if actor is None or not actor.has_permission("storage.manage"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["storage.manage"]})
    primary = _primary(db, audio)
    check = db.scalar(select(StorageIntegrityCheck).where(
        StorageIntegrityCheck.asset_type == "audio", StorageIntegrityCheck.asset_id == audio.id,
        StorageIntegrityCheck.location_id == primary.location.id, StorageIntegrityCheck.result != "skipped",
    ).order_by(StorageIntegrityCheck.checked_at.desc()).limit(1))  # fmt: skip
    primary_out = {
        "id": None, "location": _location_ref(db, primary.location), "key": audio.relative_path, "role": "primary",
        "state": _primary_state(audio, primary.archived), "size_bytes": audio.size_bytes,
        "verified_at": check.checked_at if check else None, "verify_ok": (check.result == "ok") if check else None,
        "preferred": False, "archived": primary.archived, "restore": None,
    }  # fmt: skip
    rows = list(db.scalars(select(MediaAssetLocation).where(
        MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
        MediaAssetLocation.state != "deleted").order_by(MediaAssetLocation.created_at)))  # fmt: skip
    copies_out: list[dict[str, Any]] = []
    for row in rows:
        location = db.get(StorageLocation, row.location_id)
        if location is None:
            continue
        archived = row.state in ("archived", "restoring") or (
            row.state == "present"
            and _archived_class(db, location, row.storage_class)
            and not (row.restore_expires_at and row.restore_expires_at > datetime.now(UTC))
        )
        restore = None
        if row.state == "restoring" or row.restore_requested_at is not None:
            restore = {"in_progress": row.state == "restoring", "expires_at": row.restore_expires_at}
        copies_out.append({
            "id": row.id, "location": _location_ref(db, location), "key": row.object_key, "role": row.role,
            "state": row.state, "size_bytes": row.size_bytes, "verified_at": row.verified_at,
            "verify_ok": row.verify_ok, "preferred": row.preferred_for_streaming, "archived": archived,
            "restore": restore,
        })  # fmt: skip
    entry = db.scalar(
        select(CacheEntry).where(CacheEntry.asset_type == "audio", CacheEntry.asset_id == audio.id)
    )
    cache_out = (
        {"state": entry.state, "pinned": entry.pinned, "size_bytes": entry.size_bytes,
         "last_access_at": entry.last_access_at}
        if entry is not None else None
    )  # fmt: skip
    return {
        "availability": availability(db, audio),
        "primary": primary_out,
        "copies": copies_out,
        "cache": cache_out,
    }


__all__ = [
    "ANALYSIS_PURPOSES",
    "BACKGROUND_PURPOSES",
    "REMOTE_ROOT_PREFIX",
    "Copy",
    "MediaUnavailable",
    "PresignedLink",
    "StoredObject",
    "availability",
    "availability_map",
    "check_writable",
    "copies",
    "delete_primary",
    "direct_allowed",
    "direct_check",
    "direct_mode",
    "fetch_to",
    "free_bytes",
    "gateway_allowed",
    "invalidate_remote_flag",
    "is_remote_root",
    "lead_purpose",
    "local_file",
    "local_root_path",
    "move_within",
    "nothing_readable",
    "object_info",
    "open_reader",
    "pass_for",
    "presigned_url",
    "remote_enabled",
    "remote_location_of",
    "remote_root_path",
    "require_stream",
    "rewrite_file",
    "root_location",
    "route_by_network",
    "route_rank",
    "scan_adapter",
    "staged_object",
    "storage_detail",
    "store_new",
    "stream_object",
    "stream_response",
    "unique_key",
    "write_sidecar",
]
