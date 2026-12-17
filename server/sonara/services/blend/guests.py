"""Guests without an account (decisions §8.5; builder BQ): their links, tokens and what they entered. A guest is a member of
kind ``guest`` with a ``blend_guests`` row; their consent goes through ``consent.record`` like anyone's."""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.models import Blend, BlendMember, User


def revoke(db: Session, blend: Blend, member: BlendMember, *, actor: User | None = None) -> None:
    """End a guest's access now (the Blend's row is locked): ``members.erase``, ``member_removed``,
    ``mark_dirty("leave")``. (Guests whose time is over are ended by ``blend.tick``.)"""
    raise NotImplementedError("BQ (guests) builds blend.guests.revoke")
