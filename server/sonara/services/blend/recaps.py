"""Blend Rewind (decisions §10.3; builder BX): job kind ``recap`` (key ``recap:<blend id>:<kind>:<period>``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.models import Blend, BlendRecap


def build(db: Session, blend: Blend, kind: str, period_key: str) -> BlendRecap:
    """Make (or make again) the Rewind of a ``month`` (``2027-01``), ``year`` (``2027``) or ``lifetime`` (``all``), and send
    ``recap_ready`` when its period is over. Called in a job."""
    raise NotImplementedError("BX (experience) builds blend.recaps.build")
