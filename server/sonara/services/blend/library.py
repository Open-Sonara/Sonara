"""Collections linked to a Blend (decisions §11.1; builder BL)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.models import Blend, User


def on_owner_changed(db: Session, blend: Blend, new_owner: User) -> int:
    """The Blend has a new owner (a handler of ``owner_changed``): its collections go along and stay shared with the
    participants. Returns how many moved."""
    raise NotImplementedError("BL (library) builds blend.library.on_owner_changed")
