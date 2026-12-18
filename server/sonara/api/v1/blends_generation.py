"""Sonara Blend (Phase 42), making playlists (builder BG): ``POST /blends/{id}/generate`` (``preview: true`` stores nothing as the
playlist), ``POST /blends/{id}/refresh``, ``GET /blends/{id}/tracks``, ``GET /blends/{id}/discoveries``,
``POST /blends/{id}/discoveries/{d}/(reject|save)``, ``/blends/{id}/snapshots...`` and ``PUT /blends/{id}/keep``.
``tracks`` and ``snapshots`` are open to API keys: without names (``WithNames``).
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import Response
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from sonara.api.blend_common import (
    DEFAULT,
    BlendUser,
    Cursor,
    Limit,
    WithNames,
    accepted,
    blends_router,
    job_out,
    next_time_cursor,
    refuse_demo,
    time_cursor,
)
from sonara.api.deps import DB
from sonara.core.errors import Conflict, Forbidden
from sonara.models import Blend, BlendSnapshot, Playlist, User
from sonara.schemas.blend import BlendJobAccepted
from sonara.schemas.blend_generation import DiscoveryReject, GenerateIn, KeepIn, PlaylistSave, SnapshotSave
from sonara.services.blend import (
    access,
    config,
    discover,
    discoveries,
    jobs,
    kept,
    naming,
    previews,
    snapshots,
)
from sonara.services.blend.naming import People

router = blends_router()


# --- asking for a playlist ------------------------------------------------------------------------------------------


@router.post("/{blend_id}/generate", status_code=202)
def blends_generate(
    blend_id: uuid.UUID, db: DB, user: BlendUser, body: GenerateIn | None = None
) -> BlendJobAccepted:
    """Make a new playlist, or with ``preview`` see what one would look like (under other rules: whoever may change them).
    A preview is yours alone and changes nothing: read it with ``GET /blends/{id}/previews/{job}``."""
    body = body or GenerateIn()
    if not body.preview:
        return _refresh(db, user, blend_id)
    blend, granted = access.get_blend(db, user, blend_id, "configure" if body.changes else "generate")
    return accepted(previews.start(db, blend, user, body.changes), user, granted)


@router.post("/{blend_id}/refresh", status_code=202)
def blends_refresh(blend_id: uuid.UUID, db: DB, user: BlendUser) -> BlendJobAccepted:
    """Ask for a new playlist now. 409 ``blend_refresh_too_soon`` shortly after the last one (``details.retry_at``); after a
    failure trying again is always possible. While one is being made for someone, that job is the answer."""
    return _refresh(db, user, blend_id)


def _refresh(db: Session, user: User, blend_id: uuid.UUID) -> BlendJobAccepted:
    blend, granted = access.get_blend(db, user, blend_id, "generate", lock=True)
    job = jobs.request_refresh(db, blend, "retry" if blend.last_error else "manual", actor=user)
    if job is None:
        raise Conflict("This Blend can't get a new playlist right now.")
    return accepted(job, user, granted)


@router.get("/{blend_id}/previews/{job_id}")
def blends_preview(blend_id: uuid.UUID, job_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """Your preview: ``{job, playlist}``; ``playlist`` is null until the job is done. Kept for 30 minutes; 409 when someone
    left or shares something else since."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    job = previews.job_of(db, blend, user, job_id)
    return {
        "job": job_out(job, user, granted).model_dump(mode="json"),
        "playlist": previews.read(db, blend, user, job, configure=granted.configure),
    }


# --- the playlist ---------------------------------------------------------------------------------------------------


def _shown(
    db: Session, user: User, blend: Blend, snapshot: BlendSnapshot | None, people: People
) -> dict[str, Any]:
    """A playlist with its tracks as this person may see them."""
    if snapshot is None:
        return {"snapshot": None, "shares": None, **snapshots.View().out()}
    live = snapshot.id == blend.current_snapshot_id
    skip = config.load(blend).rules.availability == "listener"
    seen = snapshots.view(
        db, user, blend, snapshots.entries(db, snapshot.id), people=people,
        since=snapshot.created_at if live else None, unplayable="skip" if skip else "reference",
    )  # fmt: skip
    return {
        "snapshot": snapshots.head(blend, snapshot),
        "shares": snapshots.shares(snapshot.participants, people),
        **seen.out(),
    }


