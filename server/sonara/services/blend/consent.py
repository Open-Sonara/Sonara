"""What a person agrees to share with a Blend (decisions §8.2, §8.3). Joining, creating and every later change go
through :func:`record`: it writes the choices to the membership, where ``taste.for_blend`` and ``reasons`` read them,
and keeps the person's own record (``blend_consents``), which nobody else can open.

Nothing here says whether the person may: the caller has their own membership in hand. A change of the choices must also
make the Blend dirty (``service.mark_dirty(db, [blend.id], "rules")``: "rules", so nobody can tell that a person, let
alone who, lowered a switch) and send ``consent_changed``; :func:`change` does all three.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendConsent, BlendMember
from sonara.services.blend import config, signals

__all__ = ["Choices", "change", "current", "mine", "outdated", "record", "withdraw"]


class Choices(BaseModel):
    """A person's choices for one Blend. ``history_from``: only listening from this day on counts."""

    model_config = ConfigDict(extra="forbid")

    sharing: config.Sharing = Field(default_factory=config.Sharing)
    anonymous: bool = False
    history_from: date | None = None


def current(member: BlendMember) -> Choices:
    """What a participant shares now (a switch that isn't stored is off)."""
    return Choices(
        sharing=config.Sharing.read(member.sharing),
        anonymous=member.anonymous,
        history_from=member.history_from,
    )


def outdated(blend: Blend, member: BlendMember) -> bool:
    """Whether the Blend asks for more than when the person agreed. Their switches stay as they are until they
    confirm."""
    return (
        member.kind == "user" and member.role != "viewer" and member.consent_version < blend.consent_version
    )


def record(
    db: Session, blend: Blend, member: BlendMember, choices: Choices, *, now: datetime | None = None
) -> None:
    """Store the choices with the membership and, for people with an account, in their own record."""
    now = now or utcnow()
    member.sharing = config.dump(choices.sharing)
    member.anonymous = choices.anonymous
    member.history_from = config.history_from(choices.history_from, today=now.date())
    member.consent_version, member.consented_at = blend.consent_version, now
    db.flush()
    if member.user_id is None:
        return
    withdraw(db, blend.id, member.user_id, now=now)
    db.add(
        BlendConsent(
            user_id=member.user_id, blend_id=blend.id, blend_name=blend.name, version=blend.consent_version,
            given_at=now,
            sharing={**member.sharing, "anonymous": member.anonymous,
                     "history_from": member.history_from.isoformat() if member.history_from else None},
        )
    )  # fmt: skip
    db.flush()


def change(
    db: Session, blend: Blend, member: BlendMember, choices: Choices, *, now: datetime | None = None
) -> None:
    """A participant changes their choices (the Blend's row is locked by the caller): they're in force at once, the
    running generation stops, and others learn only that something changed."""
    from sonara.services.blend import service

    before = current(member)
    record(db, blend, member, choices, now=now)
    after = current(member)
    signals.send(
        db, blend, "consent_changed", actor_id=member.user_id, member_id=member.id,
        lowered=tuple(before.sharing.raised(after.sharing)), raised=tuple(after.sharing.raised(before.sharing)),
    )  # fmt: skip
    service.mark_dirty(db, [blend.id], "rules", now=now)


def withdraw(db: Session, blend_id: uuid.UUID, user_id: uuid.UUID, *, now: datetime | None = None) -> None:
    """Close the person's open record for a Blend (they left, changed their choices, or the Blend is gone)."""
    db.execute(
        update(BlendConsent)
        .where(
            BlendConsent.blend_id == blend_id,
            BlendConsent.user_id == user_id,
            BlendConsent.withdrawn_at.is_(None),
        )
        .values(withdrawn_at=now or utcnow())
    )


def mine(db: Session, user_id: uuid.UUID, blend_id: uuid.UUID | None = None) -> list[BlendConsent]:
    """The person's own record, newest first (of one Blend, or of all they were ever in)."""
    query = select(BlendConsent).where(BlendConsent.user_id == user_id)
    if blend_id is not None:
        query = query.where(BlendConsent.blend_id == blend_id)
    return list(db.scalars(query.order_by(BlendConsent.given_at.desc(), BlendConsent.id)))
