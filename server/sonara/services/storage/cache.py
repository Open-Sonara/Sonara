"""The local cache of remote media (contract §8, spec §50.8).

Remote files that are played, pinned, prefetched by a policy, or read for transcoding are kept under
``data_dir/cache/storage/<asset_type>/<xx>/<asset id>.<ext>`` (``xx``: the id's last two hex digits, which spread
time-ordered ids evenly). The cache is never a library: nothing scans it, and an entry never becomes an
``AudioFile`` or ``Track``. ``cache_entries`` is the index; the files survive restarts and :func:`reconcile` makes
the index and the folder agree again (entries without a file are dropped, files without an entry are deleted,
only inside the cache folder, and downloads whose worker died are reset).

Using it
--------
* ``lookup(db, asset_type, asset_id, source_etag=...)``: the cached file when it's ready, present and fresh
  (``media.copies`` calls it for remote files). Hits and misses are counted per source location (``usage``); the
  access is buffered in Redis and written to ``hits``/``last_access_at`` by :func:`flush_access` (every five minutes
  with ``storage.usage_flush``, before eviction, before listings).
* ``record_access(db, asset_type, asset_id)``: something was played or read. Cheap: two per-process cached checks
  on servers without remote storage. ``queue_download=False`` (when playback starts) only records the access.
* ``cache_on_play(db, audio_file_id)``: a play counted (Phase 34: not when playback starts, so a skipped track isn't
  downloaded in full): with ``cache_on_play`` it queues a download of a remote file that isn't cached (once per file
  per ten minutes). Locations whose clients stream direct (or through a gateway) aren't cached on play unless their
  cache policy is ``always``: the server would download a second full copy of every play.
* ``ensure(db, asset, reason=..., wait=...)``: ``wait=False`` queues ``storage.cache_fetch`` (at most
  ``max_concurrent_downloads`` run at once); ``wait=True`` downloads now (transcoding). ``asset`` is an
  ``AudioFile``, a ``VideoFile`` or an ``Artwork`` on a remote location. Refused (None) when the cache is off, the
  file is larger than ``max_item_mb``, or room can't be made without removing pinned files.
* ``adopt(db, audio, path, reason=...)``: keep a file just downloaded to staging instead of downloading it again.
* ``pin`` / ``unpin``: pinned files are never removed by ordinary eviction; pinning something not cached queues it.
* ``invalidate(db, asset_type, asset_id)``: the source changed (another ETag or version): the copy is dropped (a
  pinned one is downloaded again). :func:`lookup` also refuses copies whose ETag differs, so a missed call never
  serves stale bytes.
* ``evict(db, needed_bytes=...)``: expired files first, then least recently (``lru``) or least often (``lfu``,
  ties by recency) used, files no policy wants before files a policy keeps (lowest priority first); pinned files
  only with ``include_pinned``. Keeps ``max_size_gb`` and ``min_free_gb``.
* ``wants_cache(db, location)``: the location's ``cache_policy`` with the settings.

Reasons
-------
``stream`` and ``transcode`` are foreground (no rate limit, no budget); ``pinned`` and ``manual`` are explicit (no
budget); everything else (``played``, ``prefetch:<kind>``, ``analysis``…) counts against the location's daily
background download budget (``storage.background_fetch_daily_gb``). Analysis-type reads (``analysis``,
``fingerprint``, ``recognition``, ``waveform``) are kept only for locations whose cache policy is ``always``;
otherwise they'd push out what people play.

Concurrency
-----------
One download per asset at a time: a Redis lock (refreshed while the download runs, so a dead worker's lock expires
in two minutes) plus the entry row in state ``downloading``. Row changes made while downloading use short sessions
of their own with a lock timeout, so a caller's transaction is never held open across a download and a download
never waits forever on a caller's lock. Downloads go to ``<file>.part``, are checked (size, and SHA-256 when the
provider, the copy or the library knows one), fsynced and renamed into place.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import random
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, cast

from sqlalchemy import Integer, Table, and_, bindparam, delete, exists, func, not_, or_, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, PathNotAllowed
from sonara.core.paths import is_within, safe_join
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    Album,
    Artwork,
    AudioFile,
    CacheEntry,
    CachePolicy,
    Favorite,
    LibraryRoot,
    ListeningEvent,
    MediaAssetLocation,
    PlaylistEntry,
    StorageLocation,
    StorageProvider,
    StorageUsageRecord,
    Track,
    TrackArtist,
    User,
    UserTrackStatistics,
    VideoFile,
)
from sonara.services.settings import StorageCacheSettings, get_group
from sonara.services.storage import background, config, health, registry, usage
from sonara.services.storage.base import (
    ChecksumMismatch,
    NotSupported,
    ObjectArchived,
    ObjectInfo,
    StorageAdapter,
    StorageError,
)

logger = logging.getLogger("sonara.storage.cache")

GB = 1024**3
MB = 1024**2
CHUNK = 1024 * 1024
REMOTE_ROOT_PREFIX = "storage://"
ASSET_TYPES_CACHED = ("audio", "video", "artwork")

FOREGROUND_REASONS = frozenset({"stream", "transcode"})
BUDGET_EXEMPT_REASONS = frozenset({"stream", "transcode", "pinned", "manual"})
ANALYSIS_REASONS = frozenset({"analysis", "fingerprint", "recognition", "waveform"})

LOCK_TTL_S = 120  # a download's lock; refreshed every few seconds while it runs
KEEPALIVE_S = 10.0
STALE_DOWNLOAD_S = 6 * 3600  # a queued or running download older than this, with no lock, is reset
WAIT_FOR_OTHER_S = 300.0  # ensure(wait=True) waits this long for someone else's download of the same file
ACCESS_WINDOW_S = (
    600  # one hit (and one usage hit or miss) per file per ten minutes: range requests aren't plays
)
ON_PLAY_WINDOW_S = 600  # cache_on_play queues a file at most once per ten minutes
SLOT_TTL_S = 3600
FAILED_KEEP_S = 86400
ORPHAN_GRACE_S = 600
THRESHOLD_PERCENT = 90.0
REARM_PERCENT = 80.0
MAX_PIN_ASSETS = 5000
MAX_POLICY_ITEMS = 5000
MAX_PREFETCH_QUEUE = 500
FLAG_TTL_S = 30.0

_LOCK_KEY = "storage:cache:lock:{asset_type}:{asset_id}"
_SEEN_KEY = "storage:cache:seen:{what}:{asset_type}:{asset_id}"
_ONPLAY_KEY = "storage:cache:onplay:{asset_id}"
_ACCESS_AT = "storage:cache:access:at"
_ACCESS_HITS = "storage:cache:access:hits"
_SLOTS_KEY = "storage:cache:slots"
_SLOTS_SEEN_KEY = "storage:cache:slots:seen"
_SLOTS_SEQ_KEY = "storage:cache:slots:seq"
_THRESHOLD_KEY = "storage:cache:threshold"
_MAINTAIN_KEY = "storage:cache:maintain"


class CacheDisabled(Conflict):
    code = "cache_disabled"


@dataclass(frozen=True)
class EvictionResult:
    evicted: int
    freed_bytes: int


@dataclass(frozen=True)
class PinResult:
    pinned: int  # already cached (or downloading) and now pinned
    queued: int  # not cached: pinned and queued for download

    @property
    def total(self) -> int:
        return self.pinned + self.queued


@dataclass(frozen=True)
class _Source:
    """Where a cached copy comes from, and what identifies its content."""

    asset_type: str
    asset_id: uuid.UUID
    location: StorageLocation
    key: str
    size: int | None
    etag: str | None  # the library's ETag of the asset (compared by lookup)
    version: str | None
    sha256: bytes | None
    primary: bool  # the copy is the asset's own object (its head ETag must match ``etag``)


class _Refused(Exception):
    """The file can't be cached (too large, no room, changed since the last scan…); not an error."""


# --- settings and per-process flags -------------------------------------------------------------------------------

_flags_lock = threading.Lock()
_settings_cached: tuple[float, StorageCacheSettings] | None = None
_entries_flag: tuple[float, bool] | None = None
_SETTINGS_TTL_S = 15.0


def settings(db: Session) -> StorageCacheSettings:
    """The ``storage_cache`` settings group (cached per process for 15 s)."""
    global _settings_cached
    with _flags_lock:
        if _settings_cached is not None and time.monotonic() - _settings_cached[0] < _SETTINGS_TTL_S:
            return _settings_cached[1]
    value = get_group(db, "storage_cache", StorageCacheSettings)
    with _flags_lock:
        _settings_cached = (time.monotonic(), value)
    return value


def invalidate_settings() -> None:
    global _settings_cached
    with _flags_lock:
        _settings_cached = None


def forget() -> None:
    """Drop the per-process caches (settings, "the cache has entries"); tests and settings changes."""
    global _settings_cached, _entries_flag
    with _flags_lock:
        _settings_cached = None
        _entries_flag = None


def _has_entries(db: Session) -> bool:
    """Whether any cache entry exists (cached per process for 30 s): servers that never cached anything skip
    access bookkeeping entirely."""
    global _entries_flag
    with _flags_lock:
        if _entries_flag is not None and time.monotonic() - _entries_flag[0] < FLAG_TTL_S:
            return _entries_flag[1]
    value = bool(db.scalar(select(exists().where(CacheEntry.id.is_not(None)))))
    with _flags_lock:
        _entries_flag = (time.monotonic(), value)
    return value


def _mark_has_entries() -> None:
    global _entries_flag
    with _flags_lock:
        _entries_flag = (time.monotonic(), True)


def max_bytes(cfg: StorageCacheSettings) -> int:
    return int(cfg.max_size_gb * GB)


def _min_free(cfg: StorageCacheSettings) -> int:
    return int(cfg.min_free_gb * GB)


# --- paths --------------------------------------------------------------------------------------------------------


def cache_root() -> Path:
    return config.cache_dir()


_EXT = re.compile(r"\.[a-z0-9]{1,10}")


