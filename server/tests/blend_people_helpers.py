"""Helpers for the tests about people in Blends (Phase 42, builder BS); Blends, music and profiles come from
``blend_helpers``.

* ``neighbours(monkeypatch)``: stand-ins for what other builders' modules do when someone joins, leaves or changes their
  privacy (``kept.release``, ``taste.ensure``, ``taste.drop_unused``, ``taste.profile.own``, ``curation.apply``, ``guests.revoke``). They
  behave like the contracts say, and remember their calls: ``calls.released``, ``calls.ensured``…
* ``everything_of(db, blend, member, other)``: a row in every table that holds something of ``member``; ``left_of(db, member)``: the
  tables that still do.
* ``choices(history=False, anonymous=True)``: choices in the shape requests send them in.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendChallenge,
    BlendChallengePlay,
    BlendCompatibility,
    BlendCurated,
    BlendExclusion,
    BlendFeedback,
    BlendGuest,
    BlendInfluence,
    BlendMember,
    BlendNote,
    BlendSuggestion,
    BlendTasteProfile,
    Playlist,
    Track,
    User,
)
from sonara.services.blend import registry
from sonara.services.blend.taste.document import GuestInput, TasteProfile


def choices(*, anonymous: bool = False, history_from: str | None = None, **switches: bool) -> dict[str, Any]:
    out = {"sharing": {**registry.SWITCH_DEFAULTS, **switches}, "anonymous": anonymous}
    return out if history_from is None else {**out, "history_from": history_from}


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def error(response: Any, status: int, code: str | None = None) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()["error"]
    assert code is None or body["code"] == code, body
    return body


@dataclass
class Calls:
    released: list[tuple[uuid.UUID, bool]] = field(default_factory=list)  # (member id, remove)
    ensured: list[uuid.UUID] = field(default_factory=list)
    dropped: list[uuid.UUID] = field(default_factory=list)
    applied: list[uuid.UUID] = field(default_factory=list)
    revoked: list[uuid.UUID] = field(default_factory=list)
    own: dict[uuid.UUID, TasteProfile] = field(default_factory=dict)


def neighbours(monkeypatch: pytest.MonkeyPatch) -> Calls:
    from sonara.services.blend import curation, guests, kept, members, service, signals, taste
    from sonara.services.blend.taste import profile

    calls = Calls()

    def release(db: Session, member: BlendMember, *, remove: bool) -> None:
        calls.released.append((member.id, remove))
        playlist_id = member.playlist_id
        if playlist_id is None:
            return
        kept.let_go(db, [playlist_id])
        if remove:
            db.execute(delete(Playlist).where(Playlist.id == playlist_id))

    def ensure(db: Session, user_ids: Iterable[uuid.UUID]) -> int:
        ids = list(user_ids)
        calls.ensured.extend(ids)
        return len(ids)

    def drop_unused(db: Session, user_id: uuid.UUID) -> int:
        calls.dropped.append(user_id)
        wanted = taste.variants_in_use(db, [user_id])[user_id]
        gone = 0
        for row in db.scalars(select(BlendTasteProfile).where(BlendTasteProfile.user_id == user_id)).all():
            if (row.since, row.with_private) not in wanted:
                db.delete(row)
                gone += 1
        db.flush()
        return gone

    def apply(db: Session, blend: Blend) -> None:
        calls.applied.append(blend.id)

    def revoke(db: Session, blend: Blend, member: BlendMember, *, actor: User | None = None) -> None:
        calls.revoked.append(member.id)
        entered = db.scalar(select(BlendGuest.taste).where(BlendGuest.member_id == member.id))
        members.erase(db, blend, member, status="removed")
        signals.send(db, blend, "member_removed", member_id=member.id, participants=members.count(db, blend))
        if entered and GuestInput.model_validate(entered) != GuestInput():
            service.mark_dirty(db, [blend.id], "leave")

    monkeypatch.setattr(kept, "release", release)
    monkeypatch.setattr(taste, "ensure", ensure)
    monkeypatch.setattr(taste, "drop_unused", drop_unused)
    monkeypatch.setattr(profile, "own", lambda db, user: calls.own.get(user.id))
    monkeypatch.setattr(curation, "apply", apply)
    monkeypatch.setattr(guests, "revoke", revoke)
    return calls


def everything_of(db: Session, blend: Blend, member: BlendMember, other: BlendMember, track: Track) -> None:
    """A row of ``member``'s in every table that has some; ``other`` is who they share scores and influence with."""
    what = {"recording_key": f"t:{track.id}", "track_id": track.id, "title": track.title}
    challenge = BlendChallenge(
        blend_id=blend.id, kind="who_added", title="Who added it?", subject_ids=[other.id]
    )
    a, b = sorted((member.id, other.id))
    influence = {"blend_id": blend.id, "certainty": "confirmed", "occurred_on": date(2026, 5, 1), **what}
    db.add_all([
        challenge,
        BlendFeedback(blend_id=blend.id, member_id=member.id, aspect="veto", value="veto", anonymous=True, **what),
        BlendFeedback(blend_id=blend.id, member_id=member.id, aspect="reaction", value="love", **what),
        BlendNote(blend_id=blend.id, member_id=member.id, recording_key=what["recording_key"], text="Our first dance"),
        BlendExclusion(blend_id=blend.id, member_id=member.id, kind="artist", ref_id=uuid.uuid4(), ref_key="artist:x",
                       label="Loud Band", anonymous=True),
        BlendSuggestion(blend_id=blend.id, member_id=member.id, note="Try this", **what),
        BlendSuggestion(blend_id=blend.id, member_id=member.id, status="approved", decided_at=utcnow(),
                        **{**what, "recording_key": f"t:{uuid.uuid4()}"}),
        BlendCurated(blend_id=blend.id, member_id=member.id, kind="added", position=0, **what),
        BlendCurated(blend_id=blend.id, member_id=member.id, kind="pinned",
                     **{**what, "recording_key": f"t:{uuid.uuid4()}"}),
        BlendCompatibility(blend_id=blend.id, member_a=a, member_b=b, day=date(2026, 5, 1), score=71),
        BlendCompatibility(blend_id=blend.id, day=date(2026, 5, 1), score=68),
        BlendInfluence(listener_id=member.id, introducer_ids=[other.id], kind="first_play", subject_key="one",
                       **influence),
        BlendInfluence(listener_id=other.id, introducer_ids=[member.id], kind="liked", subject_key="two", **influence),
    ])  # fmt: skip
    db.flush()
    db.add(BlendChallengePlay(challenge_id=challenge.id, member_id=member.id, score=3, total=5))
    db.commit()


