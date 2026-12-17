"""A participant's own copy of the playlist (decisions §7.8; builder BG): a private playlist of kind ``blend`` that follows
the Blend (``blend_members.keep_playlist``, ``playlist_id``). Its owner can rename it, put it into a folder and delete it
(that turns the switch off, ``playlists.delete_playlist``); they can't change its songs or share it."""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import update
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendMember, Playlist

__all__ = ["let_go", "release", "sync"]


def let_go(db: Session, playlist_ids: Iterable[uuid.UUID]) -> None:
    """These kept playlists don't follow a Blend anymore: they stay as their owners' ordinary private playlists, with
    the tracks they have (``members.erase`` and ``service.delete`` call it, so none is left that nobody can change)."""
    ids = list(playlist_ids)
    if not ids:
        return
    db.execute(
        update(BlendMember)
        .where(BlendMember.playlist_id.in_(ids))
        .values(playlist_id=None, keep_playlist=False)
    )
    db.execute(update(Playlist).where(Playlist.id.in_(ids), Playlist.kind == "blend").values(kind="custom"))


def sync(db: Session, blend: Blend) -> int:
    """Rewrite the kept playlist of everyone who wants one from the playlist as it stands, each with the library tracks
    that person may see and play (enter each one's scope: ``jobs.as_person``). Returns how many changed."""
    raise NotImplementedError("BG (generation) builds blend.kept.sync")


def release(db: Session, member: BlendMember, *, remove: bool) -> None:
    """The membership ends: their kept playlist becomes an ordinary private one with its last tracks (:func:`let_go`),
    or goes (``remove``; into the recycle bin like any playlist). Called before ``members.erase``."""
    raise NotImplementedError("BG (generation) builds blend.kept.release")