def relative_path(asset_type: str, asset_id: uuid.UUID, key: str) -> str:
    """``<asset_type>/<last two hex digits>/<id>.<ext>`` (the extension of the source key, else ``.bin``)."""
    ext = PurePosixPath(key).suffix.lower()
    if not _EXT.fullmatch(ext):
        ext = ".bin"
    return f"{asset_type}/{asset_id.hex[-2:]}/{asset_id}{ext}"


def path_of(entry: CacheEntry) -> Path | None:
    """The entry's file (always inside the cache folder), or None for a path that would leave it."""
    try:
        return safe_join(cache_root(), entry.relative_path)
    except PathNotAllowed:
        return None


def _remove_file(path: Path | None) -> None:
    if path is None:
        return
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        path.with_name(path.name + ".part").unlink(missing_ok=True)


def _disk(path: Path) -> tuple[int, int] | None:
    """``(total, free)`` bytes of the filesystem holding ``path`` (or its nearest existing parent)."""
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        stat = shutil.disk_usage(probe)
    except OSError:
        return None
    return stat.total, stat.free


def disk_free() -> int | None:
    """Free bytes on the cache's filesystem (None when unknown)."""
    found = _disk(cache_root())
    return found[1] if found else None


# --- sources ------------------------------------------------------------------------------------------------------


def _provider_kind(db: Session, location: StorageLocation) -> str | None:
    provider = db.get(StorageProvider, location.provider_id)
    return provider.kind if provider is not None else None


def _is_local(db: Session, location: StorageLocation) -> bool:
    return _provider_kind(db, location) == "local"


def _location_ok(location: StorageLocation) -> bool:
    return location.enabled and location.health_status != "unavailable" and not health.is_open(location.id)


def _load_asset(db: Session, asset_type: str, asset_id: uuid.UUID) -> Any:
    model: Any = {"audio": AudioFile, "video": VideoFile, "artwork": Artwork}.get(asset_type)
    return db.get(model, asset_id) if model is not None else None


def _asset_type(asset: Any) -> str:
    if isinstance(asset, AudioFile):
        return "audio"
    if isinstance(asset, VideoFile):
        return "video"
    if isinstance(asset, Artwork):
        return "artwork"
    raise NotSupported("Only audio files, videos and artwork can be cached.")


def _audio_source(db: Session, audio: AudioFile) -> _Source | None:
    from sonara.services.storage import media

    if not media.is_remote_root(audio.library_root):
        return None  # the cache never holds files that are already on this server
    found = media.copies(
        db, audio, purpose="verify"
    )  # primary, then stored copies by priority (no cache lookup)
    readable = [c for c in found if c.remote and c.readable]
    preferred = [c for c in readable if c.preferred]
    primary = [c for c in readable if c.role == "primary"]
    regular = [c for c in readable if c.role not in ("primary", "backup") and not c.preferred]
    backups = [c for c in readable if c.role == "backup" and not c.preferred]
    for c in [*preferred, *primary, *regular, *backups]:
        sha: bytes | None = None
        if c.role == "primary":
            sha = audio.content_hash
        elif c.copy_id is not None:
            sha = db.scalar(
                select(MediaAssetLocation.checksum_sha256).where(MediaAssetLocation.id == c.copy_id)
            )
        size = c.size if c.size is not None else (audio.size_bytes if c.role == "primary" else None)
        return _Source("audio", audio.id, c.location, c.key, size, audio.object_etag, audio.object_version,
                       sha, c.role == "primary")  # fmt: skip
    return None


def _source_for(db: Session, asset: Any) -> _Source | None:
    """The copy to download for ``asset``, or None when it's local (or nothing remote can be read now)."""
    if isinstance(asset, AudioFile):
        return _audio_source(db, asset)
    if isinstance(asset, VideoFile):
        location_id, key, size, etag, sha = (asset.storage_location_id, asset.relative_path, asset.size_bytes,
                                             asset.object_etag, None)  # fmt: skip
    elif isinstance(asset, Artwork):
        location_id, key, size, etag, sha = (
            asset.storage_location_id,
            asset.storage_path,
            None,
            None,
            asset.sha256,
        )
    else:
        return None
    if location_id is None:
        return None  # in Sonara's own folder
    location = db.get(StorageLocation, location_id)
    if location is None or _is_local(db, location) or not _location_ok(location):
        return None
    return _Source(_asset_type(asset), asset.id, location, key, size, etag, None, sha, True)


def _remote_location_id(db: Session, asset_type: str, asset_id: uuid.UUID) -> uuid.UUID | None:
    """The asset's own location when it's remote (one query), else None."""
    column: Any
    if asset_type == "audio":
        column = LibraryRoot.storage_location_id
        stmt = (
            select(column)
            .join(AudioFile, AudioFile.library_root_id == LibraryRoot.id)
            .where(AudioFile.id == asset_id)
        )
    elif asset_type == "video":
        column = VideoFile.storage_location_id
        stmt = select(column).where(VideoFile.id == asset_id)
    elif asset_type == "artwork":
        column = Artwork.storage_location_id
        stmt = select(column).where(Artwork.id == asset_id)
    else:
        return None
    stmt = (stmt.join(StorageLocation, StorageLocation.id == column)
            .join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
            .where(StorageProvider.kind != "local"))  # fmt: skip
    found: uuid.UUID | None = db.scalar(stmt)
    return found


# --- entries ------------------------------------------------------------------------------------------------------


def _entry(db: Session, asset_type: str, asset_id: uuid.UUID) -> CacheEntry | None:
    return db.scalar(
        select(CacheEntry)
        .where(CacheEntry.asset_type == asset_type, CacheEntry.asset_id == asset_id)
        .execution_options(populate_existing=True)
    )


def _file_ok(entry: CacheEntry) -> bool:
    path = path_of(entry)
    return path is not None and path.is_file()


def _fresh(entry: CacheEntry, src: _Source) -> bool:
    if src.etag is not None and entry.source_etag != src.etag:
        return False
    return src.version is None or entry.source_version is None or entry.source_version == src.version


def _stale_download(entry: CacheEntry) -> bool:
    return entry.created_at is not None and entry.created_at < utcnow() - timedelta(seconds=STALE_DOWNLOAD_S)


def _background(reason: str) -> bool:
    return reason not in BUDGET_EXEMPT_REASONS


def _budget_ok(db: Session, location: StorageLocation, size: int) -> bool:
    if location.background_restricted:
        return False
    budget = config.settings(db).background_fetch_daily_gb * GB
    return not budget or usage.fetched_today(location.id) + size <= budget


def _short_session_lock(db: Session) -> None:
    db.execute(text("SET LOCAL lock_timeout = '5s'"))


# --- Redis helpers ------------------------------------------------------------------------------------------------


def _first(key: str, ttl: int) -> bool:
    """True the first time ``key`` is seen within ``ttl`` seconds (True as well when Redis is unavailable)."""
    try:
        return bool(get_redis().set(key, "1", nx=True, ex=ttl))
    except Exception:
        return True


_NO_REDIS = "-"


def _lock(src_type: str, src_id: uuid.UUID) -> str | None:
    """The download lock of an asset: a token, or None when someone else holds it."""
    token = uuid.uuid4().hex
    try:
        got = get_redis().set(
            _LOCK_KEY.format(asset_type=src_type, asset_id=src_id), token, nx=True, ex=LOCK_TTL_S
        )
    except Exception:
        return _NO_REDIS  # no Redis: the database row is the only claim
    return token if got else None


def _locked(asset_type: str, asset_id: uuid.UUID) -> bool:
    try:
        return bool(get_redis().exists(_LOCK_KEY.format(asset_type=asset_type, asset_id=asset_id)))
    except Exception:
        return False


def _refresh_lock(asset_type: str, asset_id: uuid.UUID, token: str) -> None:
    if token == _NO_REDIS:
        return
    key = _LOCK_KEY.format(asset_type=asset_type, asset_id=asset_id)
    with contextlib.suppress(Exception):
        r = get_redis()
        if r.get(key) == token:
            r.expire(key, LOCK_TTL_S)


def _unlock(asset_type: str, asset_id: uuid.UUID, token: str | None) -> None:
    if token is None or token == _NO_REDIS:
        return
    key = _LOCK_KEY.format(asset_type=asset_type, asset_id=asset_id)
    with contextlib.suppress(Exception):
        r = get_redis()
        if r.get(key) == token:
            r.delete(key)


def _acquire_slot(limit: int) -> str | None:
    """One of ``max_concurrent_downloads`` slots for queued downloads. Slots are ranked by arrival (a Redis
    sequence, so equal clock readings can't reorder them); a slot not touched for an hour is stale and dropped."""
    token = uuid.uuid4().hex
    try:
        r = get_redis()
        now = time.time()
        for held, seen in dict(r.hgetall(_SLOTS_SEEN_KEY)).items():
            if now - float(seen) > SLOT_TTL_S:
                r.zrem(_SLOTS_KEY, held)
                r.hdel(_SLOTS_SEEN_KEY, held)
        order = int(r.incr(_SLOTS_SEQ_KEY))
        pipe = r.pipeline()
        pipe.hset(_SLOTS_SEEN_KEY, token, now)
        pipe.zadd(_SLOTS_KEY, {token: order})
        pipe.zrank(_SLOTS_KEY, token)
        rank = pipe.execute()[2]
        if rank is not None and int(rank) < limit:
            return token
        _release_slot(token)
        return None
    except Exception:
        return _NO_REDIS


def _touch_slot(token: str | None) -> None:
    if token is None or token == _NO_REDIS:
        return
    with contextlib.suppress(Exception):
        get_redis().hset(_SLOTS_SEEN_KEY, token, time.time())


def _release_slot(token: str | None) -> None:
    if token is None or token == _NO_REDIS:
        return
    with contextlib.suppress(Exception):
        r = get_redis()
        r.zrem(_SLOTS_KEY, token)
        r.hdel(_SLOTS_SEEN_KEY, token)


