"""A person's own Blend data in the export, and what happens when they delete their listening history.

* :func:`export` — the ``blends`` section of ``GET /me/export`` (``services/privacy.py`` writes it): the Blends they're in
  with their own switches, every record of what they agreed to, invitations they got and sent, their votes (also the
  anonymous ones: nobody else is told about those), notes, suggestions, exclusions, tracks they added, answers to
  challenges, and their stored taste. Nothing about anyone else: no names of other participants, no scores with them.
* :func:`history_deleted` — listening history was deleted (``privacy._delete_history``, or Sonara Vault doing it again after a
  restore): stored profiles go at once and are built again from what is left, never served as "stale"; scores,
  influence and playlists that came from it follow.
* Deleting the account: ``members.on_user_deleted``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utc_iso
from sonara.models import (
    Blend,
    BlendChallenge,
    BlendChallengePlay,
    BlendCurated,
    BlendExclusion,
    BlendFeedback,
    BlendInvitation,
    BlendMember,
    BlendNote,
    BlendSuggestion,
    BlendTasteProfile,
    User,
)
from sonara.services import restrictions
from sonara.services.blend import consent, items, jobs, naming, service

__all__ = ["FROM_HISTORY", "export", "history_deleted"]

# Jobs that read people's listening history and keep what they made of it: module statistics (with influence), recaps,
# reconstructions and challenges with questions from modules
FROM_HISTORY = ("influence", "recap", "reconstruct", "challenge")


def _day(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _track(row: Any, hidden: set[str]) -> dict[str, Any]:
    if row.recording_key in hidden:  # saved titles don't know about library restrictions that came later
        return {"recording_key": row.recording_key, "title": None, "artist": None, "album": None}
    return {"recording_key": row.recording_key, "title": row.title, "artist": row.artist, "album": row.album}


def _hidden(db: Session, user: User, blend: Blend, rows: Iterable[Any]) -> set[str]:
    """Recording keys of these rows that the person's library restrictions hide from them now."""
    if not restrictions.of(user).active:
        return set()
    asked = [items.EntryRow.of(row) for row in rows]
    seen = items.resolve(db, user, blend, asked, people=naming.People()).items
    return {row.key for row in asked} - {item.key for item in seen}


