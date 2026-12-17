"""Helpers for the tests of Sonara Blend's notifications, Flow nodes and module extensions (Phase 42, BA)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendDiscovery,
    BlendInvitation,
    BlendMember,
    BlendSuggestion,
    ExternalRecording,
    Notification,
    Track,
    User,
)


def _recording(what: Track | ExternalRecording) -> dict[str, Any]:
    if isinstance(what, Track):
        return {"recording_key": f"t:{what.id}", "track_id": what.id, "title": what.title,
                "artist": ", ".join(a.name for a in what.display_artists)}  # fmt: skip
    return {"recording_key": f"x:{what.id}", "external_recording_id": what.id, "title": what.title,
            "artist": ", ".join(what.artists)}  # fmt: skip


def suggestion(db: Session, blend: Blend, member: BlendMember | None, what: Track | ExternalRecording,
               **values: Any) -> BlendSuggestion:  # fmt: skip
    """A pending suggestion by ``member`` (no signals)."""
    row = BlendSuggestion(
        blend_id=blend.id, member_id=member.id if member else None, **_recording(what), **values
    )
    db.add(row)
    db.commit()
    return row


def discovery(db: Session, blend: Blend, what: Track | ExternalRecording, **values: Any) -> BlendDiscovery:
    """A discovery of the Blend (no signals)."""
    row = BlendDiscovery(blend_id=blend.id, **_recording(what), **values)
    db.add(row)
    db.commit()
    return row


def invitation(db: Session, blend: Blend, user: User, by: BlendMember, *, role: str = "participant",
               expires_at: datetime | None = None) -> BlendInvitation:  # fmt: skip
    row = BlendInvitation(blend_id=blend.id, invited_user_id=user.id, role=role, created_by_member_id=by.id,
                          expires_at=expires_at or utcnow() + timedelta(days=7))  # fmt: skip
    db.add(row)
    db.commit()
    return row


def told(db: Session, user: User | uuid.UUID, kind: str | None = None) -> list[Notification]:
    """The Blend notifications a person has (of one kind), oldest first."""
    db.commit()
    db.expire_all()
    query = select(Notification).where(
        Notification.user_id == (user.id if isinstance(user, User) else user),
        Notification.category == "blend",
    )
    if kind is not None:
        query = query.where(Notification.data["event"].astext == kind)
    return list(db.scalars(query.order_by(Notification.created_at, Notification.id)))


def words(db: Session, user: User, kind: str | None = None) -> str:
    """Everything those notifications say, data included."""
    return "\n".join(f"{n.title}\n{n.body}\n{n.data}" for n in told(db, user, kind))