def retry_delay(retries: int) -> int:
    """Seconds before a queued download that found no free slot tries again."""
    return int(min(300, 15 * 2 ** min(retries, 5))) + random.randint(0, 15)  # noqa: S311 - jitter


# --- lookup and access --------------------------------------------------------------------------------------------


def _usable(db: Session, entry: CacheEntry | None, source_etag: str | None) -> Path | None:
    if entry is None or entry.state != "ready":
        return None
    if source_etag is not None and entry.source_etag != source_etag:
        return None
    path = path_of(entry)
    if path is None or not path.is_file():
        return None
    if not entry.pinned and entry.expires_at is not None and entry.expires_at <= utcnow():
        # expired: fetched again from the source; still used while the source can't be reached
        location = db.get(StorageLocation, entry.source_location_id)
        if location is not None and _location_ok(location):
            return None
    return path


def _count_lookup(db: Session, asset_type: str, asset_id: uuid.UUID, location_id: uuid.UUID | None, *,
                  hit: bool) -> None:  # fmt: skip
    if not _first(_SEEN_KEY.format(what="hit" if hit else "miss", asset_type=asset_type, asset_id=asset_id),
                  ACCESS_WINDOW_S):  # fmt: skip
        return
    if location_id is None:
        location_id = _remote_location_id(
            db, asset_type, asset_id
        )  # a local file's lookup isn't a cache miss
    usage.count(location_id, cache_hits=1 if hit else 0, cache_misses=0 if hit else 1)


def _buffer_access(asset_type: str, asset_id: uuid.UUID) -> None:
    """Remember an access in Redis (written to the entry by :func:`flush_access`)."""
    name = f"{asset_type}:{asset_id}"
    try:
        r = get_redis()
        pipe = r.pipeline()
        pipe.hset(_ACCESS_AT, name, int(time.time()))
        pipe.set(_SEEN_KEY.format(what="access", asset_type=asset_type, asset_id=asset_id), "1", nx=True,
                 ex=ACCESS_WINDOW_S)  # fmt: skip
        first = pipe.execute()[1]
        if first:
            r.hincrby(_ACCESS_HITS, name, 1)
    except Exception:
        logger.debug("cache access not recorded", exc_info=True)


def lookup(
    db: Session, asset_type: str, asset_id: uuid.UUID, *, source_etag: str | None = None
) -> Path | None:
    """The cached file of an asset when it's ready, present and fresh: its ETag matches ``source_etag`` (when
    given) and it isn't expired (an expired copy is still used while its source is unreachable). Counts a hit or a
    miss for the source location, once per file per ten minutes. Costs nothing on servers that never cached a
    file (a per-process cached check), and lookups of local files aren't counted as misses."""
    from sonara.services.storage import media

    if not _has_entries(db) and not media.remote_enabled(db):
        return None
    entry = _entry(db, asset_type, asset_id) if _has_entries(db) else None
    path = _usable(db, entry, source_etag)
    if path is not None and entry is not None:
        _count_lookup(db, asset_type, asset_id, entry.source_location_id, hit=True)
        _buffer_access(asset_type, asset_id)
        return path
    _count_lookup(db, asset_type, asset_id, entry.source_location_id if entry else None, hit=False)
    return None


def record_access(db: Session, asset_type: str, asset_id: uuid.UUID, *, queue_download: bool = True) -> None:
    """Something was played or read. Cheap: on servers without remote storage it costs two per-process cached
    checks. Updates the entry's recency and use count (buffered), and (``queue_download``) with ``cache_on_play``
    queues a download of a remote file that isn't cached yet (once per file per ten minutes). Never raises."""
    try:
        if _has_entries(db):
            _buffer_access(asset_type, asset_id)
        if asset_type == "audio" and queue_download:
            _cache_on_play(db, asset_id)
    except Exception:
        logger.debug("cache access not handled", exc_info=True)


def cache_on_play(db: Session, audio_id: uuid.UUID) -> None:
    """A play of a remote file counted (``playback.record_event``): keep it in the cache with ``cache_on_play``.
    Never raises."""
    try:
        _cache_on_play(db, audio_id)
    except Exception:
        logger.debug("cache on play not handled", exc_info=True)


def _cache_on_play(db: Session, audio_id: uuid.UUID) -> None:
    from sonara.services.storage import media

    if not media.remote_enabled(db):
        return
    cfg = settings(db)
    if not cfg.enabled:
        return
    if not _first(_ONPLAY_KEY.format(asset_id=audio_id), ON_PLAY_WINDOW_S):
        return
    audio = db.get(AudioFile, audio_id)
    if audio is None or not media.is_remote_root(audio.library_root):
        return
    location = db.get(StorageLocation, audio.library_root.storage_location_id)
    if location is None or not _automatic(cfg, location, on_play=True):
        return
    if location.cache_policy != "always" and _streams_without_server(db, location, audio):
        return  # its clients fetch the bytes themselves: caching would download every play a second time
    entry = _entry(db, "audio", audio_id)
    if (
        entry is not None
        and entry.state == "ready"
        and entry.source_etag == audio.object_etag
        and _file_ok(entry)
    ):
        return
    with db.begin_nested():
        ensure(db, audio, reason="played", wait=False)


def _streams_without_server(db: Session, location: StorageLocation, audio: AudioFile) -> bool:
    """Whether playback of ``audio`` from ``location`` normally bypasses this server: direct links (``direct``, or
    ``auto`` for a format browsers play) or a managed gateway."""
    from sonara.services.storage import media

    if location.streaming_mode == "gateway":
        return True
    return media.direct_mode(location, playable=media._playable(audio, None)) and "presigned_urls" in {
        str(c) for c in registry.capabilities_for(db, location)
    }


def _automatic(cfg: StorageCacheSettings, location: StorageLocation, *, on_play: bool) -> bool:
    """Whether files from ``location`` are cached without anyone asking (on play, or by a policy)."""
    if location.cache_policy == "never":
        return False
    if location.cache_policy == "always" or not on_play:
        return True
    return cfg.cache_on_play


def wants_cache(db: Session, location: StorageLocation) -> bool:
    """Whether files read from ``location`` should be kept in the cache: the cache is on, the location is remote,
    and its ``cache_policy`` is ``always`` (or ``default`` with ``cache_on_play`` on)."""
    cfg = settings(db)
    if not cfg.enabled or _is_local(db, location):
        return False
    return _automatic(cfg, location, on_play=True)


def flush_access(db: Session) -> int:
    """Write buffered accesses to ``cache_entries`` (``hits``, ``last_access_at``, and ``expires_at`` moved to the
    access plus ``expiration_days``). Returns how many files were updated. Counts survive a database failure."""
    try:
        r = get_redis()
        if not r.exists(_ACCESS_AT):
            return 0
        suffix = uuid.uuid4().hex
        temp_at, temp_hits = f"{_ACCESS_AT}:flushing:{suffix}", f"{_ACCESS_HITS}:flushing:{suffix}"
        r.rename(_ACCESS_AT, temp_at)
        has_hits = True
        try:
            r.rename(_ACCESS_HITS, temp_hits)
        except Exception:
            has_hits = False
        at = dict(r.hgetall(temp_at))
        hits = dict(r.hgetall(temp_hits)) if has_hits else {}
    except Exception:
        logger.debug("cache accesses not flushed: Redis unavailable", exc_info=True)
        return 0
    cfg = settings(db)
    rows: list[dict[str, Any]] = []
    for name, stamp in at.items():
        asset_type, _, raw_id = str(name).partition(":")
        try:
            asset_id = uuid.UUID(raw_id)
            when = datetime.fromtimestamp(int(stamp), tz=utcnow().tzinfo)
        except (ValueError, OverflowError):
            continue
        expires = when + timedelta(days=cfg.expiration_days) if cfg.expiration_days else None
        rows.append({"b_type": asset_type, "b_id": asset_id, "b_at": when, "b_hits": int(hits.get(name, 0) or 0),
                     "b_exp": expires})  # fmt: skip
    table = cast(Table, CacheEntry.__table__)
    changes: dict[str, Any] = {
        "hits": table.c.hits + bindparam("b_hits", type_=Integer),
        "last_access_at": func.greatest(table.c.last_access_at, bindparam("b_at")),  # GREATEST skips NULLs
        # moved to the access plus expiration_days; pinned files never expire anyway
        "expires_at": func.greatest(table.c.expires_at, bindparam("b_exp")) if cfg.expiration_days else None,
    }
    if not cfg.expiration_days:
        for row in rows:
            row.pop("b_exp", None)
    stmt = (update(table).where(table.c.asset_type == bindparam("b_type"), table.c.asset_id == bindparam("b_id"))
            .values(**changes))  # fmt: skip
    try:
        if rows:
            with db.begin_nested():
                db.execute(stmt, rows)
    except Exception:
        logger.warning("cache accesses not flushed; kept for the next try", exc_info=True)
        with contextlib.suppress(Exception):
            pipe = r.pipeline()
            for name, stamp in at.items():
                pipe.hset(_ACCESS_AT, name, stamp)
            for name, count in hits.items():
                pipe.hincrby(_ACCESS_HITS, name, int(count))
            pipe.execute()
        return 0
    finally:
        with contextlib.suppress(Exception):
            r.delete(temp_at, temp_hits)
    return len(rows)


# --- downloads ----------------------------------------------------------------------------------------------------


