"""The people in a Blend: joining, leaving, removing, roles and handing over (decisions §8.4; builder BS).

Built by the foundation and used by every way out (leaving, being removed, a guest's link ending, a deleted account):

* :func:`erase` deletes what was the person's own in the Blend and clears their row, so that what stays (snapshots,
  tracks they added) names a member id that leads to nobody.
* :func:`succeed` finds the next owner when there is none left.

The rest of the module is BS's.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendChallengePlay,
    BlendCompatibility,
    BlendExclusion,
    BlendFeedback,
    BlendGuest,
    BlendInfluence,
    BlendMember,
    BlendNote,
    BlendSuggestion,
    User,
)
from sonara.services.blend import access, config, consent, service, signals

__all__ = [
    "count",
    "erase",
    "join",
    "leave",
    "next_color",
    "on_user_deleted",
    "remove",
    "succeed",
    "transfer",
]

_SUCCESSION = ("administrator", "curator", "participant")


def count(db: Session, blend: Blend) -> int:
    """Who takes part now, guests included (what ``member_joined`` and ``member_left`` carry)."""
    return service.participant_counts(db, [blend.id])[blend.id]["participants"]


def next_color(db: Session, blend_id: uuid.UUID) -> int:
    """The participant color used least in this Blend."""
    from sonara.services.blend import registry

    used = dict(
        db.execute(
            select(BlendMember.color, func.count())
            .where(BlendMember.blend_id == blend_id, BlendMember.status == "active")
            .group_by(BlendMember.color)
        ).all()
    )
    return min(range(registry.COLORS), key=lambda color: (used.get(color, 0), color))


def erase(
    db: Session, blend: Blend, member: BlendMember, *, status: str = "left", now: datetime | None = None
) -> uuid.UUID | None:
    """End a membership (the Blend's row is locked): votes, vetoes, exclusions, notes, pair scores, influence, answers
    to challenges and pending suggestions are deleted; switches, weight and choices are cleared; the link to the
    account (or the guest's name and entries) goes. Their consent record is closed and stays with them, notifications
    and sidebar items of this Blend are removed. Returns whose membership it was.

    It says nothing (``member_left``/``member_removed`` are the caller's, after this). A kept playlist that
    ``kept.release`` hasn't settled before stays as an ordinary one; the taste profile is the caller's too
    (``taste.drop_unused``, after this)."""
    from sonara.services import workspace
    from sonara.services.blend import kept

    if status not in ("left", "removed"):
        raise ValueError("a membership ends as left or removed")
    now = now or utcnow()
    user_id = member.user_id
    kept.let_go(db, [member.playlist_id] if member.playlist_id is not None else [])
    for model in (BlendFeedback, BlendNote, BlendChallengePlay):
        db.execute(delete(model).where(model.member_id == member.id))
    db.execute(delete(BlendExclusion).where(BlendExclusion.member_id == member.id))
    db.execute(
        delete(BlendCompatibility).where(
            (BlendCompatibility.member_a == member.id) | (BlendCompatibility.member_b == member.id)
        )
    )
    db.execute(delete(BlendInfluence).where(BlendInfluence.listener_id == member.id))
    db.execute(
        update(BlendInfluence)
        .where(BlendInfluence.blend_id == blend.id, BlendInfluence.introducer_ids.contains([member.id]))
        .values(introducer_ids=func.array_remove(BlendInfluence.introducer_ids, member.id))
        .execution_options(synchronize_session=False)
    )
    db.execute(
        delete(BlendInfluence).where(
            BlendInfluence.blend_id == blend.id, func.cardinality(BlendInfluence.introducer_ids) == 0
        )
    )
    db.execute(
        delete(BlendSuggestion).where(
            BlendSuggestion.member_id == member.id, BlendSuggestion.status == "pending"
        )
    )
    db.execute(delete(BlendGuest).where(BlendGuest.member_id == member.id))
    member.status, member.left_at = status, now
    # ``anonymous`` now says "wasn't named": what they leave behind must not name "a former participant" either
    member.anonymous = member.anonymous or not config.Sharing.read(member.sharing).on("attribution")
    member.user_id, member.weight, member.sharing, member.notify = None, None, {}, {}
    member.history_from, member.consented_at = None, None
    member.keep_playlist, member.playlist_id, member.taste_mark = False, None, None
    db.flush()
    if user_id is not None:
        consent.withdraw(db, blend.id, user_id, now=now)
        service.forget_notifications(db, blend.id, user_id)
        workspace.forget(db, f"blend:{blend.id}", [user_id])
    return user_id


def succeed(db: Session, blend: Blend, *, now: datetime | None = None) -> BlendMember | None:
    """Give a Blend whose owner is gone a new one: the longest-serving administrator, else curator, else participant,
    with an active account that may run Blends. With nobody like that the Blend is deleted (None). An owner whose row
    leads to nobody is ended first."""
    for gone in db.scalars(
        select(BlendMember).where(
            BlendMember.blend_id == blend.id,
            BlendMember.role == "owner",
            BlendMember.status == "active",
            BlendMember.user_id.is_(None),
        )
    ).all():
        erase(db, blend, gone, now=now)
        gone.role = "participant"
    db.flush()
    candidates = [
        (member, user)
        for member, user in db.execute(
            select(BlendMember, User)
            .join(User, User.id == BlendMember.user_id)
            .where(BlendMember.blend_id == blend.id, BlendMember.status == "active", User.is_active.is_(True))
        ).all()
        if member.role in _SUCCESSION and user.has_permission(access.PERMISSION)
    ]
    if not candidates:
        service.delete(db, blend)
        return None
    heir, _ = min(candidates, key=lambda row: (_SUCCESSION.index(row[0].role), row[0].joined_at, row[0].id))
    heir.role = "owner"
    blend.version += 1
    db.flush()
    signals.send(db, blend, "owner_changed", member_id=heir.id, reason="account")
    return heir


# --- BS (people) ----------------------------------------------------------------------------------------------------


def join(
    db: Session,
    blend: Blend,
    user: User,
    choices: consent.Choices,
    *,
    role: str = "participant",
    consent_version: int,
    now: datetime | None = None,
) -> BlendMember:
    """Take part in a Blend (its row is locked; the invitation was checked by the caller): room, consent version
    (BlendConsentRequired), the row, ``consent.record``, ``member_joined``, ``mark_dirty("join")``."""
    raise NotImplementedError("BS (people) builds blend.members.join")


def leave(
    db: Session, blend: Blend, member: BlendMember, *, keep_playlist: bool = True, remove_tracks: bool = False
) -> None:
    """Leave (its row is locked). The owner can't (BlendOwnerMustTransfer). ``keep_playlist``: their kept copy stays as
    an ordinary playlist; ``remove_tracks``: tracks they added go too."""
    raise NotImplementedError("BS (people) builds blend.members.leave")


def remove(
    db: Session, blend: Blend, member: BlendMember, *, actor: User, remove_tracks: bool = False
) -> None:
    """Remove someone else: what leaving does, and ``member_removed``. Guests too."""
    raise NotImplementedError("BS (people) builds blend.members.remove")


def transfer(db: Session, blend: Blend, to: BlendMember, *, actor: User) -> None:
    """Hand the Blend over to an active administrator, curator or participant who may run Blends; the old owner stays
    as an administrator. Sends ``owner_changed``."""
    raise NotImplementedError("BS (people) builds blend.members.transfer")


def on_user_deleted(db: Session, user: User) -> None:
    """Called by ``accounts.delete_user`` before the account goes: hand their Blends over (:func:`succeed`), end their
    memberships, drop their profiles."""
    raise NotImplementedError("BS (people) builds blend.members.on_user_deleted")
