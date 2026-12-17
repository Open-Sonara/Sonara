"""Helpers for the tests of voting and curating in a Blend (Phase 42, builder BV), on top of ``blend_helpers``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendDiscovery,
    BlendMember,
    BlendSuggestion,
    ExternalRecording,
    Track,
    User,
)
from sonara.services.blend import feedback, generate, recordings, suggestions, tick, voting
from tests import blend_helpers as h

ASPECT = {value: aspect for aspect, values in feedback.VALUES.items() for value in values}

Someone = User | BlendMember
Music = Track | ExternalRecording | str


def people(db: Session, count: int) -> list[User]:
    return [h.make_user(db, f"person{n}") for n in range(count)]


def rules(rule: str, applies_to: str = "everything", **more: Any) -> dict[str, Any]:
    """Settings of a Blend with this voting rule, for ``make_blend(settings=…)``."""
    return {"voting": {"rule": rule, "applies_to": applies_to, **more}}


def key(what: Music) -> str:
    if isinstance(what, str):
        return what
    return f"{'x' if isinstance(what, ExternalRecording) else 't'}:{what.id}"


def recording(what: Music) -> recordings.Recording:
    if isinstance(what, str):
        return recordings.Recording(what)
    if isinstance(what, ExternalRecording):
        return recordings.Recording(key(what), None, what.id, what.title, ", ".join(what.artists))
    return recordings.Recording(
        key(what), what.id, None, what.title, ", ".join(a.name for a in what.display_artists)
    )


def membership(db: Session, blend: Blend, who: Someone) -> BlendMember:
    return who if isinstance(who, BlendMember) else h.member(db, blend, who)


def say(
    db: Session, blend: Blend, who: Someone, what: Music, value: str, *, anonymous: bool = False, now: datetime | None = None
) -> bool:  # fmt: skip
    """``who`` says ``value`` about ``what`` (committed). Whether others see it at once."""
    told = feedback.give(db, blend, membership(db, blend, who), recording(what), ASPECT[value], value,
                         anonymous=anonymous, now=now)  # fmt: skip
    db.commit()
    return told


def unsay(db: Session, blend: Blend, who: Someone, what: Music, aspect: str) -> bool:
    told = feedback.give(db, blend, membership(db, blend, who), recording(what), aspect, None)
    db.commit()
    return told


def standing(db: Session, blend: Blend, what: Music) -> voting.VoteState:
    return voting.state(db, blend, [key(what)])[key(what)]


def playing(db: Session, blend: Blend) -> list[str]:
    """The titles of the current playlist, in order."""
    db.expire_all()
    return [entry.title or "" for entry in generate.current(db, blend)]


def suggest(db: Session, blend: Blend, who: Someone, what: Music, **more: Any) -> BlendSuggestion:
    row = suggestions.suggest(db, blend, membership(db, blend, who), recording(what), **more)
    db.commit()
    return row


def discovery(
    db: Session, blend: Blend, what: Music, *, at: datetime | None = None, **more: Any
) -> BlendDiscovery:
    row = BlendDiscovery(
        blend_id=blend.id, first_shown_at=at or utcnow(), **recording(what).columns(), **more
    )
    db.add(row)
    db.commit()
    return row


def run_tick(db: Session, now: datetime | None = None) -> dict[str, int]:
    """The steps about votes, as one tick runs them, with the announcement of held votes at the end."""
    done: dict[str, int] = {}
    for name in ("votes.publish", "votes.close", "suggestions.expire", "exclusions.expire", "votes.held"):
        done.update(tick.run(now=now, only=name))
    db.expire_all()
    return done


def suggestions_of(db: Session, blend: Blend) -> Sequence[BlendSuggestion]:
    db.expire_all()
    return db.scalars(
        select(BlendSuggestion)
        .where(BlendSuggestion.blend_id == blend.id)
        .order_by(BlendSuggestion.created_at)
    ).all()