def _claim(src: _Source, *, reason: str, pin: bool, user_id: uuid.UUID | None,
           policy_id: uuid.UUID | None) -> tuple[uuid.UUID, bool, str | None] | None:  # fmt: skip
    """Mark the entry ``downloading`` (a short session of its own). Returns ``(entry id, already ready, old path)``
    or None when the row couldn't be locked in time. The caller holds the asset's lock."""
    rel = relative_path(src.asset_type, src.asset_id, src.key)
    now = utcnow()
    old: str | None = None
    try:
        with session_scope() as s:
            _short_session_lock(s)
            row = s.scalar(select(CacheEntry).where(CacheEntry.asset_type == src.asset_type,
                                                    CacheEntry.asset_id == src.asset_id).with_for_update())  # fmt: skip
            if row is not None and row.state == "ready" and _fresh(row, src) and _file_ok(row):
                if pin and not row.pinned:
                    row.pinned, row.pinned_by_id, row.pinned_at = True, user_id, now
                return row.id, True, None
            if row is None:
                row = CacheEntry(asset_type=src.asset_type, asset_id=src.asset_id, reason=reason[:64], hits=0,
                                 pinned=False)  # fmt: skip
                s.add(row)
            else:
                old = row.relative_path if row.relative_path != rel else None
            row.source_location_id = src.location.id
            row.source_key = src.key
            row.source_etag = src.etag
            row.source_version = src.version
            row.relative_path = rel
            row.size_bytes = src.size
            row.state = "downloading"
            row.created_at = now
            if pin and not row.pinned:
                row.pinned, row.pinned_by_id, row.pinned_at = True, user_id, now
            if policy_id is not None and row.policy_id is None:
                row.policy_id = policy_id
            s.flush()
            entry_id = row.id
    except DBAPIError:
        logger.info("cache entry busy; not downloaded now", extra={"asset_id": str(src.asset_id)})
        return None
    _mark_has_entries()
    return entry_id, False, old


def _finish(
    entry_id: uuid.UUID, *, size: int, etag: str | None, version: str | None, old: str | None
) -> bool:
    """Mark a downloaded entry ready. False when the entry went away meanwhile (its file is then removed)."""
    now = utcnow()
    try:
        with session_scope() as s:
            _short_session_lock(s)
            cfg = settings(s)
            expires = now + timedelta(days=cfg.expiration_days) if cfg.expiration_days else None
            row = s.scalar(select(CacheEntry).where(CacheEntry.id == entry_id).with_for_update())
            if row is None or row.state != "downloading":
                return False
            row.state, row.size_bytes, row.source_etag, row.source_version = "ready", size, etag, version
            row.last_access_at, row.expires_at = now, expires
    except DBAPIError:
        logger.warning(
            "cache entry couldn't be marked ready", extra={"entry_id": str(entry_id)}, exc_info=True
        )
        return False
    if old:
        with contextlib.suppress(PathNotAllowed):
            _remove_file(safe_join(cache_root(), old))
    return True


def _fail(entry_id: uuid.UUID) -> None:
    with contextlib.suppress(Exception), session_scope() as s:
        _short_session_lock(s)
        s.execute(update(CacheEntry).where(CacheEntry.id == entry_id, CacheEntry.state == "downloading")
                  .values(state="failed"))  # fmt: skip


def _make_room(needed: int, *, exclude: uuid.UUID) -> bool:
    """Evict (without touching pins) until ``needed`` more bytes fit; False when they can't."""
    try:
        with session_scope() as s:
            _short_session_lock(s)
            _evict(s, needed_bytes=needed, include_pinned=False, exclude=exclude)
            return _deficit(s, settings(s), needed, exclude=exclude) <= 0
    except DBAPIError:
        logger.info("cache eviction busy; download skipped", exc_info=True)
        return False


def _check_head(src: _Source, info: ObjectInfo, cfg: StorageCacheSettings) -> None:
    if info.archived:
        raise ObjectArchived("This file is in archive storage and has to be restored first.",
                             location_id=src.location.id)  # fmt: skip
    if info.size > cfg.max_item_mb * MB:
        raise _Refused("larger than the largest file the cache keeps")
    if src.primary and src.etag is not None and info.etag is not None and info.etag != src.etag:
        raise _Refused("the object changed since the last scan")
    if src.size is not None and info.size != src.size:
        raise _Refused("the object's size doesn't match the library")


def _download(adapter: StorageAdapter, src: _Source, info: ObjectInfo, rel: str,
              keepalive: Callable[[], None]) -> tuple[int, bytes]:  # fmt: skip
    """Stream the object to ``<file>.part``, check it, fsync, then rename it into place."""
    final = safe_join(cache_root(), rel)
    final.parent.mkdir(parents=True, exist_ok=True)
    part = final.with_name(final.name + ".part")
    digest = hashlib.sha256()
    size = 0
    last = time.monotonic()
    try:
        stream = adapter.open(src.key)
        try:
            with part.open("wb") as out:
                for chunk in stream:
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    if size > info.size:
                        raise ChecksumMismatch(
                            "More bytes arrived than the object has.", location_id=src.location.id
                        )
                    if time.monotonic() - last > KEEPALIVE_S:
                        keepalive()
                        last = time.monotonic()
                out.flush()
                os.fsync(out.fileno())
        finally:
            stream.close()
        if size != info.size:
            raise ChecksumMismatch(
                f"{size} bytes arrived; the object has {info.size}.", location_id=src.location.id
            )
        expected = info.checksum_sha256 or src.sha256
        if expected is not None and expected != digest.digest():
            raise ChecksumMismatch(
                "The downloaded file's SHA-256 doesn't match.", location_id=src.location.id
            )
        os.replace(part, final)
    finally:
        part.unlink(missing_ok=True)
    return size, digest.digest()


def _fetch(db: Session, src: _Source, *, reason: str, pin: bool = False, user_id: uuid.UUID | None = None,
           policy_id: uuid.UUID | None = None, wait_for_other: bool = True,
           slot: str | None = None) -> CacheEntry | None:  # fmt: skip
    """Download ``src`` into the cache now. Waits for someone else's download of the same asset when
    ``wait_for_other``; otherwise returns their entry at once."""
    deadline = time.monotonic() + WAIT_FOR_OTHER_S
    delay = 0.1
    while True:
        token = _lock(src.asset_type, src.asset_id)
        if token is not None:
            break
        if not wait_for_other:
            return _entry(db, src.asset_type, src.asset_id)
        if time.monotonic() > deadline:
            return None
        time.sleep(delay)
        delay = min(1.0, delay * 1.5)
        current = _entry(db, src.asset_type, src.asset_id)
        if current is not None and current.state == "ready" and _fresh(current, src) and _file_ok(current):
            return current
    entry_id: uuid.UUID | None = None
    try:
        claimed = _claim(src, reason=reason, pin=pin, user_id=user_id, policy_id=policy_id)
        if claimed is None:
            return None
        entry_id, ready, old = claimed
        if ready:
            return db.get(CacheEntry, entry_id, populate_existing=True)
        cfg = settings(db)
        foreground = reason in FOREGROUND_REASONS
        # background downloads are cache warming, unless the caller is other background work (analysis…)
        kind = background.current_kind.get() or ("cache_warming" if _background(reason) else None)
        try:
            if kind == "cache_warming" and (waiting := background.blocked_reason(db, kind)) is not None:
                raise _Refused(waiting.removeprefix(background.WAIT_PREFIX))
            adapter = registry.adapter_for(db, src.location, foreground=foreground)
            info = adapter.head(src.key)
            _check_head(src, info, cfg)
            if _background(reason) and not _budget_ok(db, src.location, info.size):
                raise _Refused("today's background download limit for the location was reached")
            if not _make_room(info.size, exclude=entry_id):
                raise _Refused("no room without removing pinned files")
            rel = relative_path(src.asset_type, src.asset_id, src.key)

            def keepalive() -> None:
                _refresh_lock(src.asset_type, src.asset_id, token)
                _touch_slot(slot)

            with background.transfer(kind):
                size, _digest = _download(adapter, src, info, rel, keepalive)
        except (_Refused, StorageError, OSError, PathNotAllowed) as exc:
            _fail(entry_id)
            logger.info("file not cached", extra={"asset_type": src.asset_type, "asset_id": str(src.asset_id),
                                                   "reason": str(exc) if isinstance(exc, _Refused) else type(exc).__name__})  # fmt: skip
            return None
        except BaseException:
            _fail(entry_id)
            raise
        if _background(reason):
            usage.add_fetched(src.location.id, size)
        etag = src.etag if src.etag is not None or not src.primary else info.etag
        version = src.version if src.version is not None or not src.primary else info.version
        if not _finish(entry_id, size=size, etag=etag, version=version, old=old):
            _remove_file(safe_join(cache_root(), rel))
            return None
    finally:
        _unlock(src.asset_type, src.asset_id, token)
    with contextlib.suppress(Exception), session_scope() as s:
        check_threshold(s)
    return db.get(CacheEntry, entry_id, populate_existing=True)


def _queue(db: Session, src: _Source, entry: CacheEntry | None, *, reason: str, pin: bool,
           user_id: uuid.UUID | None, policy_id: uuid.UUID | None) -> CacheEntry | None:  # fmt: skip
    """Mark the entry queued (``downloading``, in the caller's transaction) and send ``storage.cache_fetch`` once
    it commits. A download already queued or running isn't queued twice."""
    from sonara.worker import dispatch

    now = utcnow()
    if entry is not None and entry.state == "downloading" and not _stale_download(entry):
        if pin and not entry.pinned:
            entry.pinned, entry.pinned_by_id, entry.pinned_at = True, user_id, now
        return entry
    if entry is None:
        entry = CacheEntry(asset_type=src.asset_type, asset_id=src.asset_id, reason=reason[:64], hits=0,
                           pinned=False)  # fmt: skip
        db.add(entry)
    entry.source_location_id = src.location.id
    entry.source_key = src.key
    entry.source_etag = src.etag
    entry.source_version = src.version
    if entry.state == "ready" and entry.relative_path != relative_path(src.asset_type, src.asset_id, src.key):
        _remove_file(path_of(entry))
    entry.relative_path = relative_path(src.asset_type, src.asset_id, src.key)
    entry.size_bytes = src.size
    entry.state = "downloading"
    entry.created_at = now
    if pin and not entry.pinned:
        entry.pinned, entry.pinned_by_id, entry.pinned_at = True, user_id, now
    if policy_id is not None and entry.policy_id is None:
        entry.policy_id = policy_id
    db.flush()
    _mark_has_entries()
    dispatch.enqueue_after_commit(db, "storage.cache_fetch", queue="default", asset_type=src.asset_type,
                                  asset_id=str(src.asset_id), reason=reason)  # fmt: skip
    return entry


