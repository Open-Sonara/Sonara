"""The storage detail of a track (``TrackStorage``, contract §13) answered by the copy and restore routes.

``GET /tracks/{id}/storage`` belongs to the stream builder (``media.storage_detail``); when that function exists it's
used, so every route answers the same shape. Otherwise this module builds it from the same data: the primary copy,
the stored copies, restore states (only what the provider reported) and the cache entry.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AudioFile, CacheEntry, MediaAssetLocation, StorageLocation, StorageProvider, User
from sonara.services.storage import media


def track_storage(db: Session, audio: AudioFile, *, actor: User | None) -> dict[str, Any]:
    builder = getattr(media, "storage_detail", None)
    if builder is not None:
        result: dict[str, Any] = builder(db, audio, actor=actor)
        return result
    return _detail(db, audio)


def _location(db: Session, location: StorageLocation) -> dict[str, Any]:
    provider = db.get(StorageProvider, location.provider_id)
    return {"id": str(location.id), "name": location.name, "tier": location.tier,
            "kind": provider.kind if provider else "local"}  # fmt: skip


def _detail(db: Session, audio: AudioFile) -> dict[str, Any]:
    from sonara.services.storage.jobs import restore

    primary = next(c for c in media.copies(db, audio, purpose="verify") if c.role == "primary")
    pending = restore.pending_primary(audio)
    rows = list(db.scalars(select(MediaAssetLocation).where(MediaAssetLocation.asset_type == "audio",
                                                            MediaAssetLocation.asset_id == audio.id,
                                                            MediaAssetLocation.state != "deleted")
                           .order_by(MediaAssetLocation.created_at)))  # fmt: skip
    copies: list[dict[str, Any]] = []
    for row in rows:
        location = db.get(StorageLocation, row.location_id)
        if location is None:
            continue
        restore_state: dict[str, Any] | None = None
        if row.state == "restoring":
            restore_state = {"in_progress": True, "expires_at": None}
        elif row.restore_expires_at is not None:
            restore_state = {"in_progress": False, "expires_at": row.restore_expires_at}
        copies.append({"id": str(row.id), "location": _location(db, location), "key": row.object_key,
                       "role": row.role, "state": row.state, "size_bytes": row.size_bytes,
                       "verified_at": row.verified_at, "verify_ok": row.verify_ok,
                       "preferred": row.preferred_for_streaming, "archived": row.state in ("archived", "restoring"),
                       "restore": restore_state})  # fmt: skip
    entry = db.scalar(
        select(CacheEntry).where(CacheEntry.asset_type == "audio", CacheEntry.asset_id == audio.id)
    )
    return {
        "availability": media.availability(db, audio),
        "primary": {"id": None, "location": _location(db, primary.location), "key": primary.key, "role": "primary",
                    "state": primary.state, "size_bytes": primary.size, "verified_at": None, "verify_ok": None,
                    "preferred": False, "archived": primary.archived,
                    "restore": {"in_progress": True, "expires_at": None} if pending else None},
        "copies": copies,
        "cache": {"state": entry.state, "pinned": entry.pinned, "size_bytes": entry.size_bytes,
                  "last_access_at": entry.last_access_at} if entry is not None else None,
    }  # fmt: skip


__all__ = ["track_storage"]
