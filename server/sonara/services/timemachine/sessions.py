"""Reconstructed listening sessions (decisions §6.5), computed on demand from ``history.events``; no table.
**Owned by BM (mixes); stubs until then.**"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.timemachine.history import HistoryScope

__all__ = ["get", "list_sessions"]


def list_sessions(
    db: Session, sc: HistoryScope, first: date, last: date, *, gap_min: int | None = None
) -> list[dict[str, Any]]:
    """Sessions whose first event's local day lies in ``first``…``last``, split on gaps longer than ``gap_min``
    (default the ``session_gap_min`` preference) and on a change of source or device. Each:
    ``{id (the first event's id), day, start, end, approximate, plays, listened_ms, unknown_durations, sources,
    reconstructed: true}``. Day-precision events are never in sessions."""
    raise NotImplementedError("timemachine.sessions.list_sessions is built by BM (mixes)")


def get(
    db: Session, sc: HistoryScope, session_id: uuid.UUID, *, gap_min: int | None = None
) -> dict[str, Any]:
    """One session (``session_id`` = its first event's id) with its ordered items (repeats kept, references for
    unavailable recordings) and ``reconstructed: true`` with the reason. NotFound when the event isn't the person's
    or doesn't start a session with this gap."""
    raise NotImplementedError("timemachine.sessions.get is built by BM (mixes)")