def ensure(
    db: Session, audio: AudioFile | VideoFile | Artwork, *, reason: str, pin: bool = False, wait: bool = False
) -> CacheEntry | None:
    """Keep a remote file in the cache. ``wait=False`` queues ``storage.cache_fetch`` and returns the queued entry;
    ``wait=True`` downloads now (or waits for a download already running) and returns the ready entry. None when
    the file isn't cached: the cache is off, the file is local, larger than ``max_item_mb``, room can't be made
    without removing pinned files, the background budget is spent, or nothing remote can be read now."""
    return _ensure(db, audio, reason=reason, pin=pin, wait=wait)


def _ensure(db: Session, asset: Any, *, reason: str, pin: bool = False, wait: bool = False,
            user_id: uuid.UUID | None = None, policy_id: uuid.UUID | None = None) -> CacheEntry | None:  # fmt: skip
    cfg = settings(db)
    if not cfg.enabled:
        return None
    src = _source_for(db, asset)
    if src is None:
        return None
    if reason in ANALYSIS_REASONS and src.location.cache_policy != "always":
        return None
    if src.size is not None and src.size > cfg.max_item_mb * MB:
        return None
    entry = _entry(db, src.asset_type, src.asset_id)
    if entry is not None and entry.state == "ready" and _fresh(entry, src) and _file_ok(entry):
        if pin and not entry.pinned:
            entry.pinned, entry.pinned_by_id, entry.pinned_at = True, user_id, utcnow()
            db.flush()
        return entry
    if not wait:
        return _queue(db, src, entry, reason=reason, pin=pin, user_id=user_id, policy_id=policy_id)
    if _background(reason) and src.size is not None and not _budget_ok(db, src.location, src.size):
        return None
    return _fetch(db, src, reason=reason, pin=pin, user_id=user_id, policy_id=policy_id)


def run_fetch(asset_type: str, asset_id: uuid.UUID, reason: str) -> str:
    """The body of ``storage.cache_fetch``: download a queued entry. Returns ``done``, ``busy`` (no free download
    slot: try again later), ``skipped`` (nothing to do any more) or ``failed``."""
    with session_scope() as db:
        cfg = settings(db)
        if not cfg.enabled:
            db.execute(delete(CacheEntry).where(CacheEntry.asset_type == asset_type, CacheEntry.asset_id == asset_id,
                                                CacheEntry.state == "downloading", CacheEntry.pinned.is_(False)))  # fmt: skip
            return "skipped"
        limit = cfg.max_concurrent_downloads
    slot = _acquire_slot(limit)
    if slot is None:
        return "busy"
    try:
        with session_scope() as db:
            entry = _entry(db, asset_type, asset_id)
            if entry is None or entry.state == "ready":
                return "skipped"  # unpinned, evicted or downloaded meanwhile
            asset = _load_asset(db, asset_type, asset_id)
            src = _source_for(db, asset) if asset is not None else None
            if src is None:
                if asset is None and not entry.pinned:
                    db.delete(entry)
                else:
                    entry.state = "failed"
                return "failed"
            result = _fetch(db, src, reason=reason, wait_for_other=False, slot=slot)
            if result is None:
                return "failed"
            return "done" if result.state == "ready" else "skipped"
    finally:
        _release_slot(slot)


def adopt(db: Session, audio: AudioFile, path: Path, *, reason: str) -> CacheEntry | None:
    """Keep a file just downloaded for staging as the cache copy: it's moved into the cache (not downloaded
    again). None when it isn't kept (the caller then deletes it)."""
    cfg = settings(db)
    if not cfg.enabled or not path.is_file():
        return None
    src = _source_for(db, audio)
    if src is None or (reason in ANALYSIS_REASONS and src.location.cache_policy != "always"):
        return None
    size = path.stat().st_size
    if size > cfg.max_item_mb * MB or (src.size is not None and size != src.size):
        return None
    if src.sha256 is not None:
        from sonara.services.storage.objects import sha256_file

        if sha256_file(path) != src.sha256:
            return None
    token = _lock(src.asset_type, src.asset_id)
    if token is None:
        return None  # someone is downloading it already
    entry_id: uuid.UUID | None = None
    try:
        claimed = _claim(src, reason=reason, pin=False, user_id=None, policy_id=None)
        if claimed is None:
            return None
        entry_id, ready, old = claimed
        if ready:
            return db.get(CacheEntry, entry_id, populate_existing=True)
        if not _make_room(size, exclude=entry_id):
            _fail(entry_id)
            return None
        rel = relative_path(src.asset_type, src.asset_id, src.key)
        try:
            final = safe_join(cache_root(), rel)
            final.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(path, final)
            except OSError:  # another filesystem: copy, fsync, rename
                part = final.with_name(final.name + ".part")
                shutil.copyfile(path, part)
                with open(part, "r+b") as fh:
                    os.fsync(fh.fileno())
                os.replace(part, final)
                path.unlink(missing_ok=True)
        except (OSError, PathNotAllowed):
            _fail(entry_id)
            return None
        if not _finish(entry_id, size=size, etag=src.etag, version=src.version, old=old):
            return None
    finally:
        _unlock(src.asset_type, src.asset_id, token)
    return db.get(CacheEntry, entry_id, populate_existing=True)


# --- pins ---------------------------------------------------------------------------------------------------------


def pin_assets(
    db: Session, asset_type: str, asset_ids: Collection[uuid.UUID], *, user: User | None
) -> PinResult:
    """Pin files. ``pinned`` counts files already cached (or already downloading) that are now pinned; ``queued``
    counts files that weren't cached, now pinned and queued for download. Files that can't be cached (local ones,
    larger than ``max_item_mb``, or on a location that can't be read now) aren't counted. Raises
    :class:`CacheDisabled` while the cache is off."""
    if not settings(db).enabled:
        raise CacheDisabled(
            "The storage cache is turned off. Turn it on in Settings → Storage → Cache to pin music."
        )
    pinned = queued = 0
    for asset_id in list(dict.fromkeys(asset_ids))[:MAX_PIN_ASSETS]:
        asset = _load_asset(db, asset_type, asset_id)
        if asset is None:
            continue
        before = _entry(db, asset_type, asset_id)
        before_state = before.state if before is not None else None
        before_stale = before is not None and before.state == "downloading" and _stale_download(before)
        result = _ensure(db, asset, reason="pinned", pin=True, wait=False, user_id=user.id if user else None)
        if result is None:
            continue
        if result.state == "downloading" and (before_state != "downloading" or before_stale):
            queued += 1
        else:
            pinned += 1
    return PinResult(pinned=pinned, queued=queued)


def pin(db: Session, asset_type: str, asset_ids: Collection[uuid.UUID], *, user: User) -> int:
    """Pin files in the cache: never removed by ordinary eviction. Pinning a file that isn't cached queues its
    download. Returns how many files are pinned (local files and files too large to cache aren't)."""
    return pin_assets(db, asset_type, asset_ids, user=user).total


def unpin(db: Session, asset_type: str, asset_ids: Collection[uuid.UUID], *, user: User) -> int:
    """Unpin files: they stay cached as ordinary entries (a pin that never downloaded is dropped). Returns how many
    were unpinned."""
    ids = list(dict.fromkeys(asset_ids))
    if not ids:
        return 0
    cfg = settings(db)
    now = utcnow()
    count = 0
    for row in db.scalars(select(CacheEntry).where(CacheEntry.asset_type == asset_type, CacheEntry.asset_id.in_(ids),
                                                   CacheEntry.pinned.is_(True))):  # fmt: skip
        count += 1
        row.pinned, row.pinned_by_id, row.pinned_at = False, None, None
        row.expires_at = now + timedelta(days=cfg.expiration_days) if cfg.expiration_days else None
        if row.state == "failed":
            db.delete(row)
    db.flush()
    return count


# --- invalidation and eviction ------------------------------------------------------------------------------------


def invalidate(db: Session, asset_type: str, asset_id: uuid.UUID) -> None:
    """The source changed (its ETag or version differs): drop the cached copy. A pinned file stays pinned and is
    downloaded again."""
    from sonara.worker import dispatch

    entry = _entry(db, asset_type, asset_id)
    if entry is None:
        return
    path = path_of(entry)
    if entry.pinned:
        entry.state, entry.created_at, entry.source_etag, entry.source_version = (
            "downloading",
            utcnow(),
            None,
            None,
        )
        db.flush()
        dispatch.enqueue_after_commit(db, "storage.cache_fetch", queue="default", asset_type=asset_type,
                                      asset_id=str(asset_id), reason="pinned")  # fmt: skip
    else:
        db.delete(entry)
        db.flush()
    _remove_file(path)


def repoint(db: Session, audio: AudioFile) -> None:
    """An audio file's primary copy moved with the same bytes (a verified migration switched it): its cached copy
    stays, now pointing at the new primary (so the old location can be deleted), or is dropped when the new primary
    is on this server (the cache never holds local files)."""
    entry = _entry(db, "audio", audio.id)
    if entry is None:
        return
    root = db.get(LibraryRoot, audio.library_root_id)
    if root is None or not root.path.startswith(REMOTE_ROOT_PREFIX):
        path = path_of(entry)
        db.delete(entry)
        db.flush()
        _remove_file(path)
        return
    entry.source_location_id = root.storage_location_id
    entry.source_key = audio.relative_path
    entry.source_etag = audio.object_etag
    entry.source_version = audio.object_version
    db.flush()


def used_bytes(db: Session, *, exclude: uuid.UUID | None = None) -> int:
    """Bytes the cache holds or has reserved (ready and downloading entries)."""
    stmt = select(func.coalesce(func.sum(CacheEntry.size_bytes), 0)).where(
        CacheEntry.state.in_(("ready", "downloading"))
    )
    if exclude is not None:
        stmt = stmt.where(CacheEntry.id != exclude)
    return int(db.scalar(stmt) or 0)


