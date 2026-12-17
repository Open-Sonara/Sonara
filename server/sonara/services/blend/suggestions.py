"""Suggestions for a Blend's playlist (decisions §9.4, spec §57.14, §57.23; builder BV): a track, or another version of one
that is in it.

**Who decides.** With an approval rule (``majority``, ``unanimous``, ``host``) the vote does: approving and rejecting are
votes, and whoever suggests a track has voted for it. Otherwise people with ``approve`` decide; a veto (rules ``any`` and
``threshold``) turns a suggestion down. A suggestion is open for ``voting.open_days`` days. An approved one is added to
the playlist in the name of who suggested it ("Suggested by …"); another version takes the place of the one it's a
version of.

A rejection never says who turned it down. Functions expect the Blend's row to be locked.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendMember, BlendSuggestion
from sonara.services.blend import config, curation, feedback, generate, recordings, service, signals, voting
from sonara.services.blend.recordings import Recording

__all__ = [
    "MAX_OPEN",
    "accepted_by_hand",
    "approve",
    "by_vote",
    "decide_by_vote",
    "get",
    "reject",
    "suggest",
    "withdraw",
]

MAX_OPEN = 50  # open suggestions one person may have in a Blend


def by_vote(blend: Blend) -> bool:
    """Whether suggestions are voted on here."""
    rules = config.load(blend).voting
    return rules.enabled and rules.rule in voting.APPROVAL_RULES


def get(db: Session, blend: Blend, suggestion_id: uuid.UUID) -> BlendSuggestion:
    row = db.scalar(
        select(BlendSuggestion).where(
            BlendSuggestion.id == suggestion_id, BlendSuggestion.blend_id == blend.id
        )
    )
    if row is None:
        raise NotFound("This suggestion doesn't exist.")
    return row


def suggest(
    db: Session,
    blend: Blend,
    member: BlendMember,
    what: Recording,
    *,
    replaces: str | None = None,
    note: str | None = None,
    hide_name: bool = False,
    now: datetime | None = None,
) -> BlendSuggestion:
    """Suggest ``what`` (``replaces``: as another version of this track of the playlist)."""
    now = now or utcnow()
    key = what.recording_key
    recordings.require_there(db, what)
    playing = {e.recording_key for e in generate.current(db, blend)}
    if playing & recordings.variants(db, [key]):
        raise Conflict("This track is in the playlist already.", details={"reason": "in_playlist"})
    if replaces is not None:
        if replaces not in playing:
            raise NotFound("This track isn't in the playlist.")
        if not recordings.same_song(db, key, replaces):
            raise ValidationFailed(
                {"replaces_key": ["Sonara doesn't know these two as versions of one song"]}
            )
    curation.refuse(db, blend, key)
    if db.scalar(_pending(blend).where(BlendSuggestion.recording_key == key)) is not None:
        raise Conflict("This track was suggested already.", details={"reason": "suggested"})
    mine = db.scalar(
        select(func.count()).select_from(_pending(blend).where(BlendSuggestion.member_id == member.id).subquery())
    )  # fmt: skip
    if int(mine or 0) >= MAX_OPEN:
        raise ValidationFailed({"recording_key": [f"you have {MAX_OPEN} open suggestions here already"]})
    rules = config.load(blend).voting
    row = BlendSuggestion(blend_id=blend.id, member_id=member.id, kind="version" if replaces else "track",
                          replaces_key=replaces, note=note, hide_name=hide_name,
                          closes_at=now + timedelta(days=rules.open_days), **what.columns())  # fmt: skip
    db.add(row)
    db.flush()
    _tell(db, blend, "suggested", row, actor_id=member.user_id)
    decides = member.role == "owner" if rules.rule == "host" else member.id in voting.voters(db, blend).ids
    if by_vote(blend) and decides:
        feedback.give(db, blend, member, what, "approval", "approve", unnamed=hide_name, now=now)
    return row


def _pending(blend: Blend) -> Select[BlendSuggestion]:
    return select(BlendSuggestion).where(
        BlendSuggestion.blend_id == blend.id, BlendSuggestion.status == "pending"
    )


def _tell(
    db: Session, blend: Blend, name: str, row: BlendSuggestion, *, actor_id: uuid.UUID | None = None, **more: bool
) -> None:  # fmt: skip
    signals.send(db, blend, name, suggestion_id=row.id, recording_key=row.recording_key, track_id=row.track_id,
                 kind=row.kind, member_id=row.member_id, actor_id=actor_id, **more)  # fmt: skip


def _open(row: BlendSuggestion) -> None:
    if row.status != "pending":
        raise Conflict("This suggestion is decided already.", details={"status": row.status})


def approve(db: Session, blend: Blend, row: BlendSuggestion, member: BlendMember) -> None:
    """Approve it as someone who may (Blends that don't vote on suggestions)."""
    _open(row)
    recordings.require_there(db, Recording.of(row))
    _accept(db, blend, row, member)


def _accept(
    db: Session, blend: Blend, row: BlendSuggestion, decided_by: BlendMember | None, *, now: datetime | None = None
) -> None:  # fmt: skip
    author = db.get(BlendMember, row.member_id) if row.member_id is not None else None
    added, skipped = curation.add(db, blend, author, [Recording.of(row)], note=row.note, hide_name=row.hide_name,
                                  suggested=True, replaces=row.replaces_key)  # fmt: skip
    if not added:
        raise Conflict(skipped[0].reason)
    row.status, row.decided_at = "approved", now or utcnow()
    row.decided_by_member_id = decided_by.id if decided_by is not None else None
    db.flush()
    _tell(db, blend, "approved", row, by_vote=decided_by is None,
          actor_id=decided_by.user_id if decided_by is not None else None)  # fmt: skip


def reject(db: Session, blend: Blend, row: BlendSuggestion, member: BlendMember | None) -> None:
    """Turn it down as someone who may, or by vote (``member`` None)."""
    _open(row)
    row.status, row.decided_at = "rejected", utcnow()
    row.decided_by_member_id = member.id if member is not None else None
    db.flush()
    _tell(db, blend, "rejected", row, by_vote=member is None, actor_id=member.user_id if member else None)


def withdraw(db: Session, row: BlendSuggestion, member: BlendMember) -> None:
    if row.member_id != member.id:
        raise Forbidden("Only who suggested a track can take the suggestion back.")
    _open(row)
    row.status, row.decided_at = "withdrawn", utcnow()
    db.flush()


def accepted_by_hand(db: Session, blend: Blend, keys: Iterable[str], member: BlendMember) -> None:
    """Somebody who may add tracks added these themselves: open suggestions of them are approved by that."""
    wanted = list(keys)
    for row in db.scalars(_pending(blend).where(in_values(BlendSuggestion.recording_key, wanted))).all():
        row.status, row.decided_at, row.decided_by_member_id = "approved", utcnow(), member.id
        db.flush()
        _tell(db, blend, "approved", row, actor_id=member.user_id)


def decide_by_vote(
    db: Session, blend: Blend, *, keys: Iterable[str] | None = None, now: datetime | None = None
) -> int:
    """Close the open suggestions (of ``keys``) that the votes decide, or whose time is over although people voted on them.
    Returns how many. A suggestion that was approved but can't come in at the moment (something about it is left out)
    stays open until it can or its time is over."""
    if blend.status not in service.OPEN:
        return 0
    now = now or utcnow()
    query = _pending(blend).order_by(BlendSuggestion.created_at, BlendSuggestion.id)
    if keys is not None:
        wanted = recordings.variants(db, keys)
        if not wanted:
            return 0
        query = query.where(in_values(BlendSuggestion.recording_key, wanted))
    decided = 0
    for row in db.scalars(query).all():
        key = row.recording_key
        standing = voting.standings(db, blend, [key], now=now)[key]
        match standing.state.state:
            case "approved":
                try:
                    recordings.require_there(db, Recording.of(row))
                    _accept(db, blend, row, None, now=now)
                except (Conflict, ValidationFailed):
                    continue
            case "vetoed":
                reject(db, blend, row, None)
            case "rejected":
                if standing.undecided and not (standing.state.approvals or standing.state.rejections):
                    continue  # nobody voted: ``suggestions.expire`` closes it
                reject(db, blend, row, None)
            case _:
                continue
        decided += 1
    return decided
