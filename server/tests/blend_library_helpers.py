"""Test helpers for collections, acquisition, the Vault and covers of Sonara Blend (Phase 42, builder BL). Nothing here
contacts the internet."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import (
    Blend,
    BlendDiscovery,
    Collection,
    CollectionRequirement,
    CollectionShare,
    ExternalRecording,
    Track,
    User,
)
from sonara.services.blend import ledger, library, signals
from sonara.services.settings import CollectionSettings, get_group, put_group

__all__ = [
    "collections_settings",
    "discovery",
    "give",
    "key_of",
    "keys_in",
    "linked",
    "new_recording",
    "requirements",
    "shared_favorite",
    "shares",
]


def key_of(what: Track | ExternalRecording | str) -> str:
    if isinstance(what, Track):
        return f"t:{what.id}"
    if isinstance(what, ExternalRecording):
        return f"x:{what.id}"
    return what


def new_recording(
    db: Session,
    title: str,
    artist: str = "Desert Lights",
    *,
    isrc: str | None = None,
    explicit: bool | None = None,
    album: str | None = None,
) -> ExternalRecording:
    """A recording Sonara knows from outside and doesn't have."""
    row = ExternalRecording(title=title, artists=[artist], album=album, title_key=title.lower(),
                            artist_key=artist.lower(), isrc=isrc, explicit=explicit, duration_ms=200_000)  # fmt: skip
    db.add(row)
    db.commit()
    return row


def discovery(
    db: Session, blend: Blend, what: Track | ExternalRecording | str, *, status: str = "new", tell: bool = False,
    title: str | None = None, artist: str | None = None,
) -> BlendDiscovery:  # fmt: skip
    """One of the Blend's discoveries (``tell``: with its ``discovery_created`` signal)."""
    if isinstance(what, Track):
        title, artist = title or what.title, artist or ", ".join(a.name for a in what.display_artists)
    elif isinstance(what, ExternalRecording):
        title, artist = title or what.title, artist or ", ".join(what.artists)
    row = BlendDiscovery(
        blend_id=blend.id, recording_key=key_of(what), status=status, title=title, artist=artist,
        track_id=what.id if isinstance(what, Track) else None, duration_ms=200_000,
        external_recording_id=what.id if isinstance(what, ExternalRecording) else None,
        reason="similar_artist", sources={},
    )  # fmt: skip
    db.add(row)
    db.flush()
    if tell:
        signals.send(db, blend, "discovery_created", discovery_ids=(row.id,))
    db.commit()
    return row


def shared_favorite(db: Session, blend: Blend, track: Track) -> None:
    """What voting does when everyone likes a track (builder BV): once per recording, then the signal."""
    if ledger.once(db, blend.id, "shared_favorite", key_of(track)):
        signals.send(db, blend, "shared_favorite", recording_key=key_of(track), track_id=track.id,
                     participants=2)  # fmt: skip
    db.commit()


def requirements(db: Session, collection: Collection | uuid.UUID) -> list[CollectionRequirement]:
    wanted = collection if isinstance(collection, uuid.UUID) else collection.id
    return list(
        db.scalars(
            select(CollectionRequirement)
            .where(CollectionRequirement.collection_id == wanted)
            .order_by(CollectionRequirement.sort_key, CollectionRequirement.id)
            .execution_options(populate_existing=True)
        )
    )


def keys_in(db: Session, collection: Collection | uuid.UUID) -> list[str]:
    """The recording keys in a collection, in order."""
    return [
        f"t:{r.track_id}" if r.track_id else f"x:{r.external_recording_id}"
        for r in requirements(db, collection)
    ]


def shares(db: Session, collection: Collection | uuid.UUID) -> dict[uuid.UUID, str]:
    """Who a collection is shared with, and at which level."""
    wanted = collection if isinstance(collection, uuid.UUID) else collection.id
    rows = db.scalars(select(CollectionShare).where(CollectionShare.collection_id == wanted))
    return {s.user_id: s.access for s in rows if s.user_id is not None}


def collections_settings(db: Session, **values: Any) -> None:
    """Change the server's ``collections`` settings group."""
    current = get_group(db, "collections", CollectionSettings).model_dump()
    put_group(db, "collections", CollectionSettings.model_validate({**current, **values}))
    db.commit()


def linked(db: Session, blend: Blend, role: str) -> library.Linked:
    return library.links(db, blend.id, role=role)[0]


def give(db: Session, user: User, *permissions: str) -> None:
    """Give an account a role of its own with these permissions."""
    from sonara.models import Permission, Role

    role = Role(code=f"t-{uuid.uuid4().hex[:12]}", name="Test role")
    role.permissions = list(db.scalars(select(Permission).where(Permission.code.in_(permissions))))
    assert len(role.permissions) == len(set(permissions)), permissions
    db.add(role)
    user.roles = [*user.roles, role]
    db.commit()
