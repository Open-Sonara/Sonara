"""Archived files on a storage location: the copies duplicate merges move out of a library, and compilation
originals that were archived (content type ``archived``).

They're first moved to their local folder as before. When a ``place`` rule routes ``archived`` content to a location,
:func:`offload` uploads the file there (verified) under ``archived/…`` and removes the local file; when nothing is
routed, or the upload fails, the file simply stays in its local folder. :func:`fetch` brings one back (a restore);
:func:`discard` deletes the remote object afterwards (audited).
"""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath

from sqlalchemy.orm import Session

from sonara.core.paths import sanitize_component
from sonara.models import StorageLocation, User
from sonara.services.storage import objects, registry, routing
from sonara.services.storage.base import ObjectNotFound, StorageError
from sonara.services.storage.jobs import common

logger = logging.getLogger("sonara.storage.archive")

PREFIX = "archived"


def _key(parts: list[str]) -> str:
    clean = [sanitize_component(p, fallback="file") for p in parts if p]
    return str(PurePosixPath(PREFIX, *clean))


def offload(db: Session, path: Path, *, key_parts: list[str]) -> tuple[StorageLocation, str] | None:
    """Send a just-archived local file to the ``archived`` location, if one is routed. Returns the location and key
    (the local file is gone then), or None (it stays local)."""
    try:
        size = path.stat().st_size
    except OSError:
        return None
    location = routing.choose_location(db, routing.RouteContext(content_type="archived", size_bytes=size),
                                       default=None)  # fmt: skip
    if location is None:
        return None
    try:
        key = common.free_key(registry.adapter_for(db, location), _key(key_parts))
        objects.put_file(db, location, key, path, if_none_match=True)
    except Exception as exc:
        logger.warning("archived file kept locally: upload failed",
                       extra={"location_id": str(location.id), "error": type(exc).__name__})  # fmt: skip
        return None
    path.unlink(missing_ok=True)
    return location, key


def fetch(db: Session, location: StorageLocation, key: str, target: Path) -> None:
    """Download an archived file to ``target`` (verified; atomic)."""
    objects.get_to_file(db, location, key, target)


def discard(db: Session, location: StorageLocation, key: str, *, actor: User | None, reason: str,
            size: int | None = None) -> None:  # fmt: skip
    """Delete an archived object that was restored (audited); a missing object is fine."""
    try:
        objects.delete(db, location, key, actor=actor, reason=reason, size=size)
    except ObjectNotFound:
        pass
    except StorageError as exc:
        logger.warning("restored archive object not deleted", extra={"location_id": str(location.id),
                                                                     "error": exc.code})  # fmt: skip


__all__ = ["discard", "fetch", "offload"]