def export(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    """The person's own data of every Blend they're in now, and their consent records of all they were ever in
    (JSON-serializable). What was theirs in a Blend they left was deleted when they left."""
    user = db.get(User, user_id)
    assert user is not None
    rows = db.execute(
        select(BlendMember, Blend)
        .join(Blend, Blend.id == BlendMember.blend_id)
        .where(BlendMember.user_id == user_id, BlendMember.status == "active")
        .order_by(BlendMember.joined_at, BlendMember.id)
    ).all()
    return {
        "blends": [_membership(db, user, blend, member) for member, blend in rows],
        "consents": [
            {"blend_id": str(r.blend_id), "blend": r.blend_name, **shown}
            for r, shown in _records(db, user_id)
        ],
        "invitations": _invitations(db, user_id),
        "taste": [
            {"since": _day(p.since), "with_private_sessions": p.with_private, "status": p.status,
             "built_at": utc_iso(p.built_at), "data": p.data}
            for p in db.scalars(select(BlendTasteProfile).where(BlendTasteProfile.user_id == user_id)
                                .order_by(BlendTasteProfile.since.nulls_first(), BlendTasteProfile.with_private))
        ],
    }  # fmt: skip


def _records(db: Session, user_id: uuid.UUID) -> list[tuple[Any, dict[str, Any]]]:
    rows = consent.mine(db, user_id)
    return list(zip(rows, consent.records_out(rows), strict=True))


def _invitations(db: Session, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """Invitations to this person (who sent them isn't in it: that's someone else's)."""
    rows = db.execute(
        select(BlendInvitation, Blend.name)
        .join(Blend, Blend.id == BlendInvitation.blend_id)
        .where(BlendInvitation.invited_user_id == user_id)
        .order_by(BlendInvitation.created_at)
    ).all()
    return [
        {"blend_id": str(i.blend_id), "blend": name, "role": i.role, "message": i.message,
         "created_at": utc_iso(i.created_at), "expires_at": utc_iso(i.expires_at),
         "accepted_at": utc_iso(i.accepted_at), "declined_at": utc_iso(i.declined_at)}
        for i, name in rows
    ]  # fmt: skip


_PLAIN_EXCLUSIONS = (
    "genre",
    "language",
    "version_type",
    "explicit",
)  # their labels name nothing in the library


def _membership(db: Session, user: User, blend: Blend, member: BlendMember) -> dict[str, Any]:
    def own(model: Any) -> list[Any]:
        return list(
            db.scalars(select(model).where(model.member_id == member.id).order_by(model.created_at, model.id))
        )

    votes = [
        v for v in own(BlendFeedback) if v.next_value != "cleared"
    ]  # taken back, gone with the next tick
    suggestions, added = own(BlendSuggestion), own(BlendCurated)
    hidden = _hidden(db, user, blend, [*votes, *suggestions, *added])
    labels = not restrictions.of(user).active
    sent = db.scalars(
        select(BlendInvitation)
        .where(BlendInvitation.created_by_member_id == member.id)
        .order_by(BlendInvitation.created_at)
    )
    plays = db.execute(
        select(BlendChallengePlay, BlendChallenge.title, BlendChallenge.kind)
        .join(BlendChallenge, BlendChallenge.id == BlendChallengePlay.challenge_id)
        .where(BlendChallengePlay.member_id == member.id)
        .order_by(BlendChallengePlay.started_at)
    ).all()
    return {
        "id": str(blend.id),
        "name": blend.name,
        "type": blend.type,
        "status": blend.status,
        "role": member.role,
        "joined_at": utc_iso(member.joined_at),
        **consent.choices_out(consent.current(member)),
        "consented_at": utc_iso(member.consented_at),
        "weight": member.weight,
        "notifications": member.notify or {},
        "keeps_playlist": member.keep_playlist,
        "playlist_id": str(member.playlist_id) if member.playlist_id else None,
        "votes": [
            {**_track(v, hidden), "aspect": v.aspect, "value": v.next_value or v.value, "anonymous": v.anonymous,
             "created_at": utc_iso(v.created_at), "updated_at": utc_iso(v.updated_at)}
            for v in votes
        ],
        "notes": [
            {"recording_key": n.recording_key, "text": n.text, "created_at": utc_iso(n.created_at),
             "updated_at": utc_iso(n.updated_at)}
            for n in own(BlendNote)
        ],
        "suggestions": [
            {**_track(s, hidden), "kind": s.kind, "replaces": s.replaces_key, "note": s.note, "hide_name": s.hide_name,
             "status": s.status, "created_at": utc_iso(s.created_at)}
            for s in suggestions
        ],
        "exclusions": [
            {"kind": x.kind, "id": str(x.ref_id) if x.ref_id else None, "key": x.ref_key,
             "label": x.label if labels or x.kind in _PLAIN_EXCLUSIONS else None,
             "until": _day(x.until), "anonymous": x.anonymous, "created_at": utc_iso(x.created_at)}
            for x in own(BlendExclusion)
            if not x.withdrawn
        ],
        "added_tracks": [
            {**_track(c, hidden), "kind": c.kind, "note": c.note, "hide_name": c.hide_name, "created_at": utc_iso(c.created_at)}
            for c in added
        ],
        "challenges": [
            {"title": title, "kind": kind, "score": p.score, "of": p.total, "started_at": utc_iso(p.started_at),
             "finished_at": utc_iso(p.finished_at)}
            for p, title, kind in plays
        ],
        "invitations_sent": [
            {"link": i.token_hash is not None, "role": i.role, "message": i.message,
             "created_at": utc_iso(i.created_at), "expires_at": utc_iso(i.expires_at)}
            for i in sent
        ],
    }  # fmt: skip


def history_deleted(db: Session, user_id: uuid.UUID, *, since: datetime | None = None) -> None:
    """The person deleted their listening history (all of it, or what started at or after ``since``). Stored profiles
    are deleted, not marked stale: an old one would still say what they deleted. What Blends worked out from that time
    goes too (scores with others, what they had in common, influence, recaps, challenge questions, reconstructions), and
    the playlists of their Blends are made again, so no reason in them rests on plays that are gone. The one function for
    all of Blend: it locks the Blends before anything else is touched. Does nothing more for people without a Blend."""
    from sonara.services.blend import members, taste, withdrawn

    rows = db.scalars(
        select(BlendMember)
        .where(BlendMember.user_id == user_id, BlendMember.status == "active")
        .order_by(BlendMember.blend_id)
    ).all()
    # the Blends first, in this order, like everything that changes what's stored in one: someone who leaves a Blend at
    # the same moment holds its row and deletes their profiles after it
    db.scalars(
        select(Blend.id).where(Blend.id.in_([m.blend_id for m in rows])).order_by(Blend.id).with_for_update()
    ).all()
    db.execute(delete(BlendTasteProfile).where(BlendTasteProfile.user_id == user_id))
    if not rows:
        return
    # A job that read the history before this and stores what it made of it afterwards would bring it back: those jobs
    # store with the Blend locked, after a check, so they see this, stop and start over from what is left. What one stored
    # before is deleted below.
    jobs.start_over(db, [m.blend_id for m in rows], FROM_HISTORY)
    # days are in each person's or Blend's time zone: one more to be sure
    first = since.astimezone(UTC).date() - timedelta(days=1) if since is not None else None
    for member in rows:
        members.drop_derived(db, member.blend_id, member.id, since=first)
    taste.history_deleted(db, user_id)
    withdrawn.history_deleted(db, user_id, since=since)
    service.mark_dirty(db, [m.blend_id for m in rows], "rules")
    if taste.variants_in_use(db, [user_id])[user_id]:
        taste.ensure(db, [user_id])
