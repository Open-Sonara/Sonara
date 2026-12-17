"""A participant's own copy of the playlist (decisions §7.8; builder BG): a private playlist of kind ``blend`` that follows
the Blend (``blend_members.keep_playlist``, ``playlist_id``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.models import Blend, BlendMember


def sync(db: Session, blend: Blend) -> int:
    """Rewrite the kept playlist of everyone who wants one from the playlist as it stands, each with the library tracks
    that person may see and play (enter each one's scope: ``jobs.as_person``). Returns how many changed."""
    raise NotImplementedError("BG (generation) builds blend.kept.sync")


def release(db: Session, member: BlendMember, *, remove: bool) -> None:
    """The membership ends: their kept playlist becomes an ordinary private one with its last tracks, or goes
    (``remove``; into the recycle bin like any playlist). Called before ``members.erase``."""
    raise NotImplementedError("BG (generation) builds blend.kept.release")