def _deficit(db: Session, cfg: StorageCacheSettings, needed: int, *, exclude: uuid.UUID | None = None) -> int:
    """Bytes to free so ``needed`` more fit under ``max_size_gb`` and above ``min_free_gb`` of free disk."""
    over_size = used_bytes(db, exclude=exclude) + needed - max_bytes(cfg)
    free = disk_free()
    over_free = _min_free(cfg) + needed - free if free is not None else 0
    return max(0, over_size, over_free)


def _remove_entries(db: Session, rows: Iterable[tuple[uuid.UUID, str, int | None]]) -> tuple[int, int]:
    rows = list(rows)
    if not rows:
        return 0, 0
    db.execute(delete(CacheEntry).where(CacheEntry.id.in_([r[0] for r in rows])))
    db.flush()
    freed = 0
    for _id, rel, size in rows:
        with contextlib.suppress(PathNotAllowed):
            _remove_file(safe_join(cache_root(), rel))
        freed += int(size or 0)
    return len(rows), freed


def _order(cfg: StorageCacheSettings) -> list[Any]:
    recency = func.coalesce(CacheEntry.last_access_at, CacheEntry.created_at).asc()
    # files no policy keeps first, then a policy's files from its lowest priority (highest number) up
    tier = [CacheEntry.policy_id.is_not(None).asc(), CachePolicy.priority.desc().nulls_first()]
    if cfg.eviction == "lfu":
        return [*tier, CacheEntry.hits.asc(), recency, CacheEntry.id]
    return [*tier, recency, CacheEntry.id]


def _evict(db: Session, *, needed_bytes: int, include_pinned: bool, exclude: uuid.UUID | None = None) -> EvictionResult:  # fmt: skip
    flush_access(db)
    cfg = settings(db)
    now = utcnow()
    pins = [] if include_pinned else [CacheEntry.pinned.is_(False)]
    expired = db.execute(
        select(CacheEntry.id, CacheEntry.relative_path, CacheEntry.size_bytes)
        .where(CacheEntry.state == "ready", CacheEntry.expires_at.is_not(None), CacheEntry.expires_at <= now, *pins)
        .with_for_update(skip_locked=True)
    ).all()  # fmt: skip
    evicted, freed = _remove_entries(db, [(r[0], r[1], r[2]) for r in expired])
    deficit = _deficit(db, cfg, needed_bytes, exclude=exclude)
    while deficit > 0:
        batch = db.execute(
            select(CacheEntry.id, CacheEntry.relative_path, CacheEntry.size_bytes)
            .outerjoin(CachePolicy, CachePolicy.id == CacheEntry.policy_id)
            .where(CacheEntry.state == "ready", *pins, *([CacheEntry.id != exclude] if exclude else []))
            .order_by(*_order(cfg)).limit(100).with_for_update(of=CacheEntry, skip_locked=True)
        ).all()  # fmt: skip
        if not batch:
            break
        chosen: list[tuple[uuid.UUID, str, int | None]] = []
        for entry_id, rel, size in batch:
            chosen.append((entry_id, rel, size))
            deficit -= int(size or 0)
            if deficit <= 0:
                break
        n, f = _remove_entries(db, chosen)
        evicted, freed = evicted + n, freed + f
    if evicted:
        logger.info("cache files evicted", extra={"evicted": evicted, "freed_bytes": freed})
    return EvictionResult(evicted=evicted, freed_bytes=freed)


def evict(db: Session, *, needed_bytes: int = 0, include_pinned: bool = False) -> EvictionResult:
    """Make the cache fit its limits with ``needed_bytes`` to spare: expired files first, then by the ``eviction``
    setting (files no policy keeps before policy files). Pinned files only with ``include_pinned``."""
    return _evict(db, needed_bytes=needed_bytes, include_pinned=include_pinned)


def remove(db: Session, entry_ids: Collection[uuid.UUID]) -> EvictionResult:
    """Remove these entries, pinned ones included (a person chose them). Downloads in progress are left alone."""
    rows = db.execute(select(CacheEntry.id, CacheEntry.relative_path, CacheEntry.size_bytes)
                      .where(CacheEntry.id.in_(list(entry_ids)), CacheEntry.state != "downloading")).all()  # fmt: skip
    n, freed = _remove_entries(db, [(r[0], r[1], r[2]) for r in rows])
    return EvictionResult(evicted=n, freed_bytes=freed)


def clear(db: Session, *, include_pinned: bool = False) -> EvictionResult:
    """Remove every cached file that isn't pinned (or every file with ``include_pinned``)."""
    stmt = select(CacheEntry.id, CacheEntry.relative_path, CacheEntry.size_bytes).where(
        CacheEntry.state != "downloading"
    )
    if not include_pinned:
        stmt = stmt.where(CacheEntry.pinned.is_(False))
    rows = db.execute(stmt.with_for_update(skip_locked=True)).all()
    n, freed = _remove_entries(db, [(r[0], r[1], r[2]) for r in rows])
    return EvictionResult(evicted=n, freed_bytes=freed)


# --- threshold ----------------------------------------------------------------------------------------------------


def check_threshold(db: Session) -> bool:
    """``storage.cache_threshold_reached`` (and a notification to administrators) when the cache crosses 90% of
    ``max_size_gb`` or free disk drops below ``min_free_gb``: once per crossing, re-armed below 80% with enough free
    space. Returns whether it fired now."""
    cfg = settings(db)
    limit = max_bytes(cfg)
    used = used_bytes(db)
    free = disk_free()
    percent = round(used * 100 / limit, 1) if limit else 0.0
    low = free is not None and _min_free(cfg) > 0 and free < _min_free(cfg)
    try:
        r = get_redis()
        if percent >= THRESHOLD_PERCENT or low:
            first = bool(r.set(_THRESHOLD_KEY, "1", nx=True))
        else:
            if percent < REARM_PERCENT:
                r.delete(_THRESHOLD_KEY)
            return False
    except Exception:
        return False
    if not first:
        return False
    from sonara.services import hooks, notifications

    hooks.emit(db, "storage.cache_threshold_reached",
               {"used_bytes": used, "max_bytes": limit, "percent": percent, "free_bytes": free})  # fmt: skip
    order = "least often" if cfg.eviction == "lfu" else "least recently"
    body = (f"It holds {_human(used)} of {_human(limit)} ({percent:g}%)"
            + (f", and only {_human(free)} of disk space is free" if free is not None and low else "")
            + f". Sonara removes the {order} used files that aren't pinned to make room; raise the limit in "
            "Settings → Storage → Cache if this happens often.")  # fmt: skip
    notifications.notify_permission(db, "storage.manage", "system", "The storage cache is almost full", body,
                                    data={"used_bytes": used, "max_bytes": limit}, group_key="storage-cache-threshold")  # fmt: skip
    return True


def _human(size: int | None) -> str:
    value = float(size or 0)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


# --- reconcile ----------------------------------------------------------------------------------------------------


def reconcile(db: Session) -> dict[str, int]:
    """Make the index and the folder agree (after a restart, or a crash): downloads whose worker died are reset,
    entries whose file is gone are dropped (pinned ones are fetched again), files with no entry are deleted (only
    inside the cache folder, never elsewhere), entries whose source changed or went away are dropped, and failed
    entries nobody pinned are forgotten after a day."""
    from sonara.worker import dispatch

    now = utcnow()
    counts = {"reset": 0, "missing": 0, "orphans": 0, "stale": 0, "forgotten": 0}
    root = cache_root()
    # 1. downloads whose worker is gone (no lock, older than a worker may run)
    stale = db.execute(select(CacheEntry.id, CacheEntry.asset_type, CacheEntry.asset_id, CacheEntry.relative_path)
                       .where(CacheEntry.state == "downloading",
                              CacheEntry.created_at < now - timedelta(seconds=STALE_DOWNLOAD_S))).all()  # fmt: skip
    reset = [r for r in stale if not _locked(r[1], r[2])]
    if reset:
        db.execute(update(CacheEntry).where(CacheEntry.id.in_([r[0] for r in reset]),
                                            CacheEntry.state == "downloading").values(state="failed"))  # fmt: skip
        for r in reset:
            with contextlib.suppress(OSError, PathNotAllowed):
                safe_join(root, r[3] + ".part").unlink(missing_ok=True)
    counts["reset"] = len(reset)
    # 2. ready entries whose file is gone (no row locks: this runs next to downloads)
    ready = db.execute(select(CacheEntry.id, CacheEntry.relative_path, CacheEntry.pinned, CacheEntry.asset_type,
                              CacheEntry.asset_id).where(CacheEntry.state == "ready")).all()  # fmt: skip
    gone: list[uuid.UUID] = []
    refetch: list[tuple[uuid.UUID, str, uuid.UUID]] = []
    for entry_id, rel, pinned, asset_type, asset_id in ready:
        try:
            if safe_join(root, rel).is_file():
                continue
        except PathNotAllowed:
            pass
        if pinned:
            refetch.append((entry_id, asset_type, asset_id))
        else:
            gone.append(entry_id)
    counts["missing"] = len(gone) + len(refetch)
    if gone:
        db.execute(delete(CacheEntry).where(CacheEntry.id.in_(gone), CacheEntry.state == "ready"))
    for entry_id, asset_type, asset_id in refetch:
        changed = db.execute(update(CacheEntry).where(CacheEntry.id == entry_id, CacheEntry.state == "ready")
                             .values(state="downloading", created_at=now)).rowcount  # type: ignore[attr-defined]  # fmt: skip
        if changed:
            dispatch.enqueue_after_commit(db, "storage.cache_fetch", queue="default", asset_type=asset_type,
                                          asset_id=str(asset_id), reason="pinned")  # fmt: skip
    db.flush()
    # 3. entries whose source changed or went away
    counts["stale"] = _drop_stale(db)
    # 4. failed entries nobody pinned
    counts["forgotten"] = int(db.execute(delete(CacheEntry).where(
        CacheEntry.state == "failed", CacheEntry.pinned.is_(False),
        CacheEntry.created_at < now - timedelta(seconds=FAILED_KEEP_S))).rowcount or 0)  # type: ignore[attr-defined]  # fmt: skip
    db.flush()
    # 5. files with no entry
    counts["orphans"] = _delete_orphans(db, root)
    return counts


