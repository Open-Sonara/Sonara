"""Helpers for the tests of taste profiles, compatibility and analysis (Phase 42, builder BT)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendCompatibility, BlendGuest, BlendMember, BlendTasteProfile, User
from sonara.services.blend import jobs
from sonara.services.blend.taste import build, compatibility, profile
from sonara.services.blend.taste.document import TasteProfile
from tests import blend_helpers as h

Dispatched = list[tuple[str, dict[str, Any]]]


def built(
    db: Session,
    user: User,
    *,
    since: date | None = None,
    with_private: bool = False,
    now: datetime | None = None,
) -> TasteProfile:
    """The person's profile, built in their scope as the job does, and read back from its JSON."""
    with jobs.as_person(db, user):
        found = build.build(db, user, since=since, with_private=with_private, now=now)
    return TasteProfile.from_json(found.to_json())


def people_are_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Jobs forget memberships, guests and accounts at every checkpoint and once the Blend is locked: what a job still holds
    of them is read again, and raises when the row is gone."""

    def forgets(name: str) -> None:
        real = getattr(jobs.JobContext, name)

        def then(self: jobs.JobContext, *args: Any, **kwargs: Any) -> Any:
            found = real(self, *args, **kwargs)
            for row in list(self.db.identity_map.values()):
                if isinstance(row, BlendMember | BlendGuest | User):
                    self.db.expire(row)
            return found

        monkeypatch.setattr(jobs.JobContext, name, then)

    forgets("checkpoint")
    forgets("lock_blend")


def key(thing: Any) -> str:
    return h._key(thing)


def rows(db: Session, user: User) -> dict[tuple[date | None, bool], BlendTasteProfile]:
    """The person's stored profiles by variant."""
    return {
        (r.since, r.with_private): r
        for r in db.scalars(
            select(BlendTasteProfile)
            .where(BlendTasteProfile.user_id == user.id)
            .execution_options(populate_existing=True)
        )
    }


def points(db: Session, blend: Blend) -> list[BlendCompatibility]:
    """Every stored point of a Blend, oldest first, the Blend's own last on each day."""
    return list(
        db.scalars(
            select(BlendCompatibility)
            .where(BlendCompatibility.blend_id == blend.id)
            .order_by(BlendCompatibility.day, BlendCompatibility.member_a.asc().nulls_last())
            .execution_options(populate_existing=True)
        )
    )


def ensure(db: Session, dispatched: Dispatched, *people: User) -> list[str]:
    """Ask for these people's profiles and run everything that follows (profiles, comparisons)."""
    profile.ensure(db, [p.id for p in people])
    db.commit()
    statuses = h.run_jobs_inline(dispatched)
    db.expire_all()
    return statuses


def compare(db: Session, dispatched: Dispatched, blend: Blend) -> list[str]:
    """Compare a Blend's people now, with the profiles that are stored."""
    compatibility.request(db, blend.id)
    db.commit()
    statuses = h.run_jobs_inline(dispatched)
    db.expire_all()
    return statuses


def current(db: Session, *people: User) -> None:
    """Make stored profiles (``h.store_profile``) look like what would be built now, so nothing builds them again."""
    for user in people:
        for (since, with_private), row in rows(db, user).items():
            row.cache_key = profile.cache_key(db, user, since, with_private)
            row.algorithm_version, row.stale_since = profile.ALGORITHM, None
    db.commit()
