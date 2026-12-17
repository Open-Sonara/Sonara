"""The taste document people can take along (decisions §6.3, spec §57.24; builder BT): format
``sonara-taste-profile``, version 1. No network exchange: a person downloads it, a guest uploads one."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.blend.config import Sharing


def export(db: Session, user: User, sharing: Sharing, *, days: int) -> dict[str, Any]:
    """The person's own document with what ``sharing`` allows, valid for ``days``: names, MBIDs and ISRCs, weights to two
    decimals; no plays, dates, files or ids of this server."""
    raise NotImplementedError("BT (taste) builds blend.taste.exchange.export")


def parse(data: bytes | str) -> dict[str, Any]:
    """Check an uploaded document strictly (format, version, size limits, not expired; ValidationFailed otherwise) and
    return what ``GuestInput.document`` stores."""
    raise NotImplementedError("BT (taste) builds blend.taste.exchange.parse")