def _drop_stale(db: Session) -> int:
    """Audio entries whose file row is gone, whose library isn't remote any more, or whose ETag changed; videos and
    artwork whose row is gone or that moved back to Sonara's own folders."""
    stale_audio = db.execute(
        select(CacheEntry.id, CacheEntry.asset_id, CacheEntry.pinned, CacheEntry.relative_path, AudioFile.id)
        .outerjoin(AudioFile, AudioFile.id == CacheEntry.asset_id)
        .outerjoin(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
        .where(CacheEntry.asset_type == "audio", CacheEntry.state == "ready",
               or_(AudioFile.id.is_(None), not_(LibraryRoot.path.startswith(REMOTE_ROOT_PREFIX)),
                   and_(CacheEntry.source_etag.is_not(None), AudioFile.object_etag.is_not(None),
                        CacheEntry.source_etag != AudioFile.object_etag)))
    ).all()  # fmt: skip
    drop: list[tuple[uuid.UUID, str, int | None]] = []
    refetched = 0
    for entry_id, asset_id, pinned, rel, audio_id in stale_audio:
        if pinned and audio_id is not None:
            audio = db.get(AudioFile, audio_id)
            if audio is not None and audio.library_root.path.startswith(REMOTE_ROOT_PREFIX):
                invalidate(db, "audio", asset_id)  # changed: fetched again, still pinned
                refetched += 1
                continue
        drop.append((entry_id, rel, None))
    for model, column in ((VideoFile, VideoFile.storage_location_id), (Artwork, Artwork.storage_location_id)):
        asset_type = "video" if model is VideoFile else "artwork"
        rows = db.execute(
            select(CacheEntry.id, CacheEntry.relative_path)
            .outerjoin(model, model.id == CacheEntry.asset_id)
            .where(CacheEntry.asset_type == asset_type, or_(model.id.is_(None), column.is_(None)))
        ).all()  # fmt: skip
        drop.extend((r[0], r[1], None) for r in rows)
    n, _ = _remove_entries(db, drop)
    return n + refetched


def _delete_orphans(db: Session, root: Path) -> int:
    if not root.is_dir():
        return 0
    real_root = Path(os.path.realpath(root))
    rows = db.execute(
        select(CacheEntry.relative_path, CacheEntry.state, CacheEntry.asset_type, CacheEntry.asset_id)
    ).all()
    known = {r[0] for r in rows if r[1] in ("ready", "downloading")}
    downloading = {r[0]: (r[2], r[3]) for r in rows if r[1] == "downloading"}
    cutoff = time.time() - ORPHAN_GRACE_S
    removed = 0
    for dirpath, dirnames, filenames in os.walk(real_root, topdown=False, followlinks=False):
        current = Path(dirpath)
        if not is_within(Path(os.path.realpath(current)), real_root):
            continue
        for name in filenames:
            full = current / name
            rel = full.relative_to(real_root).as_posix()
            if rel in known:
                continue
            if rel.endswith(".part") and rel[: -len(".part")] in downloading:
                asset_type, asset_id = downloading[rel[: -len(".part")]]
                if _locked(asset_type, asset_id):
                    continue
            try:
                if full.lstat().st_mtime > cutoff:
                    continue  # just written: a download or an adoption about to be recorded
                full.unlink()  # a symbolic link is removed itself, never what it points to
                removed += 1
            except OSError:
                continue
        if current != real_root:
            for d in dirnames:
                with contextlib.suppress(OSError):
                    (current / d).rmdir()  # only when empty
    if removed:
        logger.info("orphaned cache files removed", extra={"removed": removed})
    return removed


# --- policies and prefetch ----------------------------------------------------------------------------------------

POLICY_KINDS = ("frequent", "favorites", "playlist", "artist", "album", "recent")
TARGET_KINDS = {"playlist": "playlist", "artist": "artist", "album": "album"}
DEFAULT_PARAMS = {"min_plays": 5, "days": 30, "limit": 200}


def _param(policy: CachePolicy, name: str, default: int | None) -> int | None:
    value = (policy.params or {}).get(name, default)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return default


def _user_param(policy: CachePolicy) -> uuid.UUID | None:
    raw = (policy.params or {}).get("user_id")
    try:
        return uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None


def policy_track_ids(db: Session, policy: CachePolicy) -> list[uuid.UUID]:
    """The tracks a policy asks for, most wanted first (``limit`` applies here, before local files are skipped).

    * ``frequent``: played at least ``min_plays`` times in the last ``days`` days, most played first;
    * ``recent``: played in the last ``days`` days, most recent first;
    * ``favorites``: liked by ``params.user_id``, or (without it) by anyone, most liked first, then most recently;
    * ``playlist``, ``artist``, ``album``: the target's tracks in order (an artist's own tracks and the tracks of
      albums credited to them)."""
    kind = policy.kind
    limit_default = (
        DEFAULT_PARAMS["limit"] if kind in ("frequent", "recent", "favorites") else MAX_POLICY_ITEMS
    )
    limit = min(_param(policy, "limit", limit_default) or limit_default, MAX_POLICY_ITEMS)
    user_id = _user_param(policy)
    days = _param(policy, "days", DEFAULT_PARAMS["days"]) or DEFAULT_PARAMS["days"]
    since = utcnow() - timedelta(days=days)
    stmt: Any
    if kind == "frequent":
        plays = func.count().label("plays")
        stmt = (select(ListeningEvent.track_id, plays)
                .where(ListeningEvent.counted.is_(True), ListeningEvent.started_at >= since,
                       ListeningEvent.track_id.is_not(None),
                       ListeningEvent.origin.is_(None),  # plays here, never imported history (Phase 38)
                       *([ListeningEvent.user_id == user_id] if user_id else []))
                .group_by(ListeningEvent.track_id)
                .having(func.count() >= (_param(policy, "min_plays", DEFAULT_PARAMS["min_plays"]) or 1))
                .order_by(plays.desc(), ListeningEvent.track_id))  # fmt: skip
    elif kind == "recent":
        last = func.max(UserTrackStatistics.last_played_at).label("last")
        stmt = (select(UserTrackStatistics.track_id, last)
                .where(UserTrackStatistics.last_played_at >= since,
                       *([UserTrackStatistics.user_id == user_id] if user_id else []))
                .group_by(UserTrackStatistics.track_id).order_by(last.desc(), UserTrackStatistics.track_id))  # fmt: skip
    elif kind == "favorites":
        likes = func.count().label("likes")
        stmt = (select(Favorite.entity_id, likes, func.max(Favorite.created_at))
                .where(Favorite.entity_type == "track", *([Favorite.user_id == user_id] if user_id else []))
                .group_by(Favorite.entity_id)
                .order_by(likes.desc(), func.max(Favorite.created_at).desc(), Favorite.entity_id))  # fmt: skip
    elif kind == "playlist" and policy.target_id:
        stmt = (select(PlaylistEntry.track_id)
                .where(PlaylistEntry.playlist_id == policy.target_id, PlaylistEntry.track_id.is_not(None))
                .order_by(PlaylistEntry.position))  # fmt: skip
    elif kind == "album" and policy.target_id:
        stmt = (select(Track.id).where(Track.album_id == policy.target_id)
                .order_by(Track.disc_number.nulls_last(), Track.track_number.nulls_last(), Track.id))  # fmt: skip
    elif kind == "artist" and policy.target_id:
        stmt = (select(Track.id)
                .where(or_(Track.id.in_(select(TrackArtist.track_id).where(TrackArtist.artist_id == policy.target_id)),
                           Track.album_id.in_(select(Album.id).where(Album.album_artist_id == policy.target_id))))
                .order_by(Track.album_id, Track.disc_number.nulls_last(), Track.track_number.nulls_last(), Track.id))  # fmt: skip
    else:
        return []
    ids: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for row in db.execute(stmt.limit(limit * 2 if kind == "playlist" else limit)):
        track_id = row[0]
        if track_id is None or track_id in seen:
            continue
        seen.add(track_id)
        ids.append(track_id)
        if len(ids) >= limit:
            break
    return ids


@dataclass
class _Candidate:
    audio_id: uuid.UUID
    size: int
    location_id: uuid.UUID
    etag: str | None


def _candidates(db: Session, policy: CachePolicy) -> list[_Candidate]:
    """The remote primary files of a policy's tracks, in its order."""
    track_ids = policy_track_ids(db, policy)
    if not track_ids:
        return []
    rows = db.execute(
        select(Track.id, AudioFile.id, AudioFile.size_bytes, LibraryRoot.storage_location_id, AudioFile.object_etag)
        .join(AudioFile, AudioFile.id == Track.primary_audio_file_id)
        .join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
        .where(Track.id.in_(track_ids), AudioFile.status == "present",
               LibraryRoot.path.startswith(REMOTE_ROOT_PREFIX),
               *([LibraryRoot.storage_location_id == policy.location_id] if policy.location_id else []))
    ).all()  # fmt: skip
    by_track = {r[0]: _Candidate(r[1], int(r[2] or 0), r[3], r[4]) for r in rows}
    return [by_track[t] for t in track_ids if t in by_track]


@dataclass
class _PrefetchState:
    remaining: int
    budget: dict[uuid.UUID, int | None] = field(default_factory=dict)
    queued: int = 0
    keep: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)  # entry id → policy id
    wanted: set[uuid.UUID] = field(default_factory=set)


def _capacity(db: Session, cfg: StorageCacheSettings) -> int:
    """Bytes the cache may hold: ``max_size_gb``, or less when free disk would drop below ``min_free_gb``."""
    used = used_bytes(db)
    free = disk_free()
    cap = max_bytes(cfg)
    if free is not None:
        cap = min(cap, used + free - _min_free(cfg))
    return max(0, cap)