def left_of(db: Session, member_id: uuid.UUID) -> dict[str, int]:
    """``{table: rows}`` that still name this member (empty tables left out)."""
    found = {
        "feedback": BlendFeedback.member_id == member_id,
        "notes": BlendNote.member_id == member_id,
        "exclusions": BlendExclusion.member_id == member_id,
        "pending": (BlendSuggestion.member_id == member_id) & (BlendSuggestion.status == "pending"),
        "challenge_plays": BlendChallengePlay.member_id == member_id,
        "scores": (BlendCompatibility.member_a == member_id) | (BlendCompatibility.member_b == member_id),
        "influence": (BlendInfluence.listener_id == member_id) | BlendInfluence.introducer_ids.contains([member_id]),
        "added": (BlendCurated.member_id == member_id) & (BlendCurated.kind == "added"),
        "pinned": (BlendCurated.member_id == member_id) & (BlendCurated.kind == "pinned"),
        "decided": (BlendSuggestion.member_id == member_id) & (BlendSuggestion.status != "pending"),
    }  # fmt: skip
    counts = {name: db.scalar(select(func.count()).where(where)) or 0 for name, where in found.items()}
    return {name: count for name, count in counts.items() if count}


OWN = {
    "feedback",
    "notes",
    "exclusions",
    "pending",
    "challenge_plays",
    "scores",
    "influence",
}  # goes with the person
