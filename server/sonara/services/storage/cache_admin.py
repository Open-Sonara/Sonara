"""The storage cache's administration (``/api/v1/storage/cache``): the summary, the entries listing, pinning by
track, album, artist or playlist, eviction, and cache policies. The cache itself is :mod:`storage.cache`."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    Album,
    Artist,
    AudioFile,
    CacheEntry,
    CachePolicy,
    Playlist,
    StorageLocation,
    StorageProvider,
    Track,
    User,
)
from sonara.services import audit
from sonara.services.library.text import search_key
from sonara.services.storage import cache

# which params each kind of policy takes (the web's policy form sends these)
POLICY_PARAMS: dict[str, tuple[str, ...]] = {
    "frequent": ("min_plays", "days", "limit", "user_id"),
    "recent": ("days", "limit", "user_id"),
    "favorites": ("limit", "user_id"),
    "playlist": ("limit",),
    "artist": ("limit",),
    "album": ("limit",),
}
TARGET_MODELS: dict[str, Any] = {"playlist": Playlist, "artist": Artist, "album": Album}


# --- entries ------------------------------------------------------------------------------------------------------


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def list_entries(
    db: Session, *, pinned: bool | None, q: str | None, cursor: str | None, limit: int
) -> tuple[list[dict[str, Any]], str | None]:
    """Cached files, most recently used first (keyset pages). ``q`` matches the track's title, artists or album."""
    cache.flush_access(db)
    sort_at = func.coalesce(CacheEntry.last_access_at, CacheEntry.created_at)
    stmt = (
        select(CacheEntry, AudioFile.track_id, sort_at.label("sort_at"))
        .outerjoin(AudioFile, and_(CacheEntry.asset_type == "audio", AudioFile.id == CacheEntry.asset_id))
        .outerjoin(Track, Track.id == AudioFile.track_id)
    )  # fmt: skip
    if pinned is not None:
        stmt = stmt.where(CacheEntry.pinned.is_(pinned))
    if q and q.strip():
        raw, folded = q.strip(), search_key(q.strip())
        stmt = stmt.where(or_(Track.title.ilike(_like(raw), escape="\\"),
                              *([Track.search_text.ilike(_like(folded), escape="\\")] if folded else [])))  # fmt: skip
    if cursor:
        at_raw, id_raw = decode_cursor(cursor, 2)
        try:
            at, after_id = datetime.fromisoformat(str(at_raw)), uuid.UUID(str(id_raw))
        except ValueError:
            from sonara.core.errors import BadRequest

            raise BadRequest("Invalid cursor.") from None
        stmt = stmt.where(or_(sort_at < at, and_(sort_at == at, CacheEntry.id < after_id)))
    rows = db.execute(stmt.order_by(sort_at.desc(), CacheEntry.id.desc()).limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    track_ids = {r[1] for r in rows if r[1] is not None}
    tracks = {t.id: t for t in db.scalars(select(Track).where(Track.id.in_(track_ids)))} if track_ids else {}
    items = [entry_out(r[0], tracks.get(r[1]) if r[1] is not None else None) for r in rows]
    next_cursor = encode_cursor([rows[-1][2].isoformat(), str(rows[-1][0].id)]) if more and rows else None
    return items, next_cursor


def entry_out(entry: CacheEntry, track: Track | None) -> dict[str, Any]:
    return {
        "id": entry.id, "asset_type": entry.asset_type, "asset_id": entry.asset_id,
        "track": ({"id": track.id, "title": track.title, "artists": [a.name for a in track.display_artists],
                   "album": track.album.title if track.album else None} if track is not None else None),
        "size_bytes": entry.size_bytes, "state": entry.state, "pinned": entry.pinned, "reason": entry.reason,
        "hits": entry.hits, "last_access_at": entry.last_access_at, "created_at": entry.created_at,
        "expires_at": entry.expires_at,
    }  # fmt: skip


# --- pins ---------------------------------------------------------------------------------------------------------


def _check_target(db: Session, kind: str, target_id: uuid.UUID | None) -> None:
    if target_id is not None and db.get(TARGET_MODELS[kind], target_id) is None:
        raise NotFound(f"{kind.capitalize()} not found.")


def files_for(db: Session, *, track_ids: list[uuid.UUID], album_id: uuid.UUID | None,
              artist_id: uuid.UUID | None, playlist_id: uuid.UUID | None) -> list[uuid.UUID]:  # fmt: skip
    """The primary audio files of the named tracks and of an album's, an artist's or a playlist's tracks."""
    _check_target(db, "album", album_id)
    _check_target(db, "artist", artist_id)
    _check_target(db, "playlist", playlist_id)
    tracks = cache.track_ids_for(db, track_ids=track_ids, album_id=album_id, artist_id=artist_id,
                                 playlist_id=playlist_id)  # fmt: skip
    return cache.primary_files(db, tracks)


def pin_selection(
    db: Session, selection: dict[str, Any], *, actor: User, ip_address: str | None
) -> cache.PinResult:
    files = files_for(db, **selection)
    result = cache.pin_assets(db, "audio", files, user=actor)
    audit.record(db, "storage.cache.pin", actor=actor, target_type="storage_cache", ip_address=ip_address,
                 details={**_selection_details(selection), "pinned": result.pinned, "queued": result.queued})  # fmt: skip
    return result


def unpin_selection(db: Session, selection: dict[str, Any], *, actor: User, ip_address: str | None) -> int:
    files = files_for(db, **selection)
    count = cache.unpin(db, "audio", files, user=actor)
    audit.record(db, "storage.cache.unpin", actor=actor, target_type="storage_cache", ip_address=ip_address,
                 details={**_selection_details(selection), "unpinned": count})  # fmt: skip
    return count


def _selection_details(selection: dict[str, Any]) -> dict[str, Any]:
    return {"tracks": len(selection.get("track_ids") or []),
            **{k: str(v) for k, v in selection.items() if k != "track_ids" and v is not None}}  # fmt: skip


def evict(db: Session, *, entry_ids: list[uuid.UUID] | None, unpinned: bool, actor: User,
          ip_address: str | None) -> cache.EvictionResult:  # fmt: skip
    """Remove chosen entries (pinned ones too), every unpinned entry, or (neither) shrink the cache to its limits."""
    if entry_ids:
        result, mode = cache.remove(db, entry_ids), "entries"
    elif unpinned:
        result, mode = cache.clear(db), "unpinned"
    else:
        result, mode = cache.evict(db), "limits"
    audit.record(db, "storage.cache.evict", actor=actor, target_type="storage_cache", ip_address=ip_address,
                 details={"mode": mode, "evicted": result.evicted, "freed_bytes": result.freed_bytes})  # fmt: skip
    return result


# --- policies -----------------------------------------------------------------------------------------------------


def list_policies(db: Session) -> list[CachePolicy]:
    return list(
        db.scalars(select(CachePolicy).order_by(CachePolicy.priority, CachePolicy.created_at, CachePolicy.id))
    )


def get_policy(db: Session, policy_id: uuid.UUID) -> CachePolicy:
    policy = db.get(CachePolicy, policy_id)
    if policy is None:
        raise NotFound("Cache policy not found.")
    return policy


def _validate(db: Session, kind: str, target_id: uuid.UUID | None, location_id: uuid.UUID | None,
              params: dict[str, Any]) -> dict[str, Any]:  # fmt: skip
    errors: dict[str, list[str]] = {}
    if kind in TARGET_MODELS:
        noun = "an album" if kind == "album" else f"a {kind}"
        if target_id is None:
            errors["target_id"] = [f"choose {noun}"]
        elif db.get(TARGET_MODELS[kind], target_id) is None:
            errors["target_id"] = [f"{noun} that doesn't exist"]
    elif target_id is not None:
        errors["target_id"] = [f"a “{kind}” policy has no target"]
    cleaned = {k: v for k, v in params.items() if v is not None}
    extra = sorted(set(cleaned) - set(POLICY_PARAMS[kind]))
    if extra:
        errors["params"] = [f"a “{kind}” policy doesn't use {', '.join(extra)}"]
    if cleaned.get("user_id") is not None:
        if db.get(User, uuid.UUID(str(cleaned["user_id"]))) is None:
            errors["params.user_id"] = ["no such person"]
        cleaned["user_id"] = str(cleaned["user_id"])
    if location_id is not None:
        location = db.get(StorageLocation, location_id)
        provider = db.get(StorageProvider, location.provider_id) if location is not None else None
        if location is None or provider is None:
            errors["location_id"] = ["no such storage location"]
        elif provider.kind == "local":
            errors["location_id"] = ["only remote locations are cached; this one is on this server"]
    if errors:
        raise ValidationFailed(errors)
    return cleaned


def create_policy(db: Session, data: dict[str, Any], *, actor: User, ip_address: str | None) -> CachePolicy:
    params = _validate(
        db, data["kind"], data.get("target_id"), data.get("location_id"), data.get("params") or {}
    )
    policy = CachePolicy(kind=data["kind"], enabled=data.get("enabled", True), target_id=data.get("target_id"),
                         params=params, location_id=data.get("location_id"), priority=data.get("priority", 100),
                         created_by_id=actor.id)  # fmt: skip
    db.add(policy)
    db.flush()
    audit.record(db, "storage.cache.policy.create", actor=actor, target_type="cache_policy", target_id=policy.id,
                 ip_address=ip_address, details={"kind": policy.kind, "target_id": str(policy.target_id) if policy.target_id else None})  # fmt: skip
    return policy


def update_policy(db: Session, policy: CachePolicy, changes: dict[str, Any], *, actor: User,
                  ip_address: str | None) -> CachePolicy:  # fmt: skip
    kind = changes.get("kind") or policy.kind
    target_id = changes.get("target_id", policy.target_id)
    if kind not in TARGET_MODELS and "target_id" not in changes:
        target_id = None  # changed to a kind without a target
    location_id = changes.get("location_id", policy.location_id)
    params = changes["params"] if changes.get("params") is not None else dict(policy.params or {})
    if "kind" in changes and changes.get("params") is None:
        params = {k: v for k, v in params.items() if k in POLICY_PARAMS[kind]}
    params = _validate(db, kind, target_id, location_id, params)
    policy.kind, policy.target_id, policy.location_id, policy.params = kind, target_id, location_id, params
    if changes.get("enabled") is not None:
        policy.enabled = bool(changes["enabled"])
    if changes.get("priority") is not None:
        policy.priority = int(changes["priority"])
    db.flush()
    audit.record(db, "storage.cache.policy.update", actor=actor, target_type="cache_policy", target_id=policy.id,
                 ip_address=ip_address, details={"fields": sorted(changes)})  # fmt: skip
    return policy


def delete_policy(db: Session, policy: CachePolicy, *, actor: User, ip_address: str | None) -> None:
    audit.record(db, "storage.cache.policy.delete", actor=actor, target_type="cache_policy", target_id=policy.id,
                 ip_address=ip_address, details={"kind": policy.kind})  # fmt: skip
    db.delete(policy)  # its cached files stay as ordinary entries (policy_id is set to NULL)
    db.flush()


def policy_out(db: Session, policy: CachePolicy) -> dict[str, Any]:
    target = None
    if policy.kind in TARGET_MODELS and policy.target_id is not None:
        row = db.get(TARGET_MODELS[policy.kind], policy.target_id)
        if row is not None:
            name = row.title if isinstance(row, Album) else row.name
            target = {"id": row.id, "name": name, "type": policy.kind}
    location = db.get(StorageLocation, policy.location_id) if policy.location_id else None
    return {"id": policy.id, "kind": policy.kind, "enabled": policy.enabled, "target": target,
            "params": dict(policy.params or {}),
            "location": {"id": location.id, "name": location.name} if location is not None else None,
            "priority": policy.priority, "created_at": policy.created_at}  # fmt: skip
