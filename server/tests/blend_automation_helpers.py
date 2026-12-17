"""Helpers for the tests of Sonara Blend's notifications, Flow nodes and module extensions (Phase 42, BA)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendFeedback,
    BlendInvitation,
    BlendMember,
    BlendSnapshot,
    BlendSuggestion,
    ExternalRecording,
    Notification,
    Track,
    User,
)
from sonara.services.blend import access, curation, jobs, service, signals, voting
from tests import blend_helpers as h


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


# --- voting and curation, until their builder's are merged -----------------------------------------------------------


def vote(db: Session, blend: Blend, user: User, what: Track | ExternalRecording, value: str = "like") -> None:
    """What somebody says about a recording (no signals)."""
    aspect = "veto" if value == "veto" else "reaction"
    db.add(BlendFeedback(blend_id=blend.id, member_id=h.member(db, blend, user).id, aspect=aspect, value=value,
                         **_recording(what)))  # fmt: skip
    db.commit()


def simple_votes(monkeypatch: pytest.MonkeyPatch, *, kept_out: set[str] | None = None) -> None:
    """``voting`` and ``curation`` as their contracts say, as small as these tests need them: counts of what people said,
    a recording in ``kept_out`` is blocked, and the curated tracks come first in the playlist."""
    blocked = kept_out if kept_out is not None else set()

    def state(db: Session, blend: Blend, keys: Iterable[str]) -> dict[str, voting.VoteState]:
        eligible = len(access.members(db, blend.id, need="vote"))
        out = {}
        for key in keys:
            said = list(db.scalars(select(BlendFeedback.value).where(BlendFeedback.blend_id == blend.id,
                                                                     BlendFeedback.recording_key == key)))  # fmt: skip
            out[key] = voting.VoteState(
                state="vetoed" if "veto" in said else "open" if said else "none", likes=said.count("like"),
                loves=said.count("love"), dislikes=said.count("dislike"), vetoes=said.count("veto"),
                eligible=eligible,
            )  # fmt: skip
        return out

    def rows(db: Session, blend: Blend) -> list[curation.CuratedRow]:
        found = db.scalars(select(BlendCurated).where(BlendCurated.blend_id == blend.id)
                           .order_by(BlendCurated.position)).all()  # fmt: skip
        return [curation.CuratedRow(r.recording_key, r.kind, "curated" if r.kind == "added" else "pinned", r.position)
                for r in found if r.recording_key not in blocked]  # fmt: skip

    def apply(db: Session, blend: Blend) -> None:
        wanted = {r.key for r in rows(db, blend)}
        if blend.current_snapshot_id is None:
            h.snapshot(db, blend, [])
        there = {e.recording_key: e for e in db.scalars(
            select(BlendEntry).where(BlendEntry.snapshot_id == blend.current_snapshot_id,
                                     BlendEntry.removed_at.is_(None)))}  # fmt: skip
        for key in sorted(wanted - set(there)):
            row = db.scalar(select(BlendCurated).where(BlendCurated.blend_id == blend.id,
                                                       BlendCurated.recording_key == key))  # fmt: skip
            assert row is not None
            db.add(BlendEntry(snapshot_id=blend.current_snapshot_id, position=len(there), section="curated",
                              reason="curated", recording_key=key, track_id=row.track_id, title=row.title,
                              artist=row.artist, sources={"members": [str(row.member_id)]}))  # fmt: skip
        db.flush()
        signals.send(db, blend, "playlist_changed", snapshot_id=blend.current_snapshot_id)

    monkeypatch.setattr(voting, "state", state)
    monkeypatch.setattr(voting, "blocked", lambda db, blend: voting.Blocked(recordings=frozenset(blocked)))
    monkeypatch.setattr(curation, "rows", rows)
    monkeypatch.setattr(curation, "apply", apply)


def generates(monkeypatch: pytest.MonkeyPatch, *tracks: Track) -> list[uuid.UUID]:
    """Generations make a playlist of these tracks (the ids of the snapshots they made)."""
    made: list[uuid.UUID] = []

    def run(ctx: jobs.JobContext) -> dict[str, Any]:
        blend = ctx.lock_blend()
        number = ctx.db.scalar(
            select(func.max(BlendSnapshot.number)).where(BlendSnapshot.blend_id == blend.id)
        )
        row = BlendSnapshot(
            blend_id=blend.id, number=(number or 0) + 1, kind="generated", trigger=ctx.trigger
        )
        ctx.db.add(row)
        ctx.db.flush()
        for position, track in enumerate(tracks):
            entry = h.entry(ctx.db.get(Track, track.id) or track)
            entry.snapshot_id, entry.position = row.id, position
            ctx.db.add(entry)
        service.record_generated(ctx.db, blend, row, job=ctx.job, tracks=len(tracks), new_tracks=len(tracks))
        made.append(row.id)
        return {"snapshot_id": str(row.id)}

    jobs.load_modules()
    monkeypatch.setitem(jobs._handlers, "generate", run)
    return made
