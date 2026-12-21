"""Open connections and the rights they were opened with. A WebSocket or an event stream asks who is there once, and again
every minute; when something about it changes (signed out, a key or a widget revoked, an account switched off or given other
roles, a module disabled) whoever changes it calls :func:`recheck`, and the connections look at once.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.worker import dispatch

__all__ = ["recheck"]


def recheck(db: Session, user_id: uuid.UUID) -> None:
    """Every connection of this account (a person's, or a module's own), in every process, asks again whether it may stay,
    as soon as the change is committed."""

    def act() -> None:
        from sonara.services import events
        from sonara.services.visualizer import live

        events.recheck(user_id)
        live.hub.recheck(user_id)

    dispatch.after_commit(db, act)
