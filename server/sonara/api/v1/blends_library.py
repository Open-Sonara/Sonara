"""Sonara Blend (Phase 42), collections, missing music and covers (builder BL): ``/blends/{id}/collections...``,
``POST /blends/{id}/discoveries/{d}/request``, ``/blends/{id}/watchlist...``, ``GET /blends/{id}/alternatives`` and
``/blends/{id}/artwork...``.

Lists of recordings are resolved for the person asking (``items.resolve``); who asked for something, added or removed it
is never in an answer.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.api.blend_common import DEFAULT, BlendUser, Cursor, Limit, blends_router, refuse_demo, tracks_out
from sonara.api.deps import DB, Limiter
from sonara.core.errors import BadRequest, Conflict, NotFound
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.ratelimit import Limit as RateLimit
from sonara.core.ratelimit import RateLimiter
from sonara.models import Blend, BlendDiscovery, MissingRecording, User
from sonara.schemas.blend_library import BlendCollectionIn, BlendSaveIn, KeysIn, WatchlistIn
from sonara.services import audit
from sonara.services.blend import access, acquire, library
from sonara.services.blend.access import Access
from sonara.services.blend.library import Linked
from sonara.services.collections import access as collection_access
from sonara.services.collections import service as collections
from sonara.services.collections.base import settings as collection_settings

router = blends_router()

# What a collection's row says about a recording, and what happens about one that's missing (nobody is named)
STATES = {
    "owned": "in_library",
    "owned_quality_fail": "in_library",
    "unverified": "unsure",
    "missing": "missing",
}
STATE_LABELS = {
    "in_library": "In the library",
    "unsure": "Probably in the library, not confirmed yet",
    "missing": "Not in the library",
}
PROGRESS = {
    "searching": ("searching", "Looking for a source"),
    "candidate_found": ("found", "A source was found"),
    "review": ("found", "A source was found"),
    "awaiting_approval": ("awaiting_approval", "Waiting for approval"),
    "queued": ("on_the_way", "On its way"),
    "acquiring": ("on_the_way", "On its way"),
    "processing": ("on_the_way", "On its way"),
    "verifying": ("on_the_way", "On its way"),
    "unavailable": ("unavailable", "No source found"),
    "temporarily_unavailable": ("unavailable", "No source found"),
    "failed": ("failed", "Couldn't be added"),
}
WANTED = ("wanted", "Wanted")


def _limit_request(limiter: RateLimiter, user: User) -> None:
    """Asking for music: 60 an hour per person (each may search sources)."""
    limiter.consume(RateLimit(f"blend-request:{user.id}", 60, 3600))


def _limit_changes(limiter: RateLimiter, user: User) -> None:
    """Changing collections: 60 a minute per person."""
    limiter.consume(RateLimit(f"blend-collect:{user.id}", 60, 60))


def _audit(db: Session, action: str, user: User, blend: Blend, details: dict[str, Any]) -> None:
    """What changed about a Blend's collections and cover. Someone who is in the Blend anonymously isn't named."""
    member = access.member_of(db, blend.id, user)
    named = member is not None and not member.anonymous
    audit.record(db, action, actor=user if named else None, target_type="blend", target_id=blend.id,
                 details=details)  # fmt: skip


# --- collections ------------------------------------------------------------------------------------------------------


def _collection_out(db: Session, blend: Blend, user: User, granted: Access, found: Linked) -> dict[str, Any]:
    collection = found.collection
    owner = library.owner_of(db, blend)
    mine = collection.owner_id == user.id
    by_hand = found.role in library.HAND_FILLED and collection.kind != "dynamic"
    need = "suggest" if found.role == "watchlist" else "curate"
    open_ = collection.state != "archived"
    return {
        "id": str(collection.id),
        "role": found.role,
        "label": library.ROLES[found.role].label,
        "name": collection.name,
        "kind": collection.kind,
        "state": collection.state,
        "stats": {
            k: v for k, v in collections.stats_out(collection).items() if k not in ("extra", "quality_ok")
        },
        "full": found.full,  # something didn't fit anymore
        "filling": library.filled(blend, found.role),  # the Blend adds to it by itself
        "made_for_blend": collection.origin == library.SOURCE,
        "owned_by_owner": owner is not None and collection.owner_id == owner[1].id,
        "yours": mine,
        "can_open": collection_access.access(db, user, collection) is not None,
        "can_add": by_hand and open_ and granted.can(need),
        "can_remove": by_hand and open_ and granted.curate,
        "can_unlink": granted.configure,
    }


@router.get("/{blend_id}/collections")
def blends_collections(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """The Blend's collections, what each is for, and which can still be made (``roles``). ``hidden``: how many are
    about an album or artist you can't see."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    there = library.links(db, blend.id)
    shown = library.visible(db, there)
    owner = library.owner_of(db, blend)
    ready = collection_settings(db).enabled
    taken = {f.role for f in there}
    usable = owner is not None and owner[1].has_permission("collections.use")
    return {
        "enabled": ready,
        "items": [_collection_out(db, blend, user, granted, f) for f in shown],
        "hidden": len(there) - len(shown),
        "roles": [
            {
                "id": role,
                "label": label.label,
                "description": label.description,
                "needs": {"albums": "album", "artists": "artist", "genre": "genre"}.get(role),
                "fills_itself": role in library.FILLS,
                "available": role not in library.ONCE or role not in taken,
            }
            for role, label in library.ROLES.items()
        ],
        "can_create": ready and usable and granted.curate and len(there) < library.MAX_LINKS,
        "can_link": ready and owner is not None and owner[1].id == user.id and granted.configure,
    }


