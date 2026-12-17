"""Helpers for the tests of a Blend's statistics, history, recaps and challenges (Phase 42, builder BX)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    Blend,
    BlendCompatibility,
    BlendCurated,
    BlendFeedback,
    BlendJob,
    BlendMember,
    ListeningEvent,
    Playlist,
    Track,
    User,
)
from sonara.services.blend import consent
from tests import blend_helpers as h

NOON = timedelta(hours=12)


def days_ago(n: float) -> datetime:
    """Noon (UTC) so many days ago, so tests don't depend on when they run."""
    today = utcnow().astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return today + NOON - timedelta(days=n)


def make_blend(db: Session, owner: User, *people: User, age: float = 0, **options: Any) -> Blend:
    """A Blend that was made ``age`` days ago, with everyone in it from that day on."""
    made = days_ago(age) if age else utcnow()
    blend = h.make_blend(db, owner, *people, now=made, **options)
    blend.created_at = made
    db.commit()
    return blend


def play(
    db: Session, user: User, track: Track, at: datetime, n: int = 1, *, blend: Blend | None = None,
    playlist: Playlist | None = None, every: timedelta = timedelta(minutes=10), counted: bool = True,
    listened_ms: int = 180_000,
) -> list[uuid.UUID]:  # fmt: skip
    """``n`` plays from ``at`` on, from a Blend, a (kept) playlist or neither."""
    ids = h.seed_events(
        db, user, [h.Play(at=at + every * i, track=track, counted=counted, played_ms=listened_ms) for i in range(n)]
    )  # fmt: skip
    if blend is not None or playlist is not None:
        for event in db.scalars(select(ListeningEvent).where(ListeningEvent.id.in_(ids))):
            event.context_type = "blend" if blend is not None else "playlist"
            event.context_id = blend.id if blend is not None else playlist.id  # type: ignore[union-attr]
        db.commit()
    return ids


def vote(
    db: Session, member: BlendMember, track: Track, value: str = "like", *, anonymous: bool = False,
    at: datetime | None = None, aspect: str = "reaction",
) -> BlendFeedback:  # fmt: skip
    row = BlendFeedback(
        blend_id=member.blend_id, member_id=member.id, aspect=aspect, value=value, anonymous=anonymous,
        recording_key=f"t:{track.id}", track_id=track.id, title=track.title, updated_at=at or utcnow(),
    )  # fmt: skip
    db.add(row)
    db.commit()
    return row


def added(
    db: Session, member: BlendMember, track: Track, *, hide_name: bool = False, at: datetime | None = None
) -> BlendCurated:  # fmt: skip
    row = BlendCurated(
        blend_id=member.blend_id, member_id=member.id, kind="added", hide_name=hide_name, position=0,
        recording_key=f"t:{track.id}", track_id=track.id, title=track.title, created_at=at or utcnow(),
    )  # fmt: skip
    db.add(row)
    db.commit()
    return row


def scored(
    db: Session, blend: Blend, a: BlendMember, b: BlendMember, score: float, at: datetime,
    categories: Mapping[str, float] | None = None, note: str | None = None,
) -> None:  # fmt: skip
    """A stored compatibility point of two people, and the whole Blend's of that day."""
    low, high = sorted((a.id, b.id))
    db.add(BlendCompatibility(
        blend_id=blend.id, member_a=low, member_b=high, day=at.date(), score=score,
        categories={k: {"score": v} for k, v in (categories or {}).items()},
    ))  # fmt: skip
    if db.scalar(
        select(BlendCompatibility.id).where(
            BlendCompatibility.blend_id == blend.id, BlendCompatibility.member_a.is_(None),
            BlendCompatibility.day == at.date(),
        )
    ) is None:  # fmt: skip
        db.add(BlendCompatibility(blend_id=blend.id, day=at.date(), score=score, note=note))
    db.commit()


def change(db: Session, blend: Blend, user: User, *, anonymous: bool | None = None, history_from: Any = None,
           **switches: bool) -> None:  # fmt: skip
    """Somebody changes their choices the way the site does it (``consent.change``, with its signals)."""
    row = h.member(db, blend, user)
    now = consent.current(row)
    consent.change(db, blend, row, consent.Choices(
        sharing=now.sharing.model_copy(update=switches), anonymous=now.anonymous if anonymous is None else anonymous,
        history_from=history_from or now.history_from,
    ))  # fmt: skip
    db.commit()


def gone(db: Session, blend: Blend, user: User, *, removed: bool = False) -> BlendMember:
    """Somebody leaves (or is removed), with the signal that goes with it."""
    from sonara.services.blend import members, signals

    row = h.member(db, blend, user)
    user_id = members.erase(db, blend, row, status="removed" if removed else "left")
    signals.send(
        db, blend, "member_removed" if removed else "member_left", member_id=row.id, user_id=user_id,
        participants=members.count(db, blend),
    )  # fmt: skip
    db.commit()
    return row


def finish(db: Session, job: BlendJob) -> BlendJob:
    """Run one job now, in a session of its own as the worker does, and read it again."""
    from sonara.services.blend import jobs

    db.commit()
    jobs.run(job.id, worker_id="test")
    db.expire_all()
    found = db.get(BlendJob, job.id)
    assert found is not None
    return found


def writing(db: Session) -> bool:
    """Whether the session's transaction has changed or locked anything (what ``extensions.run`` refuses)."""
    return db.scalar(text("SELECT pg_current_xact_id_if_assigned()::text")) is not None


def restricted(db: Session, name: str) -> User:
    """Somebody whose library hides explicit music."""
    return h.make_user(db, name, hide_explicit=True)


def names(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """The names in rows with a ``person``."""
    return [r["person"]["name"] for r in rows]


def titles(found: Mapping[str, Any]) -> list[str]:
    """The titles of a list of tracks (``{items: [...]}``)."""
    return [i["track"]["title"] if i["track"] else i["reference"]["title"] for i in found["items"]]


def artist(db: Session, name: str) -> Artist:
    found = db.scalar(select(Artist).where(Artist.name == name))
    assert found is not None
    return found
