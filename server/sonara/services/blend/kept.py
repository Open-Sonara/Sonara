"""A participant's own copy of the playlist (decisions §7.8; builder BG): a private playlist of kind ``blend`` that follows
the Blend (``blend_members.keep_playlist``, ``playlist_id``). Its owner can rename it, put it into a folder and delete it
(that turns the switch off, ``playlists.delete_playlist``); they can't change its songs or share it.

It holds what **that person** may see and play, and another version they can play where they can't play the one in the Blend
(``snapshots.playable``), so everybody's copy may differ. It is rewritten with every new playlist, and within a quarter
of an hour when people change the current one by hand: one Vault revision for a bundle of changes instead of one for each.
Nothing is written when nothing changed.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import Artwork, Blend, BlendLedgerEntry, BlendMember, Playlist, PlaylistEntry, User
from sonara.services import playlists
from sonara.services.blend import config, generate, jobs, ledger, signals, snapshots, tick

logger = logging.getLogger(__name__)

__all__ = ["keep", "let_go", "release", "sync"]

CHANGED = "kept_behind"  # ledger: the playlist was changed by hand, the copies haven't followed yet
DESCRIPTION = "Kept up to date by Sonara Blend."


def let_go(db: Session, playlist_ids: Iterable[uuid.UUID]) -> None:
    """These kept playlists don't follow a Blend anymore: they stay as their owners' ordinary private playlists, with
    the tracks they have (``members.erase`` and ``service.delete`` call it, so none is left that nobody can change).

    An ordinary playlist can be shared, made public and copied, so it never keeps a cover a Blend drew (``generated``: it
    may show people's initials). Sonara puts none on a kept copy; this is for one that got there anyway (an upload of the
    same picture before that was refused, an older version). The copy shows the covers of its tracks again, and the picture
    goes when nothing else shows it."""
    from sonara.services.blend import artwork

    ids = list(playlist_ids)
    if not ids:
        return
    db.execute(
        update(BlendMember)
        .where(BlendMember.playlist_id.in_(ids))
        .values(playlist_id=None, keep_playlist=False)
    )
    db.execute(update(Playlist).where(Playlist.id.in_(ids), Playlist.kind == "blend").values(kind="custom"))
    drawn = set(
        db.scalars(
            select(Artwork.id)
            .join(Playlist, Playlist.artwork_id == Artwork.id)
            .where(Playlist.id.in_(ids), Artwork.source == "generated")
        )
    )
    if drawn:
        db.execute(
            update(Playlist)
            .where(Playlist.id.in_(ids), Playlist.artwork_id.in_(drawn))
            .values(artwork_id=None)
            .execution_options(synchronize_session="fetch")
        )
        for artwork_id in sorted(drawn, key=str):
            artwork.discard(db, artwork_id)


def sync(db: Session, blend: Blend) -> int:
    """Rewrite the kept playlist of everyone who wants one from the playlist as it stands, each with the library tracks
    that person may see and play (enter each one's scope: ``jobs.as_person``). Returns how many changed."""
    ledger.forget(db, blend.id, CHANGED)
    if blend.current_snapshot_id is None:
        return 0
    rows = db.execute(
        select(BlendMember, User)
        .join(User, User.id == BlendMember.user_id)
        .where(BlendMember.blend_id == blend.id, BlendMember.status == "active", BlendMember.keep_playlist.is_(True),
               User.is_active.is_(True))
        .order_by(BlendMember.id)
    ).all()  # fmt: skip
    changed = 0
    for member, user in rows:
        try:
            with db.begin_nested():  # one that can't be written doesn't keep the others back
                changed += _write(db, blend, member, user)
        except Exception:
            logger.exception("a kept Blend playlist couldn't be updated",
                             extra={"blend_id": str(blend.id), "playlist_id": str(member.playlist_id)})  # fmt: skip
            if signals.strict:
                raise
    return changed


def keep(db: Session, blend: Blend, member: BlendMember, user: User) -> Playlist | None:
    """Turn the switch on and write the playlist (None: the Blend has no playlist yet; the first one brings it)."""
    member.keep_playlist = True
    db.flush()
    if blend.current_snapshot_id is None:
        return None
    _write(db, blend, member, user)
    return db.get(Playlist, member.playlist_id) if member.playlist_id is not None else None


def release(db: Session, member: BlendMember, *, remove: bool) -> None:
    """The membership ends: their kept playlist becomes an ordinary private one with its last tracks (:func:`let_go`),
    or goes (``remove``; into the recycle bin like any playlist). Called before ``members.erase``."""
    playlist = _own(db, member)
    if playlist is not None and remove:
        owner = db.get(User, playlist.owner_id)
        playlists.delete_playlist(db, playlist, actor=owner)
    elif playlist is not None:
        let_go(db, [playlist.id])
    member.keep_playlist, member.playlist_id = False, None
    db.flush()


def _own(db: Session, member: BlendMember) -> Playlist | None:
    if member.playlist_id is None:
        return None
    return db.scalar(
        select(Playlist)
        .where(
            Playlist.id == member.playlist_id, Playlist.owner_id == member.user_id, Playlist.kind == "blend"
        )
        .with_for_update(of=Playlist)
        .execution_options(populate_existing=True)
    )


def _write(db: Session, blend: Blend, member: BlendMember, user: User) -> bool:
    """Bring one person's copy in line (made anew when it's gone). Returns whether anything changed."""
    from sonara.services.vault import protection, revisions_playlists

    with jobs.as_person(db, user):
        wanted = snapshots.playable(db, blend, user, generate.current(db, blend))
        playlist = _own(db, member)
        made = playlist is None
        if playlist is None:
            playlist = playlists.create_playlist(db, user, name=blend.name[:200], description=DESCRIPTION)
            playlist.kind, member.playlist_id = "blend", playlist.id
            db.flush()
        have = db.scalars(
            select(PlaylistEntry.track_id)
            .where(PlaylistEntry.playlist_id == playlist.id)
            .order_by(PlaylistEntry.position)
        ).all()
        if list(have) == wanted:
            return made
        operation = None
        if playlist.entry_count:
            operation = protection.guard(
                db, "playlist.replace", actor_id=None, origin=protection.current_origin(),
                entities=[("playlist", str(playlist.id))], summary="Sonara Blend updating a kept playlist",
            )  # fmt: skip
        with revisions_playlists.replacing(
            db, playlist, None, "Before Sonara Blend updated it", source="system"
        ):
            db.execute(delete(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id))
            db.flush()
            entries = [playlists.BulkEntry(track_id=i) for i in wanted[: playlists.MAX_ENTRIES]]
            if entries:
                playlists.bulk_add_entries(db, playlist, entries, added_by_id=None)
            details: dict[str, object] = {"count": len(entries), "blend_id": str(blend.id)}
            playlists.record_activity(db, playlist, None, "blend_updated", details)
            playlists._touch(db, playlist)
        if operation is not None:
            protection.finish(db, operation.id, status="completed")
    return True


# --- when ---------------------------------------------------------------------------------------------------------------


@signals.on("generated", order=200)
def _new_playlist(db: Session, blend: Blend, data: signals.Generated) -> None:
    sync(db, blend)


@signals.on("playlist_changed", order=200)
def _changed_by_hand(db: Session, blend: Blend, data: signals.PlaylistChanged) -> None:
    """The copies follow with the next tick, so ten changes in a row are one."""
    wanted = select(BlendMember.id).where(
        BlendMember.blend_id == blend.id, BlendMember.status == "active", BlendMember.keep_playlist.is_(True)
    )
    if db.scalar(wanted.limit(1)) is not None:
        ledger.once(db, blend.id, CHANGED)


@tick.step("playlists.keep", order=330)
def _catch_up(db: Session, now: datetime) -> int:
    del now
    behind = list(
        db.scalars(
            select(BlendLedgerEntry.blend_id).where(BlendLedgerEntry.kind == CHANGED).limit(tick.PER_STEP)
        )
    )
    if not behind or not config.enabled(db):
        return 0
    blends = db.scalars(
        select(Blend).where(in_values(Blend.id, behind)).order_by(Blend.id).with_for_update(skip_locked=True)
    ).all()
    for blend in blends:
        sync(db, blend)
    return len(blends)
