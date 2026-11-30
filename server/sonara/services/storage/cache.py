"""The local cache of remote media (contract §8). STUB: the cache builder replaces this module with the real cache
(``data_dir/cache/storage``, ``cache_entries``, policies, pinning, eviction); the signatures stay exactly these.

Until then nothing is cached: :func:`lookup` finds nothing, :func:`ensure` and :func:`adopt` keep nothing,
:func:`wants_cache` is False (so ``media.local_file`` stages remote files and deletes them afterwards), and pinning
answers :class:`NotSupported`.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from sonara.models import AudioFile, CacheEntry, StorageLocation, User
from sonara.services.storage.base import NotSupported


@dataclass(frozen=True)
class EvictionResult:
    evicted: int
    freed_bytes: int


def lookup(
    db: Session, asset_type: str, asset_id: uuid.UUID, *, source_etag: str | None = None
) -> Path | None:
    """The cached file of an asset when it's ready and fresh (counts a hit or a miss)."""
    return None


def record_access(db: Session, asset_type: str, asset_id: uuid.UUID) -> None:
    """Something was played or read (cheap)."""


def ensure(
    db: Session, audio: AudioFile, *, reason: str, pin: bool = False, wait: bool = False
) -> CacheEntry | None:
    """Download an audio file into the cache (or enqueue ``storage.cache_fetch`` when ``wait`` is False)."""
    return None


def adopt(db: Session, audio: AudioFile, path: Path, *, reason: str) -> CacheEntry | None:
    """Keep a file just downloaded for staging as the cache copy (it's moved into the cache); None: not kept."""
    return None


def pin(db: Session, asset_type: str, asset_ids: Collection[uuid.UUID], *, user: User) -> int:
    raise NotSupported("The storage cache isn't available on this server yet.")


def unpin(db: Session, asset_type: str, asset_ids: Collection[uuid.UUID], *, user: User) -> int:
    raise NotSupported("The storage cache isn't available on this server yet.")


def invalidate(db: Session, asset_type: str, asset_id: uuid.UUID) -> None:
    """The source changed (its ETag or version differs): drop the cached copy."""


def evict(db: Session, *, needed_bytes: int = 0, include_pinned: bool = False) -> EvictionResult:
    return EvictionResult(evicted=0, freed_bytes=0)


def wants_cache(db: Session, location: StorageLocation) -> bool:
    """Whether files read from ``location`` should be kept in the cache (its ``cache_policy`` and the settings)."""
    return False
