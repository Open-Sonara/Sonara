"""Test helpers for collections, acquisition, the Vault and covers of Sonara Blend (Phase 42, builder BL). Nothing here
contacts the internet."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendCurated,
    BlendDiscovery,
    BlendFeedback,
    BlendGuest,
    BlendInvitation,
    BlendMember,
    BlendNote,
    Collection,
    CollectionRequirement,
    CollectionShare,
    ExternalRecording,
    Track,
    User,
)
from sonara.services.blend import ledger, library, members, signals
from sonara.services.blend.taste.document import GuestInput
from sonara.services.settings import CollectionSettings, get_group, put_group
from tests import blend_helpers as h

__all__ = [
    "active",
    "collections_settings",
    "discovery",
    "give",
    "guest",
    "key_of",
    "keys_in",
    "leaves",
    "linked",
    "new_recording",
    "requirements",
    "road_trip",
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


def road_trip(db: Session) -> tuple[Blend, dict[str, User]]:
    """Ana's Blend with Ben, Cleo and Dan (and ``root``, an administrator of the server who isn't in it): two playlists
    of tracks Ben brought, everyone's vote, a track Ben pinned and an open invitation link."""
    people = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "dan")}
    blend = h.make_blend(db, *people.values(), name="Road trip")
    songs = [h.song(db, f"Song {n}") for n in range(3)]
    ben = h.member(db, blend, people["ben"])
    h.snapshot(db, blend, [h.entry(songs[0], members=[ben])], at=utcnow() - timedelta(days=2))
    h.snapshot(db, blend, [h.entry(s, members=[ben]) for s in songs], at=utcnow() - timedelta(days=1))
    for person in people.values():
        db.add(BlendFeedback(blend_id=blend.id, member_id=h.member(db, blend, person).id,
                             recording_key=key_of(songs[0]), aspect="reaction", value="like"))  # fmt: skip
    db.add(BlendCurated(blend_id=blend.id, kind="pinned", member_id=ben.id, recording_key=key_of(songs[1]),
                        track_id=songs[1].id, title=songs[1].title))  # fmt: skip
    db.add(BlendInvitation(blend_id=blend.id, token_hash=b"t" * 32, expires_at=utcnow() + timedelta(days=7)))
    db.commit()
    return blend, people | {"root": h.make_user(db, "root", role="admin")}


def guest(db: Session, blend: Blend, name: str) -> BlendMember:
    """A guest who entered and rated something, likes a track and wrote about it, and the link they came with (others can
    still use it)."""
    song = h.song(db, f"Song for {name}")
    key = key_of(song)
    taste = GuestInput.model_validate(
        {"artists": [{"name": f"{name}'s favorite"}], "ratings": [{"key": key, "rating": 5}]}
    )
    member = h.guest(db, blend, name, taste=taste)
    row = db.get(BlendGuest, member.id)
    assert row is not None
    link = BlendInvitation(blend_id=blend.id, token_hash=name.encode().ljust(32, b"."), role="guest", for_guests=True,
                           max_uses=5, uses=1, expires_at=utcnow() + timedelta(days=1))  # fmt: skip
    db.add(link)
    db.flush()
    row.invitation_id = link.id
    db.add(
        BlendFeedback(
            blend_id=blend.id, member_id=member.id, recording_key=key, aspect="reaction", value="love"
        )
    )
    db.add(BlendNote(blend_id=blend.id, member_id=member.id, recording_key=key, text=f"{name} was here"))
    db.commit()
    return member


def active(db: Session, blend_id: uuid.UUID) -> set[uuid.UUID]:
    """The accounts of who is in a Blend now, fresh from the database."""
    db.expire_all()
    rows = db.scalars(
        select(BlendMember.user_id).where(BlendMember.blend_id == blend_id, BlendMember.status == "active")
    )
    return {u for u in rows if u is not None}


def leaves(db: Session, blend: Blend, user: User, *, removed: bool = False) -> uuid.UUID:
    """Someone leaves (or is removed), as builder BS's ``members.leave`` does it: their part ends, then the signal.
    Returns their member id."""
    member = h.member(db, blend, user)
    members.erase(db, blend, member, status="removed" if removed else "left")
    signals.send(db, blend, "member_removed" if removed else "member_left", member_id=member.id, user_id=user.id,
                 participants=members.count(db, blend))  # fmt: skip
    db.commit()
    return member.id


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