@router.get("/{blend_id}/tracks")
def blends_tracks(blend_id: uuid.UUID, db: DB, user: BlendUser, names: WithNames) -> dict[str, Any]:
    """The whole playlist as it is now, with why each track is in it, what you can't play and what plays instead."""
    blend, _ = access.get_blend(db, user, blend_id, "view")
    snapshot = db.get(BlendSnapshot, blend.current_snapshot_id) if blend.current_snapshot_id else None
    return _shown(db, user, blend, snapshot, naming.people(db, blend, user, names=names))


@router.get("/{blend_id}/snapshots")
def blends_snapshots(
    blend_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    kind: Literal["all", "generated", "saved", "reconstructed"] = "all",
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """The Blend's playlists from now and before, newest first. ``saved``: every one people marked to keep."""
    blend, _ = access.get_blend(db, user, blend_id, "view")
    query = select(BlendSnapshot).where(BlendSnapshot.blend_id == blend.id)
    if kind == "saved":
        query = query.where(BlendSnapshot.keep.is_(True))
    elif kind != "all":
        query = query.where(BlendSnapshot.kind == kind)
    order = (BlendSnapshot.created_at, BlendSnapshot.id)
    if before := time_cursor(cursor):
        query = query.where(tuple_(*order) < before)
    rows = list(db.scalars(query.order_by(*(column.desc() for column in order)).limit(limit)))
    return {
        "items": [snapshots.head(blend, row) for row in rows],
        "next_cursor": next_time_cursor(rows, limit),
    }


@router.post("/{blend_id}/snapshots", status_code=201)
def blends_snapshot_save(
    blend_id: uuid.UUID, db: DB, user: BlendUser, body: SnapshotSave | None = None
) -> dict[str, Any]:
    """Keep a playlist for good: the current one as it is now (a copy), or an older one."""
    body = body or SnapshotSave()
    blend, _ = access.get_blend(db, user, blend_id, "curate", lock=True)
    source = snapshots.get(db, blend, body.snapshot_id) if body.snapshot_id is not None else None
    return snapshots.head(blend, snapshots.save(db, blend, title=body.title, snapshot=source, actor=user))


@router.get("/{blend_id}/snapshots/{snapshot_id}")
def blends_snapshot(
    blend_id: uuid.UUID, snapshot_id: uuid.UUID, db: DB, user: BlendUser, names: WithNames
) -> dict[str, Any]:
    """One playlist with the rules it was made with. What you may see now decides, not what you could see then."""
    blend, _ = access.get_blend(db, user, blend_id, "view")
    snapshot = snapshots.get(db, blend, snapshot_id)
    rules = dict((snapshot.config or {}).get("rules") or {})
    rules.pop("extensions", None)  # may hold what an extension was given
    return {
        **_shown(db, user, blend, snapshot, naming.people(db, blend, user, names=names)),
        "rules": rules,
    }


@router.get("/{blend_id}/snapshots/{snapshot_id}/changes")
def blends_snapshot_changes(
    blend_id: uuid.UUID, snapshot_id: uuid.UUID, db: DB, user: BlendUser
) -> dict[str, Any]:
    """What this playlist changed against the one before it: ``{previous, added, left}``."""
    blend, _ = access.get_blend(db, user, blend_id, "view")
    snapshot = snapshots.get(db, blend, snapshot_id)
    return snapshots.changes(db, user, blend, snapshot, people=naming.people(db, blend, user))


@router.delete("/{blend_id}/snapshots/{snapshot_id}", status_code=204)
def blends_snapshot_delete(blend_id: uuid.UUID, snapshot_id: uuid.UUID, db: DB, user: BlendUser) -> Response:
    """Delete a past playlist (saved and reconstructed ones: curators; generated ones: whoever may change the settings).
    The current one stays."""
    blend, granted = access.get_blend(db, user, blend_id, "curate", lock=True)
    snapshot = snapshots.get(db, blend, snapshot_id)
    if snapshot.id == blend.current_snapshot_id:
        raise Conflict("This is the Blend's current playlist. It's replaced by the next one.")
    if snapshot.kind == "generated" and not granted.configure:
        raise Forbidden(
            "You can't do that in this Blend.", details={"need": "configure", "role": granted.role}
        )
    db.delete(snapshot)
    db.flush()
    return Response(status_code=204)


@router.post("/{blend_id}/snapshots/{snapshot_id}/save-playlist", status_code=201)
def blends_snapshot_playlist(
    blend_id: uuid.UUID, snapshot_id: uuid.UUID, db: DB, user: BlendUser, body: PlaylistSave | None = None
) -> dict[str, Any]:
    """Copy a playlist into an ordinary private playlist of yours, as you see it. It doesn't follow the Blend."""
    refuse_demo(user)
    blend, _ = access.get_blend(db, user, blend_id, "view")
    snapshot = snapshots.get(db, blend, snapshot_id)
    return snapshots.save_playlist(db, user, blend, snapshot, name=body.name if body else None)


# --- discoveries ----------------------------------------------------------------------------------------------------


@router.get("/{blend_id}/discoveries")
def blends_discoveries(
    blend_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    status: Literal["open", "new", "added", "requested", "available", "rejected"] = "open",
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """Music new to everyone here, newest search first (``open``: all but the ones turned down)."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    chosen = discoveries.OPEN if status == "open" else (status,)
    found = discoveries.listing(db, user, blend, statuses=chosen, limit=limit, cursor=cursor)
    looking = jobs.active(db, f"discover:{blend.id}")
    return {
        **found,
        "can_reject": discoveries.may_reject(blend, granted),
        "job": job_out(looking, user, granted).model_dump(mode="json") if looking is not None else None,
    }


@router.post("/{blend_id}/discoveries", status_code=202)
def blends_discover(blend_id: uuid.UUID, db: DB, user: BlendUser) -> BlendJobAccepted:
    """Look for new music now (it also happens after each new playlist, at most once a day, and once a week)."""
    blend, granted = access.get_blend(db, user, blend_id, "generate")
    return accepted(discover.ask(db, blend, user), user, granted)


@router.post("/{blend_id}/discoveries/{discovery_id}/reject")
def blends_discovery_reject(
    blend_id: uuid.UUID,
    discovery_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    body: DiscoveryReject | None = None,
) -> dict[str, Any]:
    """Turn a discovery down: for the Blend (whoever may approve, or every voter where one veto is enough), only for
    yourself, or both."""
    body = body or DiscoveryReject()
    blend, granted = access.get_blend(
        db, user, blend_id, "vote" if body.for_blend else "view", lock=body.for_blend
    )
    row = discoveries.get(db, blend, discovery_id)
    discoveries.reject(db, blend, user, granted, row, for_blend=body.for_blend, for_me=body.for_me)
    return {"id": str(row.id), "status": row.status}


@router.delete("/{blend_id}/discoveries/{discovery_id}/reject")
def blends_discovery_restore(
    blend_id: uuid.UUID, discovery_id: uuid.UUID, db: DB, user: BlendUser
) -> dict[str, Any]:
    """Take back that it was turned down for the Blend."""
    blend, granted = access.get_blend(db, user, blend_id, "vote", lock=True)
    row = discoveries.restore(db, blend, granted, discoveries.get(db, blend, discovery_id))
    return {"id": str(row.id), "status": row.status}


@router.post("/{blend_id}/discoveries/{discovery_id}/save")
def blends_discovery_save(
    blend_id: uuid.UUID, discovery_id: uuid.UUID, db: DB, user: BlendUser
) -> dict[str, Any]:
    """Save a discovery for later, on your own wishlist. The Blend isn't told."""
    blend, _ = access.get_blend(db, user, blend_id, "view")
    item = discoveries.save(db, blend, user, discoveries.get(db, blend, discovery_id))
    return {"wishlist_item_id": str(item.id), "status": item.status}


# --- keeping it -----------------------------------------------------------------------------------------------------


@router.put("/{blend_id}/keep")
def blends_keep(blend_id: uuid.UUID, body: KeepIn, db: DB, user: BlendUser) -> dict[str, Any]:
    """Keep this Blend's playlist in your playlists: a private one that follows every new playlist with the tracks you can
    play. Turning it off leaves an ordinary playlist behind, or removes it."""
    refuse_demo(user)
    blend, _ = access.get_blend(db, user, blend_id, "view", lock=True)
    member = snapshots.member(db, blend, user)
    if body.keep:
        playlist: Playlist | None = kept.keep(db, blend, member, user)
        return {
            "keep_playlist": True,
            "playlist_id": str(playlist.id) if playlist is not None else None,
            "tracks": playlist.entry_count if playlist is not None else 0,
        }
    left = member.playlist_id if not body.remove else None
    kept.release(db, member, remove=body.remove)
    return {"keep_playlist": False, "playlist_id": str(left) if left is not None else None, "tracks": 0}
