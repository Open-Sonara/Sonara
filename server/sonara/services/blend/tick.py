"""The periodic work of Blend (``blend.tick``, every 15 minutes; decisions §5.3): named steps, each in a transaction of
its own, so one that fails neither stops nor undoes the others.

A builder adds a step at import time::

    @tick.step("taste.stale", every=timedelta(hours=1))
    def _stale(db: Session, now: datetime) -> int:   # how many things it touched (logged)
        ...

``every``: how often it runs (default: with every tick). Steps run in the order of ``order``; they queue jobs rather
than work themselves. While Blend is off only steps marked ``always`` run: those that delete what was promised to be gone
by a date (a guest's name and entries).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendExclusion,
    BlendGuest,
    BlendInvitation,
    BlendJob,
    BlendMember,
    BlendSuggestion,
)
from sonara.services.blend import config, events, jobs, members, refresh, registry, service, signals

logger = logging.getLogger(__name__)

TASK = "blend.tick"
INTERVAL_S = 900
PER_STEP = 200  # rows one step handles per tick

Step = Callable[[Session, datetime], int]

__all__ = ["INTERVAL_S", "TASK", "register", "run", "step", "steps"]


@dataclass(frozen=True)
class _Step:
    name: str
    fn: Step
    every: timedelta | None
    order: int
    always: bool = False


_steps: dict[str, _Step] = {}


def register(
    name: str, fn: Step, every: timedelta | None = None, *, order: int = 100, always: bool = False
) -> None:
    """Add a step (a name again replaces it). ``always``: also while Blend is off."""
    if not name or len(name) > 64:
        raise ValueError("a step needs a short name")
    _steps[name] = _Step(name, fn, every, order, always)


def step(
    name: str, *, every: timedelta | None = None, order: int = 100, always: bool = False
) -> Callable[[Step], Step]:
    """:func:`register` as a decorator."""

    def decorate(fn: Step) -> Step:
        register(name, fn, every, order=order, always=always)
        return fn

    return decorate


def steps() -> list[str]:
    """The registered steps in the order they run."""
    return [s.name for s in sorted(_steps.values(), key=lambda s: (s.order, s.name))]


def _due(item: _Step) -> bool:
    """Whether a step with an interval may run again (kept in Redis; without Redis it runs with every tick)."""
    if item.every is None:
        return True
    seconds = max(1, int(item.every.total_seconds()) - 60)  # the tick isn't exact to the second
    try:
        return bool(get_redis().set(f"blend:tick:{item.name}", "1", nx=True, ex=seconds))
    except Exception:
        return True


def _again(item: _Step) -> None:
    if item.every is not None:
        try:
            get_redis().delete(f"blend:tick:{item.name}")
        except Exception:
            logger.debug("could not reset a Blend step's interval", exc_info=True)


def run(*, now: datetime | None = None, only: str | None = None) -> dict[str, int]:
    """One tick: every step that is due (``only``: just that one, whatever its interval). Returns what each did; -1 for
    a step that failed (logged, tried again with the next tick)."""
    from sonara.db.session import session_scope

    jobs.load_modules()
    with session_scope() as db:
        enabled = config.enabled(db)
    now = now or utcnow()
    done: dict[str, int] = {}
    for item in sorted(_steps.values(), key=lambda s: (s.order, s.name)):
        if (only is not None and item.name != only) or not (enabled or item.always):
            continue
        if only is None and not _due(item):
            continue
        try:
            with session_scope() as db:
                done[item.name] = int(item.fn(db, now) or 0)
        except Exception:
            logger.exception("a Blend tick step failed", extra={"step": item.name})
            done[item.name] = -1
            _again(item)
    return done


# --- the foundation's steps -----------------------------------------------------------------------------------------


@step("blends.expire", order=10)
def _expire_blends(db: Session, now: datetime) -> int:
    """End Blends whose date has passed (before anything refreshes them once more)."""
    rows = db.scalars(
        select(Blend)
        .where(Blend.expires_at.is_not(None), Blend.expires_at <= now, Blend.status.in_(service.OPEN))
        .order_by(Blend.expires_at)
        .limit(PER_STEP)
        .with_for_update(skip_locked=True)
    ).all()
    for blend in rows:
        service.expire(db, blend, now=now)
    return len(rows)


@step("blends.ownerless", order=20)
def _ownerless(db: Session, now: datetime) -> int:
    """End memberships whose account is gone, and give Blends without an owner a new one (normally done when the
    account is deleted; after a restore it may be open)."""
    owned = (
        select(BlendMember.id)
        .where(BlendMember.blend_id == Blend.id, BlendMember.role == "owner", BlendMember.status == "active",
               BlendMember.user_id.is_not(None))
        .exists()
    )  # fmt: skip
    lost = (
        select(BlendMember.id)
        .where(BlendMember.blend_id == Blend.id, BlendMember.kind == "user", BlendMember.status == "active",
               BlendMember.user_id.is_(None))
        .exists()
    )  # fmt: skip
    rows = db.scalars(
        select(Blend)
        .where(~owned | lost)
        .order_by(Blend.id)
        .limit(PER_STEP)
        .with_for_update(skip_locked=True)
    ).all()
    for blend in rows:
        gone = db.scalars(
            select(BlendMember).where(BlendMember.blend_id == blend.id, BlendMember.kind == "user",
                                      BlendMember.status == "active", BlendMember.user_id.is_(None),
                                      BlendMember.role != "owner")
        ).all()  # fmt: skip
        for member in gone:
            members.erase(db, blend, member, now=now)
            signals.send(db, blend, "member_left", member_id=member.id, participants=members.count(db, blend))
        owner = db.scalar(
            select(BlendMember.id).where(BlendMember.blend_id == blend.id, BlendMember.role == "owner",
                                         BlendMember.status == "active", BlendMember.user_id.is_not(None))
        )  # fmt: skip
        if owner is None and members.succeed(db, blend, now=now) is None:
            continue  # nobody left who may run it: deleted
        if gone:
            service.mark_dirty(db, [blend.id], "leave", now=now)
    return len(rows)


@step("invitations.expire", order=30)
def _expire_invitations(db: Session, now: datetime) -> int:
    """Close invitations whose time is over."""
    rows = db.scalars(
        select(BlendInvitation)
        .where(BlendInvitation.expires_at <= now, BlendInvitation.revoked_at.is_(None),
               BlendInvitation.accepted_at.is_(None), BlendInvitation.declined_at.is_(None))
        .order_by(BlendInvitation.expires_at)
        .limit(PER_STEP)
        .with_for_update(skip_locked=True)
    ).all()  # fmt: skip
    for invitation in rows:
        invitation.revoked_at = now
        blend = db.get(Blend, invitation.blend_id)
        if blend is not None and invitation.invited_user_id is not None:
            signals.send(db, blend, "invitation_closed", invitation_id=invitation.id,
                         user_id=invitation.invited_user_id, status="expired")  # fmt: skip
    return len(rows)


@step("guests.expire", order=40, always=True)
def _expire_guests(db: Session, now: datetime) -> int:
    """End guests whose access has run out or was taken back: their name, entries and votes are deleted. Also while Blend is
    off: they were told the day."""
    found = db.execute(
        select(BlendMember.blend_id, BlendMember.id)
        .join(BlendGuest, BlendGuest.member_id == BlendMember.id)
        .where(
            BlendMember.status == "active",
            (BlendGuest.expires_at <= now) | BlendGuest.revoked_at.is_not(None),
        )
        .order_by(BlendMember.blend_id, BlendMember.id)
        .limit(PER_STEP)
    ).all()
    touched = 0
    for blend_id, member_id in found:
        blend = service.get_any(db, blend_id)
        member = db.get(BlendMember, member_id, populate_existing=True)
        if member is None or member.status != "active":
            continue
        members.erase(db, blend, member, now=now)
        signals.send(db, blend, "member_left", member_id=member.id, participants=members.count(db, blend))
        service.mark_dirty(db, [blend.id], "leave", now=now)
        members.clean_up_later(db, blend, member)
        touched += 1
    return touched


@step("suggestions.expire", order=50)
def _expire_suggestions(db: Session, now: datetime) -> int:
    """Close suggestions nobody decided on in time."""
    rows = db.scalars(
        select(BlendSuggestion)
        .where(BlendSuggestion.status == "pending", BlendSuggestion.closes_at.is_not(None),
               BlendSuggestion.closes_at <= now)
        .order_by(BlendSuggestion.closes_at)
        .limit(PER_STEP)
        .with_for_update(skip_locked=True)
    ).all()  # fmt: skip
    for suggestion in rows:
        suggestion.status, suggestion.decided_at = "expired", now
        blend = db.get(Blend, suggestion.blend_id)
        if blend is not None:
            signals.send(db, blend, "rejected", suggestion_id=suggestion.id, recording_key=suggestion.recording_key,
                         track_id=suggestion.track_id, kind=suggestion.kind, member_id=suggestion.member_id,
                         expired=True)  # fmt: skip
    return len(rows)


@step("exclusions.expire", order=60)
def _expire_exclusions(db: Session, now: datetime) -> int:
    """Forget exclusions "until" a day that is over in the Blend's time zone: from the next refresh on the track,
    artist or genre may come back."""
    today = func.date(func.timezone(Blend.timezone, now))
    ended = db.execute(
        delete(BlendExclusion)
        .where(
            BlendExclusion.blend_id == Blend.id,
            BlendExclusion.until.is_not(None),
            BlendExclusion.until < today,
        )
        .returning(BlendExclusion.blend_id)
        .execution_options(synchronize_session=False)
    ).all()
    service.mark_dirty(db, {row[0] for row in ended}, "feedback", now=now)
    return len(ended)


@step("votes.held", order=70)
def _held_votes(db: Session, now: datetime) -> int:
    """Announce Blends with anonymous votes since the last tick."""
    return events.flush_held(db)


@step("refresh", order=200)
def _refresh(db: Session, now: datetime) -> int:
    """Start the refreshes that are due, the longest waiting first, at most ``refreshes_per_tick``."""
    waiting = (
        select(BlendJob.id)
        .where(BlendJob.blend_id == Blend.id, BlendJob.kind == "generate",
               BlendJob.status.in_(registry.ACTIVE_JOB_STATUSES))
        .exists()
    )  # fmt: skip
    rows = db.scalars(
        select(Blend)
        .where(Blend.status == "active", Blend.next_refresh_at <= now, ~waiting)
        .order_by(Blend.next_refresh_at, Blend.id)
        .limit(config.settings(db).refreshes_per_tick)
        .with_for_update(skip_locked=True)
    ).all()
    started = 0
    for blend in rows:
        rules = config.load(blend).refresh
        reasons = [r for r in blend.dirty_reasons or [] if refresh.automatic(rules, r) and r != "created"]
        if jobs.request_refresh(db, blend, refresh.trigger_of(reasons), now=now) is not None:
            started += 1
    return started


@step("jobs.prune", every=timedelta(days=1), order=900)
def _prune(db: Session, now: datetime) -> int:
    return jobs.prune(db, now=now)
