"""A Blend's discoveries as people see them, and what they can do with one (decisions §7.6; builder BG). ``discover`` finds
them. Adding one to the playlist is voting and curating (``curation``), asking for it and collecting it the library's
(``acquire``, ``library``).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import REAL, cast, literal, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.timeutil import utc_iso
from sonara.models import Blend, BlendDiscovery, ExternalRecording, User, WishlistItem
from sonara.services.blend import config, generate, items, naming, service, snapshots, voting
from sonara.services.blend.access import Access
from sonara.services.discovery import recommend
from sonara.services.external_discovery import engine, wishlist
from sonara.services.timemachine import keys

__all__ = ["OPEN", "get", "listing", "may_reject", "reject", "restore", "save"]

OPEN = ("new", "added", "requested", "available")


def get(db: Session, blend: Blend, discovery_id: uuid.UUID) -> BlendDiscovery:
    """One of this Blend's discoveries (NotFound otherwise)."""
    row = db.get(BlendDiscovery, discovery_id)
    if row is None or row.blend_id != blend.id:
        raise NotFound("This discovery doesn't exist anymore.")
    return row


def listing(
    db: Session, viewer: User, blend: Blend, *, statuses: Sequence[str] = OPEN, limit: int = 50,
    cursor: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """The latest discoveries first, the best of each search before the others: ``{items, hidden, next_cursor}``, as the
    viewer may see them."""
    query = select(BlendDiscovery).where(
        BlendDiscovery.blend_id == blend.id, BlendDiscovery.status.in_(statuses)
    )
    order = (BlendDiscovery.first_shown_at, BlendDiscovery.score, BlendDiscovery.id)
    if cursor:
        query = query.where(tuple_(*order) < tuple_(*_position(cursor)))
    rows = db.scalars(query.order_by(*(column.desc() for column in order)).limit(limit)).all()
    found = items.resolve(
        db,
        viewer,
        blend,
        [items.EntryRow.of(r, discovery=r) for r in rows],
        people=naming.people(db, blend, viewer),
    )
    here = {e.recording_key for e in generate.current(db, blend)}
    states = voting.state(db, blend, [r.recording_key for r in rows])
    outside = _outside(db, [r.recording_key for r in rows])
    wished = set(
        db.scalars(
            select(WishlistItem.recording_id).where(
                WishlistItem.user_id == viewer.id, WishlistItem.status != "dismissed",
                WishlistItem.recording_id.in_([o.id for o in outside.values()]),
            )
        )
    )  # fmt: skip
    links = engine.links(db, [o.id for o in outside.values()])
    out = []
    for item in found.items:
        row: BlendDiscovery = item.data["discovery"]
        recording = outside.get(row.recording_key)
        out.append({
            **item.out(),
            "id": str(row.id),
            "key": row.recording_key,
            "status": row.status,
            "source": {"id": row.source, "label": _source(row.source)},
            "first_shown_at": utc_iso(row.first_shown_at),
            "in_playlist": row.recording_key in here,
            "votes": snapshots.votes(states, row.recording_key),
            "saved": recording is not None and recording.id in wished,
            "outside": None if recording is None or item.playable else {
                "recording_id": str(recording.id),
                "year": recording.release_year,
                "artwork_url": recording.artwork_url,
                "preview_url": recording.preview_url,
                "links": links.get(recording.id, []),
            },
        })  # fmt: skip
    last = rows[-1] if len(rows) == limit else None
    following = encode_cursor([last.first_shown_at.isoformat(), last.score, str(last.id)]) if last else None
    return {"items": out, "hidden": found.hidden, "next_cursor": following}


def _position(cursor: str) -> tuple[Any, ...]:
    shown, score, row_id = decode_cursor(cursor, 3)
    try:
        return datetime.fromisoformat(str(shown)), cast(literal(float(score)), REAL), uuid.UUID(str(row_id))
    except (TypeError, ValueError) as exc:
        raise BadRequest("Invalid cursor.") from exc


def _outside(db: Session, wanted: Sequence[str]) -> dict[str, ExternalRecording]:
    ids = {i: key for key in wanted if (i := keys.external_id(key)) is not None}
    if not ids:
        return {}
    return {
        ids[r.id]: r for r in db.scalars(select(ExternalRecording).where(ExternalRecording.id.in_(list(ids))))
    }


def _source(source: str) -> str:
    """Where it was found, for people."""
    from sonara.providers.catalog import registry as providers

    if source == "library":
        return "Your library"
    if source == "lastfm":
        return "Last.fm"
    found = providers.get(source)
    return found.name if found is not None else "Discover"


def may_reject(blend: Blend, granted: Access) -> bool:
    """Who may turn a discovery down for everybody: whoever may approve; every voter where one veto is enough."""
    settings = config.load(blend).voting
    return granted.approve or (granted.vote and settings.enabled and settings.rule == "any")


def reject(
    db: Session, blend: Blend, user: User, granted: Access, discovery: BlendDiscovery, *, for_blend: bool, for_me: bool
) -> BlendDiscovery:  # fmt: skip
    """Turn a discovery down (the Blend's row is locked). ``for_blend``: it isn't offered or picked again here; nobody sees
    who said so. ``for_me``: Sonara doesn't suggest it to this person anywhere; the Blend isn't told."""
    item = items.resolve_one(db, user, blend, items.EntryRow.of(discovery))
    if item is None:
        raise NotFound("This discovery doesn't exist anymore.")
    if for_blend:
        if not may_reject(blend, granted):
            raise Forbidden(
                "You can't do that in this Blend.", details={"need": "approve", "role": granted.role}
            )
        if discovery.status != "rejected":
            discovery.status = "rejected"
            db.flush()
            service.mark_dirty(db, [blend.id], "feedback")
    if for_me:
        external_id = keys.external_id(discovery.recording_key)
        if item.track is not None:
            recommend.hide(db, user, "track", item.track.id)
        elif external_id is not None:
            engine.feedback(db, user, subject="recording", key=str(external_id), action="not_interested",
                            label=discovery.title)  # fmt: skip
    return discovery


def restore(db: Session, blend: Blend, granted: Access, discovery: BlendDiscovery) -> BlendDiscovery:
    """Take back that it was turned down for this Blend."""
    if not may_reject(blend, granted):
        raise Forbidden("You can't do that in this Blend.", details={"need": "approve", "role": granted.role})
    if discovery.status == "rejected":
        discovery.status = "available" if discovery.resolved_track_id is not None else "new"
        db.flush()
    return discovery


def save(db: Session, blend: Blend, user: User, discovery: BlendDiscovery) -> WishlistItem:
    """Save a discovery for later: on the person's own wishlist. Conflict for music the library has already."""
    item = items.resolve_one(db, user, blend, items.EntryRow.of(discovery))
    if item is None:
        raise NotFound("This discovery doesn't exist anymore.")
    external_id = keys.external_id(discovery.recording_key)
    if item.track is not None or external_id is None:
        raise Conflict("This is in the library already. Like it, or add it to a playlist.")
    return wishlist.add(db, user, recording_id=external_id)
