"""A Blend's cover (decisions §11.5; builder BL): job kind ``artwork`` (key ``artwork:<blend id>``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.models import Blend, BlendJob


def refresh(db: Session, blend: Blend, *, force: bool = False) -> BlendJob | None:
    """Draw the cover again if what it shows changed (a job; None: nothing to do, or the cover is an upload or the
    automatic mosaic)."""
    raise NotImplementedError("BL (library) builds blend.artwork.refresh")