def prefetch(db: Session) -> int:
    """Queue downloads of what the enabled policies ask for, highest priority (lowest number) first: only remote
    files, within each location's daily background budget and the cache's room. Stops when the cache would be full
    of pinned files and higher-priority policy files. Policy files already cached are marked as kept (evicted after
    other files, and not expired while wanted). Returns how many downloads were queued."""
    cfg = settings(db)
    if not cfg.enabled:
        return 0
    if background.blocked_reason(db, "cache_warming") is not None:
        return 0  # paused, outside its window or remote streams are active: the next run tries again
    policies = list(db.scalars(select(CachePolicy).where(CachePolicy.enabled.is_(True))
                               .order_by(CachePolicy.priority, CachePolicy.created_at, CachePolicy.id)))  # fmt: skip
    pinned_bytes = int(db.scalar(select(func.coalesce(func.sum(CacheEntry.size_bytes), 0))
                                 .where(CacheEntry.pinned.is_(True), CacheEntry.state.in_(("ready", "downloading")))) or 0)  # fmt: skip
    state = _PrefetchState(remaining=_capacity(db, cfg) - pinned_bytes)
    locations: dict[uuid.UUID, StorageLocation | None] = {}
    full = False
    for policy in policies:
        if full:
            break
        candidates = _candidates(db, policy)
        existing = {e.asset_id: e for e in db.scalars(select(CacheEntry).where(
            CacheEntry.asset_type == "audio", CacheEntry.asset_id.in_([c.audio_id for c in candidates])))}  # fmt: skip
        for cand in candidates:
            if cand.audio_id in state.wanted:
                continue
            state.wanted.add(cand.audio_id)
            entry = existing.get(cand.audio_id)
            if entry is not None and entry.pinned:
                continue  # counted with the pins
            if state.remaining - cand.size < 0:
                full = True
                break
            state.remaining -= cand.size
            if (
                entry is not None
                and entry.state == "ready"
                and entry.source_etag == cand.etag
                and _file_ok(entry)
            ):
                state.keep[entry.id] = policy.id
                continue
            if entry is not None and entry.state == "downloading" and not _stale_download(entry):
                continue
            if cand.size > cfg.max_item_mb * MB or state.queued >= MAX_PREFETCH_QUEUE:
                continue
            if cand.location_id not in locations:
                locations[cand.location_id] = db.get(StorageLocation, cand.location_id)
            location = locations[cand.location_id]
            if location is None or not _location_ok(location) or not _automatic(cfg, location, on_play=False):
                continue
            if not _prefetch_budget(db, state, location, cand.size):
                continue
            audio = db.get(AudioFile, cand.audio_id)
            if audio is None:
                continue
            queued = _ensure(db, audio, reason=f"prefetch:{policy.kind}", wait=False, policy_id=policy.id)
            if queued is not None and queued.state == "downloading":
                state.queued += 1
                if state.budget.get(location.id) is not None:
                    state.budget[location.id] = int(state.budget[location.id] or 0) - cand.size
    _mark_kept(db, cfg, state.keep)
    if state.queued:
        logger.info("cache prefetch queued", extra={"queued": state.queued})
    return state.queued


def _prefetch_budget(db: Session, state: _PrefetchState, location: StorageLocation, size: int) -> bool:
    if location.background_restricted:
        return False
    if location.id not in state.budget:
        budget = config.settings(db).background_fetch_daily_gb * GB
        state.budget[location.id] = budget - usage.fetched_today(location.id) if budget else None
    left = state.budget[location.id]
    return left is None or size <= left


def _mark_kept(db: Session, cfg: StorageCacheSettings, keep: dict[uuid.UUID, uuid.UUID]) -> None:
    now = utcnow()
    expires = now + timedelta(days=cfg.expiration_days) if cfg.expiration_days else None
    by_policy: dict[uuid.UUID, list[uuid.UUID]] = {}
    for entry_id, policy_id in keep.items():
        by_policy.setdefault(policy_id, []).append(entry_id)
    for policy_id, ids in by_policy.items():
        db.execute(update(CacheEntry).where(CacheEntry.id.in_(ids))
                   .values(policy_id=policy_id, expires_at=func.greatest(CacheEntry.expires_at, expires)))  # fmt: skip
    stmt = update(CacheEntry).where(CacheEntry.policy_id.is_not(None), CacheEntry.state == "ready")
    if keep:
        stmt = stmt.where(CacheEntry.id.not_in(list(keep)))
    db.execute(stmt.values(policy_id=None))  # no policy wants these any more: ordinary entries again
    db.flush()


def requeue_pinned(db: Session) -> int:
    """Queue again the pinned files that aren't cached (failed downloads, lost queue messages)."""
    cfg = settings(db)
    if not cfg.enabled:
        return 0
    cutoff = utcnow() - timedelta(seconds=STALE_DOWNLOAD_S)
    rows = list(db.scalars(select(CacheEntry).where(
        CacheEntry.pinned.is_(True),
        or_(CacheEntry.state == "failed", and_(CacheEntry.state == "downloading", CacheEntry.created_at < cutoff)))
        .limit(MAX_PREFETCH_QUEUE)))  # fmt: skip
    queued = 0
    for row in rows:
        asset = _load_asset(db, row.asset_type, row.asset_id)
        if asset is None:
            db.delete(row)
            continue
        result = _ensure(db, asset, reason="pinned", pin=True, wait=False)
        if result is not None and result.state == "downloading":
            queued += 1
    db.flush()
    return queued


def maintain() -> dict[str, int]:
    """``storage.cache_maintain``: flush accesses, reconcile, expire and shrink (``auto_cleanup``), queue pinned
    files that aren't cached, prefetch (``prefetch``), and check the threshold. One run at a time."""
    if not _first(_MAINTAIN_KEY, 1800):
        return {"skipped": 1}
    counts: dict[str, int] = {}
    try:
        with session_scope() as db:
            counts["flushed"] = flush_access(db)
        with session_scope() as db:
            counts.update(reconcile(db))
        with session_scope() as db:
            cfg = settings(db)
            if cfg.auto_cleanup:
                result = evict(db)
                counts["evicted"], counts["freed_bytes"] = result.evicted, result.freed_bytes
        with session_scope() as db:
            counts["requeued"] = requeue_pinned(db)
        with session_scope() as db:
            cfg = settings(db)
            counts["prefetched"] = prefetch(db) if cfg.enabled and cfg.prefetch else 0
        with session_scope() as db:
            counts["threshold"] = int(check_threshold(db))
    finally:
        with contextlib.suppress(Exception):
            get_redis().delete(_MAINTAIN_KEY)
    return counts


# --- read models (API) --------------------------------------------------------------------------------------------


def hit_ratio(db: Session, *, days: int = 7) -> float | None:
    """Cache hits / (hits + misses) over the last ``days`` days, all locations (today's unflushed counts too)."""
    since = utcnow().date() - timedelta(days=max(1, days) - 1)
    hits, misses = db.execute(
        select(func.coalesce(func.sum(StorageUsageRecord.cache_hits), 0),
               func.coalesce(func.sum(StorageUsageRecord.cache_misses), 0))
        .where(StorageUsageRecord.day >= since)
    ).one()  # fmt: skip
    hits, misses = int(hits or 0), int(misses or 0)
    for location_id in db.scalars(select(StorageLocation.id)):
        pending = usage.pending(location_id)
        hits += pending.get("cache_hits", 0)
        misses += pending.get("cache_misses", 0)
    total = hits + misses
    return round(hits / total, 4) if total else None


def summary(db: Session) -> dict[str, Any]:
    cfg = settings(db)
    counts = db.execute(
        select(func.count(), func.count().filter(CacheEntry.pinned.is_(True)),
               func.count().filter(CacheEntry.state == "downloading"),
               func.coalesce(func.sum(CacheEntry.size_bytes).filter(CacheEntry.state == "ready"), 0))
    ).one()  # fmt: skip
    return {"enabled": cfg.enabled, "used_bytes": int(counts[3] or 0), "max_bytes": max_bytes(cfg),
            "free_bytes": disk_free(), "entries": int(counts[0] or 0), "pinned": int(counts[1] or 0),
            "downloading": int(counts[2] or 0), "hit_ratio_7d": hit_ratio(db)}  # fmt: skip


def track_ids_for(db: Session, *, track_ids: Collection[uuid.UUID] = (), album_id: uuid.UUID | None = None,
                  artist_id: uuid.UUID | None = None, playlist_id: uuid.UUID | None = None) -> list[uuid.UUID]:  # fmt: skip
    """Tracks named directly or through an album, artist or playlist (for pinning)."""
    ids: list[uuid.UUID] = list(track_ids)
    for kind, target in (("album", album_id), ("artist", artist_id), ("playlist", playlist_id)):
        if target is not None:
            ids.extend(
                policy_track_ids(
                    db, CachePolicy(kind=kind, target_id=target, params={"limit": MAX_PIN_ASSETS})
                )
            )
    return list(dict.fromkeys(ids))[:MAX_PIN_ASSETS]


def primary_files(db: Session, track_ids: Collection[uuid.UUID]) -> list[uuid.UUID]:
    if not track_ids:
        return []
    rows = db.execute(
        select(Track.id, Track.primary_audio_file_id).where(Track.id.in_(list(track_ids)))
    ).all()
    by_track: dict[uuid.UUID, uuid.UUID] = {r[0]: r[1] for r in rows if r[1] is not None}
    return [by_track[t] for t in track_ids if t in by_track]


__all__ = [
    "CacheDisabled",
    "EvictionResult",
    "PinResult",
    "adopt",
    "check_threshold",
    "clear",
    "ensure",
    "evict",
    "flush_access",
    "invalidate",
    "lookup",
    "maintain",
    "pin",
    "pin_assets",
    "prefetch",
    "reconcile",
    "record_access",
    "remove",
    "repoint",
    "run_fetch",
    "summary",
    "unpin",
    "wants_cache",
]