@router.post("/{blend_id}/collections", status_code=201)
def blends_collections_add(
    blend_id: uuid.UUID, body: BlendCollectionIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Make a collection for the Blend (people who may curate; it belongs to the Blend's owner), or link one of your own
    (the owner)."""
    refuse_demo(user)
    blend, granted = access.get_blend(db, user, blend_id, "curate", lock=True)
    _limit_changes(limiter, user)
    if body.collection_id is not None:
        found = library.link(db, blend, body.role, body.collection_id, actor=user)
    else:
        found = library.create(db, blend, body.role, actor=user, name=body.name, album_id=body.album_id,
                               artist_id=body.artist_id, genre_id=body.genre_id)  # fmt: skip
    _audit(db, "blend.collection_add", user, blend,
           {"role": found.role, "linked": body.collection_id is not None})  # fmt: skip
    return _collection_out(db, blend, user, granted, found)


@router.post("/{blend_id}/collections/save")
def blends_collections_save(
    blend_id: uuid.UUID, body: BlendSaveIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Save recordings of the Blend to a collection of your own. Nobody else sees that you did."""
    refuse_demo(user)
    blend, _ = access.get_blend(db, user, blend_id, "view")
    _limit_changes(limiter, user)
    collection, added, skipped = library.save(
        db, blend, body.keys, user=user, collection_id=body.collection_id, name=body.name
    )
    return {"collection": {"id": str(collection.id), "name": collection.name}, "added": added,
            "skipped": skipped}  # fmt: skip


def _found(db: Session, blend: Blend, collection_id: uuid.UUID) -> Linked:
    """One of the Blend's collections, unless it's about something this person may not see."""
    shown = library.visible(db, [library.linked(db, blend, collection_id)])
    if not shown:
        raise NotFound("This Blend has no such collection.")
    return shown[0]


@router.delete("/{blend_id}/collections/{collection_id}")
def blends_collections_unlink(
    blend_id: uuid.UUID, collection_id: uuid.UUID, db: DB, user: BlendUser
) -> dict[str, Any]:
    """Stop using a collection for the Blend (who may change its settings). The collection stays with its owner and
    isn't shared with the participants anymore."""
    blend, _ = access.get_blend(db, user, blend_id, "configure", lock=True)
    role = _found(db, blend, collection_id).role
    library.unlink(db, blend, collection_id, actor=user)
    _audit(db, "blend.collection_remove", user, blend, {"role": role})
    return {"unlinked": True}


def _page_out(
    db: Session, blend: Blend, user: User, found: Linked, limit: int, cursor: str | None
) -> dict[str, Any]:
    after: tuple[int, uuid.UUID] | None = None
    if cursor:
        sort_key, last = decode_cursor(cursor, 2)
        try:
            after = (int(sort_key), uuid.UUID(str(last)))
        except (TypeError, ValueError) as exc:
            raise BadRequest("Invalid cursor.") from exc
    resolved, rows = library.page(db, blend, user, found, limit=limit, after=after)
    wanted = [r.missing_recording_id for r in rows if r.missing_recording_id and r.satisfaction == "missing"]
    open_: dict[uuid.UUID, str] = {}
    if wanted:
        query = select(MissingRecording.id, MissingRecording.status).where(MissingRecording.id.in_(wanted))
        open_ = {row.id: row.status for row in db.execute(query)}
    shown = tracks_out(resolved)
    for item, out in zip(resolved.items, shown["items"], strict=True):
        row = item.data["requirement"]
        state = STATES[row.satisfaction]
        code, label = PROGRESS.get(open_.get(row.missing_recording_id, ""), WANTED)
        out["state"] = {"code": state, "label": STATE_LABELS[state]}
        out["progress"] = {"code": code, "label": label} if state == "missing" else None
    last_row = rows[-1] if len(rows) == limit else None
    shown["next_cursor"] = encode_cursor([last_row.sort_key, last_row.id]) if last_row else None
    return shown


@router.get("/{blend_id}/collections/{collection_id}/items")
def blends_collection_items(
    blend_id: uuid.UUID,
    collection_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """What is in one of the Blend's collections, as you may see it, with what is missing and what happens about it."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    found = _found(db, blend, collection_id)
    return {"collection": _collection_out(db, blend, user, granted, found),
            **_page_out(db, blend, user, found, limit, cursor)}  # fmt: skip


@router.post("/{blend_id}/collections/{collection_id}/items")
def blends_collection_items_add(
    blend_id: uuid.UUID, collection_id: uuid.UUID, body: KeysIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, int]:
    """Put recordings into one of the Blend's collections (people who may curate; the watchlist: who may suggest)."""
    refuse_demo(user)
    blend, _ = access.get_blend(db, user, blend_id, "view", lock=True)
    _limit_changes(limiter, user)
    found = _found(db, blend, collection_id)
    access.get_blend(db, user, blend_id, "suggest" if found.role == "watchlist" else "curate")
    added, skipped = library.add(db, blend, found, body.keys, actor=user)
    return {"added": added, "skipped": skipped}


@router.delete("/{blend_id}/collections/{collection_id}/items/{item_id}")
def blends_collection_items_remove(
    blend_id: uuid.UUID, collection_id: uuid.UUID, item_id: uuid.UUID, db: DB, user: BlendUser
) -> dict[str, bool]:
    """Take a recording out of one of the Blend's collections (people who may curate). No file is deleted."""
    blend, _ = access.get_blend(db, user, blend_id, "curate", lock=True)
    library.remove(db, blend, _found(db, blend, collection_id), item_id, actor=user)
    return {"removed": True}


# --- music that isn't there -------------------------------------------------------------------------------------------


@router.post("/{blend_id}/discoveries/{discovery_id}/request")
def blends_discovery_request(
    blend_id: uuid.UUID, discovery_id: uuid.UUID, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Ask for a discovery that isn't in the library, as yourself: with your permission, limits and quality rules.
    Without permission to request music it goes on your wishlist."""
    refuse_demo(user)
    blend, _ = access.get_blend(db, user, blend_id, "view", lock=True)
    _limit_request(limiter, user)
    discovery = db.get(BlendDiscovery, discovery_id)
    if discovery is None or discovery.blend_id != blend.id:
        raise NotFound("This discovery doesn't exist.")
    answer = acquire.request(db, blend, discovery, user)
    return {"state": answer.state, "id": str(answer.id) if answer.id else None, "message": answer.message,
            "status": discovery.status}  # fmt: skip


def _watchlist(db: Session, blend: Blend) -> Linked | None:
    return next(iter(library.links(db, blend.id, role="watchlist")), None)


def _watchlist_out(
    db: Session, blend: Blend, user: User, granted: Access, limit: int = DEFAULT, cursor: str | None = None
) -> dict[str, Any]:
    found = _watchlist(db, blend)
    owner = library.owner_of(db, blend)
    ready = collection_settings(db).enabled
    out: dict[str, Any] = {
        "enabled": ready,
        "collection": None,
        "acquisition": {"mode": "off", "effective": "off", "limited_by": None},
        "modes": acquire.modes(db, owner[1] if owner is not None else None),
        "can_change_mode": False,
        # whoever may curate makes the list with the first thing on it
        "can_add": ready and granted.curate,
        "items": [], "hidden": 0, "skipped": 0, "warnings": [], "next_cursor": None,
    }  # fmt: skip
    if found is None:
        return out
    shown = _collection_out(db, blend, user, granted, found)
    return {
        **out,
        "collection": shown,
        "acquisition": acquire.mode_of(db, found.collection),
        "can_change_mode": ready
        and shown["yours"]
        and granted.curate
        and found.collection.state != "archived",
        "can_add": ready and shown["can_add"],
        **_page_out(db, blend, user, found, limit, cursor),
    }


@router.get("/{blend_id}/watchlist")
def blends_watchlist(
    blend_id: uuid.UUID, db: DB, user: BlendUser, limit: Limit = DEFAULT, cursor: Cursor = None
) -> dict[str, Any]:
    """What people in the Blend want that isn't in the library yet, and how it's being fetched. ``collection`` is null
    until someone starts the list."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    return _watchlist_out(db, blend, user, granted, limit, cursor)


@router.post("/{blend_id}/watchlist")
def blends_watchlist_add(
    blend_id: uuid.UUID, body: KeysIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, int]:
    """Want recordings that aren't in the library (people who may suggest; the first one needs someone who may curate:
    it makes the list)."""
    refuse_demo(user)
    blend, granted = access.get_blend(db, user, blend_id, "suggest", lock=True)
    _limit_changes(limiter, user)
    found = _watchlist(db, blend)
    if found is None:
        if not granted.curate:
            raise Conflict("This Blend has no watchlist yet. Ask its owner to start one.",
                           details={"reason": "no_watchlist"})  # fmt: skip
        found = library.create(db, blend, "watchlist", actor=user)
        _audit(db, "blend.collection_add", user, blend, {"role": "watchlist", "linked": False})
    added, skipped = library.add(db, blend, found, body.keys, actor=user)
    return {"added": added, "skipped": skipped}


@router.put("/{blend_id}/watchlist")
def blends_watchlist_mode(blend_id: uuid.UUID, body: WatchlistIn, db: DB, user: BlendUser) -> dict[str, Any]:
    """How the watchlist's music is fetched (its owner: it happens in their name, with their permission and limits)."""
    refuse_demo(user)
    blend, granted = access.get_blend(db, user, blend_id, "curate", lock=True)
    acquire.set_mode(db, blend, body.mode, actor=user)
    _audit(db, "blend.watchlist_mode", user, blend, {"mode": body.mode})
    return _watchlist_out(db, blend, user, granted)


@router.delete("/{blend_id}/watchlist/{item_id}")
def blends_watchlist_remove(
    blend_id: uuid.UUID, item_id: uuid.UUID, db: DB, user: BlendUser
) -> dict[str, bool]:
    """Take something off the watchlist (people who may curate)."""
    blend, _ = access.get_blend(db, user, blend_id, "curate", lock=True)
    found = _watchlist(db, blend)
    if found is None:
        raise NotFound("This Blend has no watchlist yet.")
    library.remove(db, blend, found, item_id, actor=user)
    return {"removed": True}


@router.get("/{blend_id}/alternatives")
def blends_alternatives(
    blend_id: uuid.UUID, db: DB, user: BlendUser, key: str = Query(min_length=3, max_length=200)
) -> dict[str, Any]:
    """Other versions in the library of a recording this Blend knows (its ``key``), for choosing one instead of music
    that is missing. ``missing``: its entry in Collections' missing recordings, when you can open it."""
    blend, _ = access.get_blend(db, user, blend_id, "view")
    found = acquire.alternatives(db, blend, user, key)
    shown = tracks_out(found.found)
    for item, out in zip(found.found.items, shown["items"], strict=True):
        out["versions"] = found.versions.get(item.track.id, []) if item.track is not None else []
    missing = found.missing
    return {
        "key": key,
        "items": shown["items"],
        "missing": None if missing is None else {"id": str(missing.id), "status": missing.status},
    }
