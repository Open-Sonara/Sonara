"""What keeps profiles and scores current without anyone asking (decisions §6.1, §6.5): the hourly steps of
``blend.tick``, and what follows when a Blend is made, someone joins or leaves, or changes what they share.

Everywhere else in Sonara only ``taste.mark_stale`` and ``taste.touched`` are called, when something a profile rests on
changed: a like, a rating, a hide, an import, a merge. Never in the play path: plays are found by the hourly step.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendCompatibility, BlendJob, BlendMember, BlendTasteProfile
from sonara.services.blend import jobs, signals, tick
from sonara.services.blend.taste import analysis, compatibility, profile

PER_STEP = 200

# --- every hour -----------------------------------------------------------------------------------------------------


@tick.step("taste.refresh", every=timedelta(hours=1), order=110)
def _refresh(db: Session, now: datetime) -> int:
    return profile.refresh(db, now)


@tick.step("taste.unused", every=timedelta(hours=1), order=810)
def _unused(db: Session, now: datetime) -> int:
    return profile.prune(db, now)


@tick.step("taste.compatibility", every=timedelta(hours=1), order=160)
def _compatibility(db: Session, now: datetime) -> int:
    """Blends whose people were never compared, or not since one of their profiles was built (a job that was lost)."""
    two = (
        select(BlendMember.blend_id)
        .where(BlendMember.status == "active", BlendMember.role != "viewer",
               BlendMember.sharing["compatibility"].as_boolean().is_(True))
        .group_by(BlendMember.blend_id)
        .having(func.count() > 1)
    )  # fmt: skip
    built = (
        select(func.max(BlendTasteProfile.built_at))
        .join(BlendMember, BlendMember.user_id == BlendTasteProfile.user_id)
        .where(BlendMember.blend_id == Blend.id, BlendMember.status == "active", BlendMember.role != "viewer")
        .correlate(Blend)
        .scalar_subquery()
    )
    compared = (
        select(func.max(BlendJob.finished_at))
        .where(BlendJob.blend_id == Blend.id, BlendJob.kind == "compatibility")
        .correlate(Blend)
        .scalar_subquery()
    )
    ever = (
        select(BlendCompatibility.id).where(BlendCompatibility.blend_id == Blend.id).correlate(Blend).exists()
    )
    ids = db.scalars(
        select(Blend.id)
        .where(Blend.status.in_(jobs.OPEN_BLEND), Blend.id.in_(two), built.is_not(None),
               or_(compared < built, (compared.is_(None)) & (~ever | (built > now - timedelta(days=1)))))
        .order_by(built, Blend.id)
        .limit(PER_STEP)
    ).all()  # fmt: skip
    for blend_id in ids:
        compatibility.request(db, blend_id)
    return len(ids)


# --- when a Blend changes -------------------------------------------------------------------------------------------


@signals.on("created", "member_joined", "consent_changed", "restored", order=200)
def _people(db: Session, blend: Blend, data: signals.Signal) -> None:
    """Build the profiles that are needed now, and compare (the comparison waits for them). What they share less of is
    out of every answer already: the switches act when something is read."""
    ids = db.scalars(
        select(BlendMember.user_id).where(
            BlendMember.blend_id == blend.id, BlendMember.status == "active", BlendMember.user_id.is_not(None)
        )
    )
    profile.ensure(db, [i for i in ids if i is not None])
    compatibility.request(db, blend.id)


@signals.on("role_changed", order=200)
def _role(db: Session, blend: Blend, data: signals.RoleChanged) -> None:
    if "viewer" in (data.before, data.after):  # they start or stop taking part with their taste
        _people(db, blend, data)


@signals.on("member_left", "member_removed", order=200)
def _gone(db: Session, blend: Blend, data: signals.MemberLeft) -> None:
    analysis.forget(db, blend_id=blend.id)
    if data.user_id is not None:
        profile.drop_unused(db, data.user_id)
    compatibility.request(db, blend.id)
